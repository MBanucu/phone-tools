"""End-to-end tests for phone-prepare against the fake adb.

The locked, screen-off case uses two transports of the same phone: prepare
must choose USB, wake, set stay-on, unlock and print the same field values as
`phone-state`. The stay-on record is read from `$PHONE_TOOLS_STATE`, which the
harness gives each test its own copy of.
"""

from __future__ import annotations

import json
import unittest

from phone_tools import __version__
from phone_tools.prepare import build_parser
from test.harness import ROOT, PhoneStateCase

PIN = "918273"


class PrepareFlowTests(PhoneStateCase):
    def locked_screen_off(self) -> None:
        self.fixture("usb_tcp_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("stay_on.txt", "7\n")

    def test_avd_keyguard_falls_back_to_window_policy(self) -> None:
        # The regression from wireless-adb-keeper's emulator tier: the AVD has
        # an unlocked keyguard that SystemUI does not name, so prepare used to
        # exit 1 with keyguard=unknown before any suite ran.
        self.fixture("avd_systemui")
        self.pin(PIN)
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["keyguard"], "dismissed")
        self.assertEqual(body["serial"], "R58M12345AB")
        self.assertEqual(self.pin_entries(result), [])

    def test_locked_screen_off_usb_tcp_prepares_one_phone(self) -> None:
        self.locked_screen_off()
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "serial": "R58M12345AB",
                "transport": "usb",
                "screen": "on",
                "keyguard": "dismissed",
                "stay_on": "usb",
                "pin_source": "env",
            },
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assertTrue(
            any(
                "svc power stayon usb" in " ".join(call)
                for call in result.calls
            )
        )
        wake_at = next(
            index
            for index, call in enumerate(result.calls)
            if any("KEYCODE_WAKEUP" in argument for argument in call)
        )
        stay_on_at = next(
            index
            for index, call in enumerate(result.calls)
            if "svc power stayon usb" in " ".join(call)
        )
        pin_at = next(
            index
            for index, call in enumerate(result.calls)
            if any("input text" in argument for argument in call)
        )
        self.assertLess(wake_at, stay_on_at)
        self.assertLess(stay_on_at, pin_at)
        self.assert_pin_absent(PIN, result)

    def test_previous_stay_on_is_recorded_and_printed(self) -> None:
        self.locked_screen_off()
        human = self.run_prepare(env=self.env(PHONE_PIN=PIN))
        self.assertEqual(human.code, 0, human.stderr)
        self.assertIn("previous stay_on_while_plugged_in=7", human.stdout)
        self.assertIn("phone-prepare --restore", human.stdout)
        record = json.loads(
            (self.tmp / "stay_on.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            record,
            {"serial": "R58M12345AB", "previous": "7", "applied": True},
        )

    def test_stay_on_none_never_calls_svc(self) -> None:
        self.locked_screen_off()
        result = self.run_prepare(
            "--json", "--stay-on", "none", env=self.env(PHONE_PIN=PIN)
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["stay_on"], "ac|usb|wireless"
        )
        self.assertEqual(
            [call for call in result.calls if "svc" in " ".join(call)],
            [],
        )
        record = json.loads(
            (self.tmp / "stay_on.json").read_text(encoding="utf-8")
        )
        self.assertEqual(record["previous"], "7")
        self.assertFalse(record["applied"])

        restore = self.run_prepare("--restore", "--json")
        self.assertEqual(restore.code, 0, restore.stderr)
        self.assertFalse(json.loads(restore.stdout)["restored"])
        self.assertEqual(
            [
                call
                for call in restore.calls
                if "settings put" in " ".join(call)
                or "settings delete" in " ".join(call)
                or "svc power stayon" in " ".join(call)
            ],
            [],
        )
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_restore_writes_the_exact_previous_value(self) -> None:
        self.locked_screen_off()
        prepare = self.run_prepare(env=self.env(PHONE_PIN=PIN))
        self.assertEqual(prepare.code, 0, prepare.stderr)
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "2\n"
        )

        restore = self.run_prepare("--restore", "--json")
        self.assertEqual(restore.code, 0, restore.stderr)
        self.assertEqual(
            json.loads(restore.stdout),
            {"serial": "R58M12345AB", "restored": True, "stay_on": "ac|usb|wireless"},
        )
        self.assertTrue(
            any(
                " ".join(call).endswith(
                    "settings put global stay_on_while_plugged_in 7"
                )
                for call in restore.calls
            )
        )
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "7\n"
        )
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_restore_without_a_record_is_usage(self) -> None:
        result = self.run_prepare("--restore")
        self.assertEqual(result.code, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("no recorded stay_on_while_plugged_in", result.stderr)
        self.assertEqual(self.mutating_calls(result), [])

    def test_ambiguous_tcp_only_exits_3_with_zero_mutations(self) -> None:
        self.fixture("tcp_only_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("more than one transport", result.stderr)
        self.assertEqual(self.mutating_calls(result), [])
        self.assertEqual(result.calls, [["devices", "-l"]])
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_no_pin_exits_5_before_changing_anything(self) -> None:
        self.locked_screen_off()
        result = self.run_prepare("--json")
        self.assertEqual(result.code, 5)
        self.assertEqual(result.stdout, "")
        self.assertIn("no usable PIN", result.stderr)
        self.assertEqual(self.mutating_calls(result), [])
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_lockout_restores_stay_on_and_exits_4(self) -> None:
        self.fixture("usb_tcp_same_phone").fixture("lockout_timer")
        self.pin(PIN)
        self.write_fixture("stay_on.txt", "7\n")
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 4)
        self.assertEqual(json.loads(result.stdout)["keyguard"], "showing")
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "7\n"
        )
        self.assertTrue(
            any(
                " ".join(call).endswith(
                    "settings put global stay_on_while_plugged_in 7"
                )
                for call in result.calls
            )
        )
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_wrong_pin_restores_stay_on_and_exits_1(self) -> None:
        self.locked_screen_off()
        result = self.run_prepare(
            "--json", "--attempts", "1", env=self.env(PHONE_PIN="000111")
        )
        self.assertEqual(result.code, 1)
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "7\n"
        )
        self.assertFalse((self.tmp / "stay_on.json").exists())

    def test_a_transport_restart_after_the_pin_still_prepares(self) -> None:
        # This phone restarts adbd while the PIN is entered. The restart heals
        # itself here, so a run that set stay-on and unlocked must exit 0 and
        # keep the record, not roll the setting back.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("stay_on.txt", "7\n")
        self.write_fixture("transport_restart_after_pin", "")
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["keyguard"], "dismissed")
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "2\n"
        )
        self.assertEqual(
            json.loads((self.tmp / "stay_on.json").read_text(encoding="utf-8"))[
                "previous"
            ],
            "7",
        )

    def test_a_failing_restore_is_reported_not_raised(self) -> None:
        # The rollback can fail too. 0.1.5 died there with `NameError: name
        # 'AdbError' is not defined`, which left the flipped setting and the
        # record behind instead of the one-line report.
        self.locked_screen_off()
        self.write_fixture("restore_fails", "")
        result = self.run_prepare(
            "--json", "--attempts", "1", env=self.env(PHONE_PIN="000111")
        )
        self.assertEqual(result.code, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("NameError", result.stderr)
        self.assertIn(
            "could not restore stay_on_while_plugged_in=7", result.stderr
        )
        # The write-back failed, so the applied value stays and the record is
        # gone: a retry with a stale record would restore the wrong value.
        self.assertEqual(
            (self.fixtures / "stay_on.txt").read_text(encoding="utf-8"), "2\n"
        )
        self.assertFalse((self.tmp / "stay_on.json").exists())


class PrepareContractTests(PhoneStateCase):
    def test_no_pin_option_and_no_pin_in_output(self) -> None:
        self.assertNotIn("--pin", build_parser()._option_string_actions)
        help_result = self.run_prepare("--help")
        self.assertEqual(help_result.code, 0)
        self.assertIn("--stay-on", help_result.stdout)
        self.assertIn("--restore", help_result.stdout)
        self.assertNotIn("--pin ", help_result.stdout)

        self.fixture("usb_tcp_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        result = self.run_prepare("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assert_pin_absent(PIN, result)

    def test_stay_on_alone_means_usb(self) -> None:
        self.fixture("usb_tcp_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        result = self.run_prepare(
            "--json", "--stay-on", env=self.env(PHONE_PIN=PIN)
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["stay_on"], "usb")

    def test_version_comes_from_the_package(self) -> None:
        result = self.run_prepare("--version")
        self.assertEqual(result.code, 0)
        self.assertEqual(result.stdout, f"phone-prepare {__version__}\n")
        self.assertEqual(result.stderr, "")

    def test_pyproject_wires_the_prepare_script(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('phone-prepare = "phone_tools.prepare:main"', text)


if __name__ == "__main__":
    unittest.main()
