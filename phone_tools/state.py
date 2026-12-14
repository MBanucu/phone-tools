"""phone-state: print one JSON object describing the selected phone.

Every value is read from the device or from the environment. A field that the
device output does not expose is `unknown` (or `null` for pin_source); it is
never rounded up to the answer a caller wants to hear. The PIN itself is only
ever detected, never read into this process's output.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping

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

DEFAULT_SECRETS = "/etc/nixos/phone-socks-secrets"

_DISPLAY_RE = re.compile(r"^[ \t]*Display State[ \t]*=[ \t]*([A-Za-z_]+)", re.M)
_POWER_RE = re.compile(r"^[ \t]*mWakefulness[ \t]*=[ \t]*([A-Za-z_]+)", re.M)
_KEYGUARD_RE = re.compile(
    r"\bmIsKeyguardShowing[ \t]*[:=][ \t]*(true|false)\b", re.I
)
_BOUNCER_RE = re.compile(r"\bmBouncerVisible[ \t]*[:=][ \t]*(true|false)\b", re.I)
# Some images (the API 35 AVD is one) do not expose mIsKeyguardShowing in the
# SystemUI service dump. WindowManager's policy dump always prints the
# KeyguardServiceDelegate block, whose own state line is a bare `showing=`.
_KEYGUARD_DELEGATE_RE = re.compile(
    r"^[ \t]*KeyguardServiceDelegate[ \t]*$", re.M
)
_DELEGATE_SHOWING_RE = re.compile(
    r"^[ \t]*showing[ \t]*=[ \t]*(true|false)[ \t]*$", re.M
)
_LOCKOUT_DEADLINE_RE = re.compile(
    r"\b(?:mKeyguardLockoutDeadline|mLockoutAttemptDeadline|mLockoutDeadline|"
    r"LockoutAttemptDeadline)[ \t]*[=:][ \t]*(-?\d+)\b"
)
_LOCKOUT_BOOL_RE = re.compile(
    r"\b(?:mIsLockedOut|mLockoutActive|mKeyguardLockedOut)[ \t]*[:=][ \t]*"
    r"(true|false)\b",
    re.I,
)

# ON is the only state that means the panel is usable. DOZE is the AOD and the
# suspend states are the panel off; both answer "off" rather than "on".
_DISPLAY_STATES = {
    "on": "on",
    "off": "off",
    "doze": "off",
    "doze_suspend": "off",
    "off_suspend": "off",
    "suspend": "off",
}
_POWER_STATES = {
    "awake": "on",
    "asleep": "off",
    "dozing": "off",
    "dreaming": "off",
    "quiescent": "off",
}
_STAY_ON_BITS = ((1, "ac"), (2, "usb"), (4, "wireless"))


def _agreed(states: Iterable[str]) -> str:
    known = {state for state in states if state != "unknown"}
    return known.pop() if len(known) == 1 else "unknown"


def parse_screen(display_text: str, power_text: str) -> str:
    """`on`/`off` only when display and power agree, else `unknown`."""
    display = _agreed(
        _DISPLAY_STATES.get(value.lower(), "unknown")
        for value in _DISPLAY_RE.findall(display_text)
    )
    power = _agreed(
        _POWER_STATES.get(value.lower(), "unknown")
        for value in _POWER_RE.findall(power_text)
    )
    if display == power and display != "unknown":
        return display
    return "unknown"


def _unique_bool(pattern: re.Pattern[str], text: str) -> bool | None:
    values = {value.lower() for value in pattern.findall(text)}
    if len(values) != 1:
        return None
    return values.pop() == "true"


def parse_lockout(text: str) -> str:
    """`none`, `timer` or `unknown` from the SystemUI lock-screen state.

    A LockPatternUtils deadline is elapsed-realtime milliseconds; any positive
    value means the device is counting down, zero means no lockout. Some builds
    expose a boolean instead, and some expose neither.
    """
    deadlines = [int(value) for value in _LOCKOUT_DEADLINE_RE.findall(text)]
    if deadlines:
        if any(value > 0 for value in deadlines):
            return "timer"
        if all(value == 0 for value in deadlines):
            return "none"
        return "unknown"
    flagged = _unique_bool(_LOCKOUT_BOOL_RE, text)
    if flagged is True:
        return "timer"
    if flagged is False:
        return "none"
    return "unknown"


def parse_keyguard_delegate(text: str) -> str:
    """`showing`, `dismissed` or `unknown` from `dumpsys window policy`.

    The delegate block starts with its class name and prints `showing=` second.
    Read only that block: other sections of the policy dump have unrelated
    `showing` fields. A missing block or line is `unknown`, never dismissed.
    """
    header = _KEYGUARD_DELEGATE_RE.search(text)
    if header is None:
        return "unknown"
    match = _DELEGATE_SHOWING_RE.search(text, header.end(), header.end() + 2000)
    if match is None:
        return "unknown"
    return "showing" if match.group(1).lower() == "true" else "dismissed"


def parse_systemui(text: str) -> dict[str, str]:
    showing = _unique_bool(_KEYGUARD_RE, text)
    visible = _unique_bool(_BOUNCER_RE, text)
    return {
        "keyguard": "unknown" if showing is None else ("showing" if showing else "dismissed"),
        "bouncer": "unknown" if visible is None else ("visible" if visible else "hidden"),
        "lockout": parse_lockout(text),
    }


def parse_stay_on(text: str) -> str:
    value = text.strip()
    if not value.isdigit():
        return "unknown"
    mask = int(value)
    if mask == 0:
        return "none"
    if mask & ~7:
        return "unknown"
    return "|".join(name for bit, name in _STAY_ON_BITS if mask & bit)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1].strip()
    return value


def resolve_pin_source(
    env: Mapping[str, str] | None = None,
    default_secrets: str = DEFAULT_SECRETS,
) -> str | None:
    """`env`, `file` or None. The PIN value never leaves this function."""
    env = os.environ if env is None else env
    if env.get("PHONE_PIN", "").strip():
        return "env"
    path = env.get("PHONE_SECRETS", "").strip() or default_secrets
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, sep, value = line.partition("=")
                if sep and key.strip() == "PHONE_PIN" and _unquote(value):
                    return "file"
    except OSError:
        return None
    return None


# The SystemUI service dump is several megabytes on some phones (2.4 MB here)
# and the whole of it buys nothing: mBouncerVisible sits within the first
# kilobytes and mIsKeyguardShowing within the first tens. Reading it through
# `head -c` closes the pipe on the device, so the megabytes are never sent over
# adb.
SYSTEMUI_PREFIX = 262144

# The four reads a state needs are one adb call, not four: a round trip costs
# about 60 ms on this phone before any work starts, and a run of `phone-unlock`
# collected three times. Each dump is announced by a marker line the splitter
# below recognises, so a section that never arrived reads as `unknown` instead
# of shifting the others.
SECTION_MARKERS = ("display", "power", "systemui", "stay_on")
SECTION_RE = re.compile(r"^__phone_tools:([a-z_]+)__$", re.M)
STATE_SCRIPT = "\n".join(
    (
        "echo '__phone_tools:display__'",
        "dumpsys display",
        "echo '__phone_tools:power__'",
        "dumpsys power",
        "echo '__phone_tools:systemui__'",
        "dumpsys activity service com.android.systemui 2>/dev/null"
        f" | head -c {SYSTEMUI_PREFIX}",
        "echo '__phone_tools:stay_on__'",
        "settings get global stay_on_while_plugged_in",
    )
)


def _sections(text: str) -> dict[str, str]:
    """Split the state script's output into its marked sections."""
    sections: dict[str, str] = {}
    matches = list(SECTION_RE.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[match.group(1)] = text[match.end() : end]
    return sections


def _state_text(adb: Adb, serial: str) -> str:
    """One adb call carrying every dump a state read needs."""
    try:
        return adb.shell_script(serial, STATE_SCRIPT)
    except AdbError:
        return ""


def _state_complete(text: str) -> bool:
    """True when the call brought back the markers the state can be read from."""
    sections = _sections(text)
    return (
        bool(_DISPLAY_RE.search(sections.get("display", "")))
        and bool(_POWER_RE.search(sections.get("power", "")))
        and bool(_BOUNCER_RE.search(sections.get("systemui", "")))
    )


def _read_with_retry(
    read: Callable[[], str],
    complete: Callable[[str], bool],
) -> str:
    """Read one dump, retrying once when the expected marker is absent.

    A busy phone can close the pipe mid-dump. A second read costs one round
    trip; a third would only delay the honest `unknown`.
    """
    text = read()
    if not complete(text):
        text = read()
    return text


def collect(
    adb: Adb, device: Device, env: Mapping[str, str] | None = None
) -> dict[str, object]:
    serial = device.serial
    text = _read_with_retry(lambda: _state_text(adb, serial), _state_complete)
    sections = _sections(text)
    display = sections.get("display", "")
    power = sections.get("power", "")
    systemui = sections.get("systemui", "")
    stay_on = sections.get("stay_on", "")

    lock_screen = parse_systemui(systemui)
    keyguard = lock_screen["keyguard"]
    if keyguard == "unknown":
        # The optional fallback must not turn an unanswered keyguard into an
        # adb failure: a state read that got this far still reports unknown.
        try:
            policy = _read_with_retry(
                lambda: adb.shell(serial, "dumpsys", "window", "policy"),
                lambda text: "KeyguardServiceDelegate" in text,
            )
        except AdbError:
            policy = ""
        keyguard = parse_keyguard_delegate(policy)
    return {
        "serial": serial,
        "transport": device.transport,
        "screen": parse_screen(display, power),
        "keyguard": keyguard,
        "bouncer": lock_screen["bouncer"],
        "lockout": lock_screen["lockout"],
        "stay_on": parse_stay_on(stay_on),
        "pin_source": resolve_pin_source(env),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phone-state",
        description=(
            "Print one JSON object describing the selected phone's display, "
            "keyguard, bouncer, lockout, stay-on setting and PIN source. "
            "Anything the device does not expose is reported as unknown; the "
            "PIN itself is never printed."
        ),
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
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    adb = Adb(args.adb)
    requested = args.serial or os.environ.get("ANDROID_SERIAL") or None
    try:
        device = choose(parse_devices(adb.devices()), requested)
    except AdbError as exc:
        print(f"phone-state: {exc}", file=sys.stderr)
        return 3
    except SelectionError as exc:
        print(f"phone-state: {exc}", file=sys.stderr)
        print(describe(exc.devices), file=sys.stderr)
        return 3

    state = collect(adb, device)
    print(json.dumps(state, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
