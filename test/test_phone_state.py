"""End-to-end tests for phone-state and the fake-adb harness.

Everything runs against test/fake_adb: no adb binary, no Android SDK and no
phone are required. Each test asserts the complete JSON line, not a substring,
so an unexpected `unknown` or a leaked field fails.
"""

from __future__ import annotations

import json
import unittest

from phone_tools import __version__
from phone_tools.state import parse_keyguard_delegate, parse_stay_on
from test.harness import FAKE_ADB_DIR, ROOT, PhoneStateCase, state

PIN = "918273"


class DeviceSelectionTests(PhoneStateCase):
    def test_usb_and_tcp_to_the_same_phone_prefers_usb(self) -> None:
        self.assert_state(self.run_state(), state())

    def test_serial_option_may_name_the_tcp_transport(self) -> None:
        self.fixture("usb_tcp_same_phone")
        result = self.run_state("--serial", "192.168.77.232:5555")
        self.assert_state(result, state())

    def test_two_tcp_transports_of_one_phone_need_a_serial(self) -> None:
        self.fixture("two_tcp_same_phone")
        result = self.run_state()
        self.assertEqual(result.code, 3)
        self.assertIn("none of them is USB", result.stderr)

    def test_serial_option_picks_one_of_two_tcp_transports(self) -> None:
        # The XPLORE 2 is often attached on both its pinned 5555 and the
        # wireless-debugging port. The serial names the transport to use.
        self.fixture("two_tcp_same_phone")
        result = self.run_state("--serial", "192.168.77.232:5555")
        self.assert_state(
            result, state(serial="192.168.77.232:5555", transport="tcp")
        )
        other = self.run_state("--serial", "192.168.77.232:34067")
        self.assert_state(
            other, state(serial="192.168.77.232:34067", transport="tcp")
        )

    def test_android_serial_selects_one_of_two_devices(self) -> None:
        self.fixture("two_devices")
        result = self.run_state(env=self.env(ANDROID_SERIAL="192.168.1.50:5555"))
        self.assert_state(
            result, state(serial="192.168.1.50:5555", transport="tcp")
        )

    def test_serial_option_beats_android_serial(self) -> None:
        self.fixture("two_devices")
        env = self.env(ANDROID_SERIAL="192.168.1.50:5555")
        self.assert_state(self.run_state("--serial", "R58M12345AB", env=env), state())

    def test_two_different_devices_exit_3(self) -> None:
        self.fixture("two_devices")
        result = self.run_state()
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("2 different devices", result.stderr)
        self.assertIn("R58M12345AB", result.stderr)
        self.assertIn("192.168.1.50:5555", result.stderr)

    def test_no_device_exit_3(self) -> None:
        self.fixture("no_device")
        result = self.run_state()
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("no adb device is attached and ready", result.stderr)

    def test_unauthorized_device_is_listed_but_not_used(self) -> None:
        self.fixture("unauthorized")
        result = self.run_state()
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("no adb device is attached and ready", result.stderr)
        self.assertIn("R58M12345AB", result.stderr)
        self.assertIn("unauthorized", result.stderr)

    def test_adb_path_injection_works_without_adb_on_path(self) -> None:
        env = self.env()
        env["PATH"] = self.bare_path()
        result = self.run_state(
            "--adb", str(FAKE_ADB_DIR / "adb"), env=env
        )
        self.assert_state(result, state())

    def test_missing_adb_exits_3(self) -> None:
        env = self.env()
        env["PATH"] = self.bare_path()
        result = self.run_state(env=env)
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("cannot find the adb executable", result.stderr)


class StateFieldTests(PhoneStateCase):
    def test_keyguard_dismissed(self) -> None:
        self.assert_state(self.run_state(), state(keyguard="dismissed"))

    def test_screen_off(self) -> None:
        self.fixture("screen_off")
        self.assert_state(self.run_state(), state(screen="off"))

    def test_screen_disagreement_is_unknown(self) -> None:
        self.fixture("screen_disagree")
        self.assert_state(self.run_state(), state(screen="unknown"))

    def test_bouncer_visible(self) -> None:
        self.fixture("bouncer_visible")
        self.assert_state(
            self.run_state(),
            state(keyguard="showing", bouncer="visible"),
        )

    def test_truncated_systemui_is_retried_once_then_unknown(self) -> None:
        self.fixture("truncated_systemui")
        result = self.run_state()
        self.assert_state(
            result,
            state(keyguard="showing", bouncer="unknown", lockout="unknown"),
        )
        systemui_calls = [
            call
            for call in result.calls
            if any("com.android.systemui" in arg for arg in call)
        ]
        self.assertEqual(len(systemui_calls), 2)

    def test_a_state_read_is_one_adb_call(self) -> None:
        # A round trip costs about 60 ms here before any work starts, and a
        # state read used to spend five of them. The dumps come back from one
        # script, each announced by a marker line.
        result = self.run_state()
        self.assert_state(result, state())
        self.assertEqual(len(result.calls), 2)  # devices -l, then the script
        script = result.calls[1][3]
        for marker in ("display", "power", "systemui", "stay_on"):
            self.assertIn(f"__phone_tools:{marker}__", script)

    def test_the_systemui_dump_is_read_through_a_bounded_prefix(self) -> None:
        # The dump is 2.4 MB on this phone and the markers sit in the first
        # tens of kilobytes, so it is capped on the device instead of being
        # sent whole for every state read.
        result = self.run_state()
        self.assert_state(result, state())
        script = result.calls[1][3]
        self.assertIn("head -c 262144", script)
        self.assertNotIn("dumpsys display 2>/dev/null | head", script)

    def test_avd_systemui_keyguard_comes_from_the_policy_dump(self) -> None:
        # The API 35 AOSP SystemUI dump has mBouncerVisible but no
        # mIsKeyguardShowing; WindowManager's KeyguardServiceDelegate has the
        # answer. This is the shape wireless-adb-keeper's emulator tier runs.
        self.fixture("avd_systemui")
        result = self.run_state()
        self.assert_state(
            result,
            state(keyguard="dismissed", bouncer="hidden", lockout="unknown"),
        )
        policy_calls = [
            call for call in result.calls if call[-3:] == ["dumpsys", "window", "policy"]
        ]
        self.assertEqual(len(policy_calls), 1)

    def test_no_keyguard_source_stays_unknown(self) -> None:
        self.fixture("no_keyguard_source")
        result = self.run_state()
        self.assert_state(
            result,
            state(keyguard="unknown", bouncer="hidden", lockout="unknown"),
        )
        self.assertIn("unknown", result.stdout)

    def test_lockout_timer(self) -> None:
        self.fixture("lockout_timer")
        self.assert_state(
            self.run_state(),
            state(keyguard="showing", bouncer="visible", lockout="timer"),
        )

    def test_lockout_absent_is_unknown(self) -> None:
        self.fixture("lockout_absent")
        self.assert_state(self.run_state(), state(lockout="unknown"))

    def test_stay_on_combination(self) -> None:
        self.fixture("stay_on_7")
        self.assert_state(
            self.run_state(), state(stay_on="ac|usb|wireless")
        )

    def test_stay_on_null_is_unknown(self) -> None:
        self.fixture("stay_on_null")
        self.assert_state(self.run_state(), state(stay_on="unknown"))


class KeyguardDelegateParseTests(unittest.TestCase):
    POLICY = """WINDOW MANAGER POLICY STATE (dumpsys window policy)
    mSafeMode=false mSystemReady=true
    KeyguardServiceDelegate
      showing={value}
      inputRestricted=false
      screenState=SCREEN_STATE_ON
    Looper state:
      showing=unrelated
"""

    def test_showing(self) -> None:
        self.assertEqual(
            parse_keyguard_delegate(self.POLICY.format(value="true")), "showing"
        )

    def test_dismissed(self) -> None:
        self.assertEqual(
            parse_keyguard_delegate(self.POLICY.format(value="false")),
            "dismissed",
        )

    def test_missing_block_is_unknown(self) -> None:
        self.assertEqual(
            parse_keyguard_delegate(
                "WINDOW MANAGER POLICY STATE (dumpsys window policy)\n"
            ),
            "unknown",
        )

    def test_block_without_showing_is_unknown(self) -> None:
        self.assertEqual(
            parse_keyguard_delegate(
                "    KeyguardServiceDelegate\n      inputRestricted=false\n"
            ),
            "unknown",
        )


class StayOnMappingTests(unittest.TestCase):
    def test_bitmask_mapping(self) -> None:
        cases = {
            "0": "none",
            "1": "ac",
            "2": "usb",
            "3": "ac|usb",
            "4": "wireless",
            "5": "ac|wireless",
            "6": "usb|wireless",
            "7": "ac|usb|wireless",
            "2\n": "usb",
            "null": "unknown",
            "": "unknown",
            "8": "unknown",
            "-1": "unknown",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_stay_on(raw), expected)


class PinSourceTests(PhoneStateCase):
    def test_pin_in_environment_is_reported_but_never_printed(self) -> None:
        result = self.run_state(env=self.env(PHONE_PIN=PIN))
        self.assert_state(result, state(pin_source="env"))
        self.assertNotIn(PIN, result.stdout)
        self.assertNotIn(PIN, result.stderr)
        self.assertNotIn(PIN, self.log.read_text(encoding="utf-8"))
        for call in result.calls:
            self.assertNotIn(PIN, json.dumps(call))

    def test_pin_in_secrets_file_is_reported_but_never_printed(self) -> None:
        pin = "246813579"
        secrets = self.tmp / "phone-secrets"
        secrets.write_text(
            f"PHONE_SOCKS_PASS=not-a-pin\nPHONE_PIN={pin}\n", encoding="utf-8"
        )
        result = self.run_state(env=self.env(PHONE_SECRETS=secrets))
        self.assert_state(result, state(pin_source="file"))
        self.assertNotIn(pin, result.stdout)
        self.assertNotIn(pin, result.stderr)
        self.assertNotIn(pin, self.log.read_text(encoding="utf-8"))

    def test_empty_environment_pin_falls_back_to_the_file(self) -> None:
        secrets = self.tmp / "phone-secrets"
        secrets.write_text("PHONE_PIN=123456\n", encoding="utf-8")
        result = self.run_state(
            env=self.env(PHONE_PIN="", PHONE_SECRETS=secrets)
        )
        self.assert_state(result, state(pin_source="file"))

    def test_no_pin_source_is_null(self) -> None:
        self.assert_state(self.run_state(), state(pin_source=None))


class CommandLineTests(PhoneStateCase):
    def test_version_comes_from_the_package(self) -> None:
        result = self.run_state("--version")
        self.assertEqual(result.code, 0)
        self.assertEqual(result.stdout, f"phone-state {__version__}\n")
        self.assertEqual(result.stderr, "")

    def test_help_lists_the_entry_point_options(self) -> None:
        result = self.run_state("--help")
        self.assertEqual(result.code, 0)
        self.assertTrue(result.stdout.startswith("usage: phone-state"))
        for option in ("--serial", "--adb", "--version"):
            self.assertIn(option, result.stdout)
        self.assertEqual(result.stderr, "")

    def test_pyproject_wires_script_and_dynamic_version(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('dynamic = ["version"]', text)
        self.assertIn('version = {file = "phone_tools/VERSION"}', text)
        self.assertIn('phone-state = "phone_tools.state:main"', text)

    def test_version_file_is_the_only_version_source(self) -> None:
        version = (ROOT / "phone_tools" / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(version, __version__)
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
