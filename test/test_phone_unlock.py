"""End-to-end tests for phone-unlock against the fake adb.

The fake keyguard accepts the PIN in `correct_pin.txt`, copies
`bouncer_systemui.txt` when `wm dismiss-keyguard` arrives and can switch to
`lockout_systemui.txt` after a wrong entry. Every recorded adb argv is checked
for the PIN; it travels only on stdin, so it must never be there.
"""

from __future__ import annotations

import json
import subprocess
import unittest

from phone_tools import __version__
from phone_tools.unlock import PIN_SCRIPT, VERIFY_SCRIPT, build_parser
from test.harness import ROOT, PhoneStateCase

PIN = "918273"
WRONG = "000111"


class VerifyScriptTests(unittest.TestCase):
    """The poll loop runs on the phone, so its shape is part of the product."""

    def test_the_cheap_policy_dump_is_asked_first(self) -> None:
        # `dumpsys window policy` is about 3 KB here and carries the
        # KeyguardServiceDelegate block; the SystemUI service dump is 2.4 MB.
        # Asking the big one first cost ten multi-megabyte dumps per unlock.
        policy_at = VERIFY_SCRIPT.index("dumpsys window policy")
        systemui_at = VERIFY_SCRIPT.index(
            "dumpsys activity service com.android.systemui"
        )
        self.assertLess(policy_at, systemui_at)

    def test_the_systemui_fallback_reads_a_bounded_prefix(self) -> None:
        # Polling the whole dump ten times took adbd down on this phone (`adb:
        # device offline`, and a new adbd pid afterwards), so the fallback may
        # not be a full read. The markers sit in the first tens of kilobytes.
        lines = VERIFY_SCRIPT.splitlines()
        dumps = [
            index
            for index, line in enumerate(lines)
            if "dumpsys activity service com.android.systemui" in line
        ]
        self.assertEqual(len(dumps), 1)
        self.assertIn("head -c", " ".join(lines[dumps[0] + 1 : dumps[0] + 3]))

    def test_the_pin_script_waits_for_the_bouncer(self) -> None:
        # `wm dismiss-keyguard` raises the bouncer about 0.5 s later here, and
        # digits typed before that are lost with the attempt.
        self.assertLess(
            PIN_SCRIPT.index("mBouncerVisible"), PIN_SCRIPT.index("input text")
        )
        self.assertIn("head -c", PIN_SCRIPT)
        # The clock is the bound, not a poll count: the wait ends as soon as
        # the bouncer answers and never runs past the deadline.
        self.assertIn("deadline", PIN_SCRIPT)
        self.assertIn("2000", PIN_SCRIPT)
        self.assertNotIn("sleep", PIN_SCRIPT)
        self.assertNotIn("for i in", PIN_SCRIPT)


class UnlockFlowTests(PhoneStateCase):
    def test_the_pin_is_not_typed_before_the_bouncer_is_up(self) -> None:
        # The fake drops a PIN typed without waiting for the bouncer, which is
        # what the phone does: without the wait the attempt is spent on a lock
        # screen that is still animating in.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("bouncer_delayed", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "unlocked")
        self.assertEqual(len(self.pin_entries(result)), 1)

    def test_a_pin_entry_that_loses_the_transport_still_reports_the_unlock(self) -> None:
        # adbd restarts under the entry on this phone and the digits land
        # before it does, so an entry that returns `device offline` must not
        # end the run: the state read decides.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("pin_transport_fails", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["action"], "unlocked")
        self.assertEqual(body["attempts"], 1)

    def test_a_stray_digit_does_not_corrupt_the_next_entry(self) -> None:
        # An entry that dies mid-typing can leave part of the PIN in the
        # bouncer. Typing on top of that spends a guess on a string nobody
        # typed, so the entry clears the field first.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("field.txt", "12")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["action"], "unlocked")
        self.assertEqual(body["attempts"], 1)

    def test_an_entry_that_never_landed_does_not_spend_an_attempt(self) -> None:
        # The digits never reached the field, so the attempt was not used: one
        # more entry inside the same attempt must unlock, not a second PIN.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("pin_failures.txt", "1\n")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["action"], "unlocked")
        self.assertEqual(body["attempts"], 1)

    def test_entries_that_never_land_still_end_locked_not_3(self) -> None:
        # Every entry loses its digits but the phone keeps answering, so adb
        # worked and the phone did not: exit 1, not a claim about the transport.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("pin_failures.txt", "9\n")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 1)
        self.assertEqual(json.loads(result.stdout)["action"], "locked")
        self.assertEqual(len(self.pin_entries(result)), 4)  # 2 attempts, 2 entries

    def test_a_pin_entry_with_no_transport_left_still_exits_3(self) -> None:
        # A USB serial cannot be reconnected by `adb connect`, so a transport
        # that stays gone is exit 3 with no JSON, not a claim about the
        # keyguard.
        self.fixture("usb_tcp_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("pin_transport_fails", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("did not come back", result.stderr)

    def test_a_failed_verify_is_not_a_verdict(self) -> None:
        # The verify round trip can fail after an entry that landed; the state
        # read afterwards is what decides, so the run must not stop there.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("verify_fails", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "unlocked")
        self.assertEqual(len(self.pin_entries(result)), 1)

    def test_a_transport_restart_after_the_pin_still_reports_the_unlock(self) -> None:
        # This phone restarts adbd while the PIN is entered, so the transport
        # is gone for a second after a working entry. 0.1.5 reported exit 3
        # with no JSON for exactly that.
        self.fixture("tcp_device").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("transport_restart_after_pin", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertEqual(body["action"], "unlocked")
        self.assertEqual(body["keyguard"], "dismissed")
        self.assertEqual(body["attempts"], 1)
        self.assertIn(["connect", "192.0.2.9:5555"], result.calls)

    def test_a_usb_transport_cannot_be_reconnected_and_fails_fast(self) -> None:
        # `adb connect` only helps a TCP serial. With the transport gone for
        # good, the PIN cannot be typed at all, so exit 3 with no JSON is the
        # honest answer rather than a claim about the keyguard.
        self.fixture("usb_tcp_same_phone").fixture("screen_off_locked")
        self.pin(PIN)
        self.write_fixture("transport_restart_after_pin", "")
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")

    def test_keyguard_dismissed_is_success_and_types_nothing(self) -> None:
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "serial": "R58M12345AB",
                "action": "already",
                "attempts": 0,
                "screen": "on",
                "keyguard": "dismissed",
                "bouncer": "hidden",
                "lockout": "none",
                "pin_source": "env",
            },
        )
        self.assertEqual(self.pin_entries(result), [])
        self.assert_pin_absent(PIN, result)

    def test_screen_off_is_woken_then_unlocked_with_one_entry(self) -> None:
        self.fixture("screen_off_locked")
        self.pin(PIN)
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "unlocked")
        self.assertEqual(payload["attempts"], 1)
        self.assertEqual(payload["screen"], "on")
        self.assertEqual(payload["keyguard"], "dismissed")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assertTrue(
            any(
                "KEYCODE_WAKEUP" in argument
                for call in result.calls
                for argument in call
            )
        )
        self.assert_pin_absent(PIN, result)

    def test_bouncer_visible_gets_one_entry_then_success(self) -> None:
        self.fixture("bouncer_visible")
        self.pin(PIN)
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "unlocked")
        self.assertEqual(payload["attempts"], 1)
        self.assertEqual(payload["keyguard"], "dismissed")
        self.assertEqual(payload["bouncer"], "hidden")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assert_pin_absent(PIN, result)

    def test_a_multi_megabyte_systemui_dump_still_verifies(self) -> None:
        # The XPLORE 2's SystemUI dump is ~2.9 MB. Copying it into a shell
        # variable and printf-ing it back execs /system/bin/printf with an
        # argument list over the kernel limit, which used to make a successful
        # unlock exit 3. The verify loop pipes the dump into grep instead.
        self.fixture("screen_off_locked")
        self.pin(PIN)
        (self.fixtures / "bouncer_systemui.txt").unlink()
        state = (
            "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n"
            "KeyguardStateController:\n"
            "  mIsKeyguardShowing: true\n"
            "  mBouncerVisible=true\n"
        )
        padding = "  ServiceRecord{deadbeef u0 com.example/.Service}\n" * 40_000
        self.write_fixture("systemui.txt", state + padding)
        self.assertGreater(
            (self.fixtures / "systemui.txt").stat().st_size, 131_072
        )
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "unlocked")
        self.assertEqual(len(self.pin_entries(result)), 1)

    def test_the_fake_rejects_the_printf_form_of_the_verify_script(self) -> None:
        # What the old code did: one script argument that printf's the dump.
        # This keeps the fake's ARG_MAX model honest, so the fix above cannot
        # silently regress to a suite that passes on a small fixture only.
        self.write_fixture(
            "systemui.txt", "mIsKeyguardShowing: false\n" + "x" * 200_000
        )
        fake = str(ROOT / "test" / "fake_adb" / "adb")
        proc = subprocess.run(
            [
                fake,
                "-s",
                "R58M12345AB",
                "shell",
                "state=$(dumpsys activity service com.android.systemui); "
                "printf '%s\\n' \"$state\"",
            ],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Argument list too long", proc.stderr)

    def test_wrong_then_right_within_the_cap(self) -> None:
        self.fixture("bouncer_visible")
        self.pin(PIN)
        self.write_fixture("reject_first")
        result = self.run_unlock(
            "--json", "--attempts", "2", env=self.env(PHONE_PIN=PIN)
        )
        self.assertEqual(result.code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "unlocked")
        self.assertEqual(payload["attempts"], 2)
        self.assertEqual(len(self.pin_entries(result)), 2)
        self.assert_pin_absent(PIN, result)

    def test_wrong_twice_exits_1_after_exactly_two_entries(self) -> None:
        self.fixture("bouncer_visible")
        self.pin(PIN)
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=WRONG))
        self.assertEqual(result.code, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "locked")
        self.assertEqual(payload["attempts"], 2)
        self.assertEqual(payload["keyguard"], "showing")
        self.assertEqual(len(self.pin_entries(result)), 2)
        self.assert_pin_absent(WRONG, result)
        self.assert_pin_absent(PIN, result)

    def test_attempts_are_capped_at_five(self) -> None:
        self.fixture("bouncer_visible")
        self.pin(PIN)
        result = self.run_unlock(
            "--json", "--attempts", "9", env=self.env(PHONE_PIN=WRONG)
        )
        self.assertEqual(result.code, 1)
        self.assertEqual(json.loads(result.stdout)["attempts"], 5)
        self.assertEqual(len(self.pin_entries(result)), 5)
        self.assert_pin_absent(WRONG, result)


class LockoutTests(PhoneStateCase):
    def test_lockout_before_the_attempt_exits_4_with_no_entry(self) -> None:
        self.fixture("lockout_timer")
        self.pin(PIN)
        result = self.run_unlock("--json", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 4)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "lockout")
        self.assertEqual(payload["attempts"], 0)
        self.assertEqual(payload["lockout"], "timer")
        self.assertEqual(self.pin_entries(result), [])
        self.assertFalse(
            any(
                "KEYCODE_WAKEUP" in argument
                for call in result.calls
                for argument in call
            )
        )
        self.assert_pin_absent(PIN, result)

    def test_lockout_after_the_first_wrong_attempt_stops_at_one_entry(self) -> None:
        self.fixture("lockout_after_wrong")
        self.pin(PIN)
        result = self.run_unlock(
            "--json", "--attempts", "5", env=self.env(PHONE_PIN=WRONG)
        )
        self.assertEqual(result.code, 4)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["action"], "lockout")
        self.assertEqual(payload["attempts"], 1)
        self.assertEqual(payload["lockout"], "timer")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assert_pin_absent(WRONG, result)


class PinSourceTests(PhoneStateCase):
    def test_missing_secrets_file_exits_5_and_names_the_file(self) -> None:
        result = self.run_unlock()
        self.assertEqual(result.code, 5)
        self.assertEqual(result.stdout, "")
        self.assertIn(str(self.tmp / "no-such-secrets"), result.stderr)
        self.assertIn("$PHONE_PIN", result.stderr)
        self.assertIn("--pin-file", result.stderr)
        self.assertIn("PHONE_PIN=", result.stderr)
        self.assertEqual(self.pin_entries(result), [])
        self.assertNotIn("sudo", result.stderr)

    def test_pin_file_option_works(self) -> None:
        self.fixture("bouncer_visible")
        secrets = self.tmp / "secrets"
        secrets.write_text(f"PHONE_PIN={PIN}\n", encoding="utf-8")
        self.pin(PIN)
        result = self.run_unlock(
            "--json", "--pin-file", str(secrets), env=self.env()
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["pin_source"], "file")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assert_pin_absent(PIN, result)

    def test_phone_secrets_environment_is_the_default_file(self) -> None:
        self.fixture("bouncer_visible")
        secrets = self.tmp / "secrets"
        secrets.write_text(f"PHONE_PIN={PIN}\n", encoding="utf-8")
        self.pin(PIN)
        result = self.run_unlock(
            "--json", env=self.env(PHONE_SECRETS=str(secrets))
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["pin_source"], "file")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assert_pin_absent(PIN, result)

    def test_phone_pin_wins_over_the_file(self) -> None:
        self.fixture("bouncer_visible")
        secrets = self.tmp / "secrets"
        secrets.write_text("PHONE_PIN=555444\n", encoding="utf-8")
        self.pin(PIN)
        result = self.run_unlock(
            "--json",
            "--pin-file",
            str(secrets),
            env=self.env(PHONE_PIN=PIN),
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["pin_source"], "env")
        self.assertEqual(len(self.pin_entries(result)), 1)
        self.assert_pin_absent(PIN, result)
        self.assert_pin_absent("555444", result)


class UnlockContractTests(PhoneStateCase):
    def test_pin_is_never_logged_even_verbose_and_json(self) -> None:
        self.fixture("screen_off_locked")
        self.pin(PIN)
        result = self.run_unlock(
            "--json", "--verbose", env=self.env(PHONE_PIN=PIN)
        )
        self.assertEqual(result.code, 0, result.stderr)
        self.assertIn("attempt 1/2", result.stderr)
        self.assert_pin_absent(PIN, result)
        self.assertNotIn("input text " + PIN, json.dumps(result.calls))
        for entry in self.pin_entries(result):
            self.assertNotIn(PIN, json.dumps(entry))

    def test_human_output_reports_the_attempts(self) -> None:
        self.fixture("bouncer_visible")
        self.pin(PIN)
        result = self.run_unlock(env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(
            result.stdout, "phone-unlock: R58M12345AB unlocked after 1 attempt\n"
        )
        self.assertEqual(result.stderr, "")
        self.assert_pin_absent(PIN, result)

    def test_no_pin_option_is_rejected(self) -> None:
        result = self.run_unlock("--pin", PIN, env=self.env())
        self.assertEqual(result.code, 2)
        self.assertNotIn("--pin", build_parser()._option_string_actions)
        help_result = self.run_unlock("--help")
        self.assertEqual(help_result.code, 0)
        self.assertIn("--pin-file", help_result.stdout)
        self.assertNotIn("--pin ", help_result.stdout)

    def test_zero_attempts_is_a_usage_error(self) -> None:
        result = self.run_unlock("--attempts", "0", env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 2)
        self.assertEqual(self.pin_entries(result), [])

    def test_no_device_exits_3_before_reading_a_pin(self) -> None:
        self.fixture("no_device")
        result = self.run_unlock(env=self.env())
        self.assertEqual(result.code, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("no adb device is attached and ready", result.stderr)
        self.assertNotIn("no usable PIN", result.stderr)

    def test_ambiguous_devices_exit_3(self) -> None:
        self.fixture("two_devices")
        result = self.run_unlock(env=self.env(PHONE_PIN=PIN))
        self.assertEqual(result.code, 3)
        self.assertIn("2 different devices", result.stderr)

    def test_package_source_has_no_sudo_escalation(self) -> None:
        offenders = [
            str(path.relative_to(ROOT))
            for path in (ROOT / "phone_tools").rglob("*.py")
            if "sudo" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(offenders, [])

    def test_version_comes_from_the_package(self) -> None:
        result = self.run_unlock("--version")
        self.assertEqual(result.code, 0)
        self.assertEqual(result.stdout, f"phone-unlock {__version__}\n")
        self.assertEqual(result.stderr, "")

    def test_pyproject_wires_the_unlock_script(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('phone-unlock = "phone_tools.unlock:main"', text)


if __name__ == "__main__":
    unittest.main()
