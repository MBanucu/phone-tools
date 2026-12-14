"""Stay-on bookkeeping shared by phone-prepare and phone-reboot.

`svc power stayon` is a one-way switch: it overwrites
`settings get global stay_on_while_plugged_in`, so the useful value is the one
that was there *before*. This module reads that raw value, records it next to a
per-user state file, and writes it back verbatim. A record names the phone it
belongs to; restoring a different phone's value is refused rather than guessed.

The record is deliberately small JSON, not a lock or a daemon. A suite that
prefers to undo the change itself can read the printed previous value and call
`settings put global` without this package.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .adb import Adb, AdbError

SETTING = "stay_on_while_plugged_in"
MODES = ("usb", "ac", "wireless", "none")
_MASKS = {"usb": "2", "ac": "1", "wireless": "4"}


def record_path(env: Mapping[str, str] | None = None) -> Path:
    """Where the previous stay-on value is kept between invocations.

    `$PHONE_TOOLS_STATE` names the file directly (tests use it); otherwise the
    XDG state directory, falling back to `~/.local/state`.
    """
    env = os.environ if env is None else env
    explicit = env.get("PHONE_TOOLS_STATE", "").strip()
    if explicit:
        return Path(explicit)
    state_home = env.get("XDG_STATE_HOME", "").strip()
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    return base / "phone-tools" / "stay_on.json"


@dataclass(frozen=True)
class Record:
    serial: str
    previous: str
    applied: bool

    def to_json(self) -> dict[str, object]:
        return {
            "serial": self.serial,
            "previous": self.previous,
            "applied": self.applied,
        }

    @classmethod
    def from_json(cls, payload: object) -> "Record | None":
        if not isinstance(payload, dict):
            return None
        serial = payload.get("serial")
        previous = payload.get("previous")
        applied = payload.get("applied")
        if not isinstance(serial, str) or not isinstance(previous, str):
            return None
        if not isinstance(applied, bool):
            return None
        return cls(serial=serial, previous=previous, applied=applied)


def read_previous(adb: Adb, serial: str) -> str | None:
    """The raw setting, or None when it cannot be read or recognised.

    `null` is a real settings answer (the key is unset) and is kept; an empty
    or garbled answer is not a value a safe restore could write back.
    """
    raw = adb.shell(serial, "settings", "get", "global", SETTING).strip()
    if raw == "null" or raw.isdigit():
        return raw
    return None


def apply_stay_on(adb: Adb, serial: str, mode: str) -> None:
    """Run `svc power stayon MODE`; `none` is the caller's no-op."""
    if mode == "none":
        return
    if mode not in _MASKS:
        raise ValueError(f"unknown stay-on mode {mode!r}")
    adb.run(["-s", serial, "shell", "svc", "power", "stayon", mode])


def restore_stay_on(adb: Adb, serial: str, previous: str) -> None:
    """Write the recorded raw value back, including an unset `null`."""
    if previous == "null":
        adb.run(
            ["-s", serial, "shell", "settings", "delete", "global", SETTING]
        )
    else:
        adb.run(
            [
                "-s",
                serial,
                "shell",
                "settings",
                "put",
                "global",
                SETTING,
                previous,
            ]
        )


def read_record(path: Path) -> Record | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return Record.from_json(payload)


def write_record(path: Path, record: Record) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(record.to_json(), separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def clear_record(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


class StayOnError(RuntimeError):
    """The setting cannot be changed with a value that can be restored."""


def begin(
    adb: Adb,
    serial: str,
    mode: str,
    path: Path,
) -> tuple[str | None, bool]:
    """Record the previous value, then apply `mode`.

    Returns `(previous, changed)`. Raises StayOnError before touching the
    setting when the current value is unreadable. If the write itself fails,
    the record is removed and the previous value is put back on a best-effort
    basis, so the caller only sees the exception and a clean device.
    """
    previous = read_previous(adb, serial)
    changed = mode != "none"
    if changed and previous is None:
        raise StayOnError(
            "cannot read stay_on_while_plugged_in; refusing to change a "
            "setting that could not be restored"
        )
    if previous is not None:
        write_record(path, Record(serial, previous, False))
    try:
        apply_stay_on(adb, serial, mode)
        if changed:
            write_record(path, Record(serial, previous, True))
    except (AdbError, OSError):
        if changed and previous is not None:
            try:
                restore_stay_on(adb, serial, previous)
            except AdbError:
                pass
        clear_record(path)
        raise
    return previous, changed


def undo(
    adb: Adb, serial: str, previous: str, path: Path
) -> str | None:
    """Put the recorded value back and drop the record.

    Returns an error message when the write-back failed; the record is gone
    either way because a retry with stale data would restore the wrong value.
    """
    error: str | None = None
    try:
        restore_stay_on(adb, serial, previous)
    except AdbError as exc:
        error = str(exc)
    clear_record(path)
    return error
