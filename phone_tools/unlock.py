"""phone-unlock: wake if needed, raise the bouncer, type the PIN once, verify.

The order is deliberate: resolving the device and PIN before touching anything
means a missing secret or an ambiguous transport changes nothing on the phone.
An already-dismissed keyguard is success and never opens the bouncer. A wrong
PIN is followed by another state read, so a lockout stops the run instead of
spending the remaining attempts. The PIN is fed to the on-device shell on
stdin; it never appears in an adb argv or in any output, verbose included.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass

from . import __version__
from .adb import (
    Adb,
    AdbError,
    Device,
    SelectionError,
    choose,
    describe,
    parse_devices,
)
from .secrets import load_pin
from .state import collect
from .wake import run_wake

DEFAULT_ATTEMPTS = 2
MAX_ATTEMPTS = 5
# How long a transport that restarted under the entry is given to answer
# again. This phone's adbd needs about a second; an attempt spent waiting is
# cheaper than a second PIN typed for an unlock that already landed.
TRANSPORT_RECOVERY = 1.5


@dataclass(frozen=True)
class Outcome:
    """Everything a caller needs to report an unlock without re-reading prose."""

    code: int
    action: str
    attempts: int
    state: dict[str, object]
    pin_source: str
    reason: str = ""

# `wm dismiss-keyguard` raises the bouncer about half a second later on this
# phone, so digits typed straight after it land on a lock screen that is not
# listening and the attempt is spent. The script waits for the bouncer on the
# device, bounded, before it consumes stdin: one adb round trip stays one round
# trip, the host never sleeps, and a bouncer that never reports visible still
# gets a typed PIN because the state read afterwards decides.
#
# There is no `sleep` and no poll count in the wait: the clock is the bound, so
# the run ends as soon as the bouncer answers and never waits longer than the
# deadline, whatever a single poll happens to cost. `now` falls back to whole
# seconds on an image whose `date` has no `%N`.
#
# The field is cleared with eight backspaces before the digits go in, in one
# `input` call. An entry whose transport died can leave part of the PIN in the
# bouncer, and typing on top of that would spend a guess on a string nobody
# typed; backspace on an empty field is a no-op, so the entry is idempotent.
#
# `read` consumes the PIN from stdin; the remote shell expands it, so the local
# adb argv only contains this script. No `input text <pin>` argv exists on the
# host, and the PIN is not part of the command string either.
PIN_SCRIPT = r"""
bouncer() {
  dumpsys activity service com.android.systemui 2>/dev/null |
    head -c 262144 |
    grep -Eq 'mBouncerVisible[[:space:]]*[:=][[:space:]]*true'
}
now() {
  n=$(date +%s%N)
  case "$n" in
    *N*) echo $(( $(date +%s) * 1000 )) ;;
    *) echo $(( n / 1000000 )) ;;
  esac
}
deadline=$(( $(now) + 2000 ))
while [ "$(now)" -lt "$deadline" ]; do
  bouncer && break
done
IFS= read -r p
input keyevent 67 67 67 67 67 67 67 67
input text "$p"
"""

# Runs on the phone so a slow keyguard dismissal costs no host sleeps. A dump
# without the marker is not a dismissal: unknown stays locked. The policy dump
# is asked first because it is tiny (about 3 KB here against 2.4 MB for the
# SystemUI service dump) and carries the WindowManager
# KeyguardServiceDelegate block; the SystemUI dump, whose mIsKeyguardShowing
# some images (the API 35 AVD) do not print at all, is the fallback. The
# fallback reads a bounded prefix with `head -c`: the markers sit in the first
# tens of kilobytes, and ten polls have no business streaming tens of megabytes
# over the loopback transport. The dump goes straight into grep. Round-tripping
# it through a shell variable and `printf` execs /system/bin/printf with the
# whole dump as one argument, which fails with "Argument list too long" on
# this phone; grep -q also stops reading at the first match.
VERIFY_SCRIPT = r"""
dismissed() {
  dumpsys window policy 2>/dev/null |
    awk '/^[[:space:]]*KeyguardServiceDelegate[[:space:]]*$/ { found=1; next }
         found && /^[[:space:]]*showing[[:space:]]*=/ { print; exit }' |
    grep -Eq 'showing[[:space:]]*=[[:space:]]*false' && return 0
  dumpsys activity service com.android.systemui 2>/dev/null |
    head -c 262144 |
    grep -Eq 'mIsKeyguardShowing[[:space:]]*[:=][[:space:]]*false'
}
for i in 1 2 3 4 5 6 7 8 9 10; do
  if dismissed; then
    echo DISMISSED
    exit 0
  fi
  sleep 0.2
done
echo SHOWING
exit 0
"""


def _attempts(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an integer") from None
    if value < 1:
        raise argparse.ArgumentTypeError("attempts must be at least 1")
    return min(value, MAX_ATTEMPTS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phone-unlock",
        description=(
            "Clear the keyguard with the PIN from $PHONE_PIN or a secrets "
            "file. An already-unlocked phone is left untouched, attempts are "
            "bounded and the lockout state is re-read after every wrong PIN. "
            "The PIN is never accepted on the command line."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "--serial",
        metavar="SERIAL",
        help="adb serial to use (default: $ANDROID_SERIAL, else the only attached phone)",
    )
    parser.add_argument(
        "--adb",
        metavar="PATH",
        default="adb",
        help="adb executable to run (default: adb)",
    )
    parser.add_argument(
        "--pin-file",
        metavar="PATH",
        help=(
            "secrets file with a PHONE_PIN= line "
            "(default: $PHONE_SECRETS, else /etc/nixos/phone-socks-secrets)"
        ),
    )
    parser.add_argument(
        "--attempts",
        type=_attempts,
        default=DEFAULT_ATTEMPTS,
        metavar="N",
        help=f"PIN entries to allow, capped at {MAX_ATTEMPTS} (default: {DEFAULT_ATTEMPTS})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print one JSON object instead of human text",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="log the states and decisions on stderr (never the PIN)",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


def _dismiss_keyguard(adb: Adb, serial: str) -> None:
    """Raise the PIN bouncer. Failures are left for the verification step."""
    adb.shell(serial, "wm", "dismiss-keyguard")


def _enter_pin(adb: Adb, serial: str, pin: str) -> bool:
    """Type the PIN once without putting it in any argv.

    Returns False when the transport went away during the entry. This phone
    restarts adbd under an unlock, and the typing usually lands before it
    does, so the state read afterwards is the verdict and the loop can spend
    another attempt. A device that is really gone still ends as exit 3: the
    caller raises when the read stays empty even after re-attaching.
    """
    try:
        adb.shell_script(serial, PIN_SCRIPT, stdin=f"{pin}\n")
        return True
    except AdbError:
        return False


def _attempt_entry(
    adb: Adb, device: Device, pin: str, verbose: bool
) -> tuple[dict[str, object], bool]:
    """Dismiss, type, verify and read once, retrying an entry that never landed.

    An entry whose transport died before the digits arrived did not type a
    PIN, so when the read afterwards shows the keyguard still up, typing once
    more costs nothing a counted attempt would not: a wrong PIN would have
    left the keyguard up *with* the transport answering. The retry stays
    inside the same attempt, and it happens at most once.
    """
    state: dict[str, object] = {}
    typed = False
    for entry in (1, 2):
        _dismiss_keyguard(adb, device.serial)
        typed = _enter_pin(adb, device.serial, pin)
        _wait_for_keyguard(adb, device.serial)
        state = _read_after_entry(adb, device)
        if typed or _looks_dead(state) or state["keyguard"] == "dismissed":
            break
        _log(verbose, f"entry {entry} lost the transport; typing it once more")
    return state, typed


def _wait_for_keyguard(adb: Adb, serial: str) -> None:
    """Poll on the device; the state read afterwards is the real verdict.

    A poll that fails is not a verdict. This phone restarts adbd while the
    PIN is entered, so the transport can be gone for a second after an entry
    that worked; the caller re-reads the state and decides on that.
    """
    try:
        adb.shell_script(serial, VERIFY_SCRIPT)
    except AdbError:
        pass


def _looks_dead(state: Mapping[str, object]) -> bool:
    """True when a read carries the signature of a transport that went away.

    `collect` answers `unknown` for every field it could not read, so a dead
    transport looks like a phone with nothing to say; a live phone always
    answers at least one of the screen and the bouncer.
    """
    return state["screen"] == "unknown" and state["bouncer"] == "unknown"


def _read_after_entry(adb: Adb, device: Device) -> dict[str, object]:
    """Read the state, giving a restarted transport time to come back.

    This phone's adbd restarts under an unlock and takes about a second to
    answer again, so one immediate re-read would still see nothing and the
    attempt would look spent. Re-attach, then read until the state answers or
    the recovery window closes: `phone-unlock` is then allowed to report the
    unlock that landed instead of typing a second PIN.
    """
    state = collect(adb, device)
    deadline = time.monotonic() + TRANSPORT_RECOVERY
    while _looks_dead(state) and time.monotonic() < deadline:
        if not adb.attached(device.serial) and ":" in device.serial:
            adb.connect(device.serial)
        state = collect(adb, device)
    return state


def _log(verbose: bool, message: str) -> None:
    if verbose:
        print(f"phone-unlock: {message}", file=sys.stderr)


def unlock(
    adb: Adb,
    device: Device,
    pin: str,
    source: str,
    attempts: int = DEFAULT_ATTEMPTS,
    verbose: bool = False,
) -> Outcome:
    """Run the bounded unlock against an already chosen device.

    This is the shared implementation: `phone-prepare` and `phone-reboot`
    call it after their own preflight instead of reimplementing the attempt
    loop. It never prints the PIN and never puts it in an argv.
    """
    serial = device.serial
    state = collect(adb, device)
    _log(
        verbose,
        f"{serial} screen={state['screen']} "
        f"keyguard={state['keyguard']} bouncer={state['bouncer']} "
        f"lockout={state['lockout']} pin_source={source}",
    )

    if state["keyguard"] == "dismissed":
        return Outcome(0, "already", 0, state, source)
    if state["lockout"] == "timer":
        return Outcome(4, "lockout", 0, state, source)

    if state["screen"] != "on":
        _log(verbose, "panel is not on; sending KEYCODE_WAKEUP")
        woken = run_wake(adb, serial)
        state = _read_after_entry(adb, device)
        _log(verbose, f"woke={woken} screen={state['screen']}")
        if not woken:
            return Outcome(
                1,
                "locked",
                0,
                state,
                source,
                reason="could not wake the panel",
            )

    used = 0
    while used < attempts:
        if state["keyguard"] == "dismissed":
            return Outcome(0, "already", used, state, source)
        if state["lockout"] == "timer":
            return Outcome(4, "lockout", used, state, source)

        used += 1
        _log(
            verbose,
            f"attempt {used}/{attempts}: raising the bouncer and "
            "typing the PIN once",
        )
        # The state is always re-read after an entry: it both verifies the
        # unlock and catches a lockout before the next PIN is spent.
        state, typed = _attempt_entry(adb, device, pin, verbose)
        if not typed and _looks_dead(state):
            raise AdbError(
                f"{serial}: the transport went away while the PIN was typed "
                "and did not come back"
            )
        _log(
            verbose,
            f"after attempt {used}: keyguard={state['keyguard']} "
            f"bouncer={state['bouncer']} lockout={state['lockout']}",
        )
        if state["keyguard"] == "dismissed":
            return Outcome(0, "unlocked", used, state, source)
        if state["lockout"] == "timer":
            return Outcome(4, "lockout", used, state, source)

    return Outcome(1, "locked", used, state, source)


def _report(
    args: argparse.Namespace,
    serial: str,
    outcome: Outcome,
) -> None:
    if args.json:
        print(
            json.dumps(
                {
                    "serial": serial,
                    "action": outcome.action,
                    "attempts": outcome.attempts,
                    "screen": outcome.state["screen"],
                    "keyguard": outcome.state["keyguard"],
                    "bouncer": outcome.state["bouncer"],
                    "lockout": outcome.state["lockout"],
                    "pin_source": outcome.pin_source,
                },
                separators=(",", ":"),
            )
        )
        return

    if outcome.action == "already":
        message = f"phone-unlock: {serial} already unlocked"
    elif outcome.action == "unlocked":
        noun = "attempt" if outcome.attempts == 1 else "attempts"
        message = (
            f"phone-unlock: {serial} unlocked after {outcome.attempts} {noun}"
        )
    elif outcome.action == "lockout":
        message = (
            f"phone-unlock: {serial} locked out; refusing to type the PIN "
            f"(lockout {outcome.state['lockout']})"
        )
    else:
        noun = "attempt" if outcome.attempts == 1 else "attempts"
        message = (
            f"phone-unlock: {serial} still locked after {outcome.attempts} "
            f"{noun}"
        )
        if outcome.reason:
            message = f"{message} ({outcome.reason})"

    if outcome.action in ("already", "unlocked"):
        print(message)
    else:
        print(message, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    adb = Adb(args.adb)
    requested = args.serial or os.environ.get("ANDROID_SERIAL") or None
    try:
        device = choose(parse_devices(adb.devices()), requested)
    except AdbError as exc:
        print(f"phone-unlock: {exc}", file=sys.stderr)
        return 3
    except SelectionError as exc:
        print(f"phone-unlock: {exc}", file=sys.stderr)
        print(describe(exc.devices), file=sys.stderr)
        return 3

    pin, source, path = load_pin(pin_file=args.pin_file)
    if pin is None or source is None:
        print(
            "phone-unlock: no usable PIN: set $PHONE_PIN or add a "
            f"PHONE_PIN=<digits> line to {path} (or pass --pin-file PATH)",
            file=sys.stderr,
        )
        return 5

    try:
        outcome = unlock(adb, device, pin, source, args.attempts, args.verbose)
        _report(args, device.serial, outcome)
        return outcome.code
    except AdbError as exc:
        print(f"phone-unlock: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
