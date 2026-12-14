---
name: phone-tools
description: Report and change the state of an adb-attached Android phone - screen, keyguard, bouncer, lockout, stay-on and PIN source - and wake, unlock, prepare or reboot it with the five phone-tools commands (phone-state, phone-wake, phone-unlock, phone-prepare, phone-reboot).
---

# Preparing the phone

Five stdlib-only commands, one job: get the phone to a known state before a
device suite runs, and say honestly what that state is. `unknown` is never
rounded up to the answer a caller wants.

```sh
phone-state      # one JSON object: the phone's state, read-only
phone-wake       # KEYCODE_WAKEUP + verified panel on
phone-unlock     # clear the keyguard with the PIN, bounded
phone-prepare    # wake + stay-on + unlock: the preflight a suite calls
phone-reboot     # reboot, wait for boot + package manager, then optionally unlock
```

Installed here with `pip install phone-tools` from PyPI; anywhere else the
same, or `nix run github:MBanucu/phone-tools`. Check with
`phone-state --version`.

## The one call a suite makes

```sh
export ANDROID_SERIAL=127.0.0.1:5555
phone-prepare --json --stay-on || exit 1
```

Stop on a non-zero exit. Do not read a failed prepare as "probably fine": the
exit code is the contract, and `unknown` in the JSON is not `ok`.

`phone-prepare` does three things in order, and each leaves the phone
untouched if the previous step failed:

1. **wake** — `phone-state` first; only a panel that is not `on` gets
   `KEYCODE_WAKEUP`.
2. **stay-on** — read `settings get global stay_on_while_plugged_in`, record
   the raw value, then `svc power stayon` (`usb` by default). The record is
   what makes the change reversible.
3. **unlock** — the shared bounded unlock.

Every failure after step 2 writes the recorded value back, so a failed prepare
does not leave stay-on flipped. `phone-prepare --restore` puts it back later
(also with `--json`, printing `{serial,restored,stay_on}`). The raw value is
written back verbatim, but `stay_on` in that JSON is the *parsed* label, so a
correct restore of a mask this build cannot name reports `"unknown"` — for
example `{"restored":true,"stay_on":"unknown"}`. Gate on `restored`, then
read `settings get global stay_on_while_plugged_in` if the raw value matters.

`--stay-on none` leaves the setting alone; `usb` / `ac` / `wireless` set the
matching mask bit.

## Picking the device

`--serial` wins, then `$ANDROID_SERIAL`, then the only attached phone. The rule
is conservative on purpose: two different phones are ambiguous even if one is
on USB, and the error lists what `adb devices -l` saw.

A phone can be attached twice (USB plus wireless debugging). Those are grouped
by model/device fingerprint, and the USB entry is preferred automatically.

**On this phone that grouping fails in a confusing way.** `127.0.0.1:5555`
(TCP) and `emulator-5554` report the same `model=XPLORE_2 device=XPLORE2` and
neither is USB, so bare `phone-state` exits 3 with
`more than one transport is attached and none of them is USB`. Always name the
transport:

```sh
phone-state --serial 127.0.0.1:5555
export ANDROID_SERIAL=127.0.0.1:5555
```

## The PIN

Resolved in this order, and never accepted on a command line:

1. `$PHONE_PIN`
2. `--pin-file PATH`
3. `$PHONE_SECRETS`
4. `/etc/nixos/phone-socks-secrets` (a NixOS path; **it does not exist on this
   phone**, so without 1-3 every unlock exits 5)

The file is a `PHONE_PIN=<digits>` line. The digits are piped to the on-device
shell on stdin and typed with `input text`; they never reach an adb argv, the
`--verbose` log, or any output. `phone-state` reports only the *source*
(`env`, `file`, or `null`).

## Exit codes

| code | meaning |
|---|---|
| 0 | the phone reached the asked-for state (already-good counts) |
| 1 | adb worked but the phone did not: panel will not come on, still locked after the attempts, boot timeout |
| 2 | refused before changing anything: no stay-on record to restore, record belongs to another phone, state file not writable, reboot not confirmed |
| 3 | adb failed, or no single device could be chosen without guessing |
| 4 | lockout timer active: the PIN was not typed |
| 5 | no usable PIN: nothing was touched |

Exit 3 is a verdict about **adb**, not about the phone. Mostly it comes before
a PIN is typed: the device listing or the selection failed. After a PIN was
typed it means the transport stayed gone. Typing the PIN can take adbd down —
this phone restarts it mid-entry — so a failed verify poll is not a verdict:
`phone-unlock` re-reads the state, re-attaches a TCP serial once with `adb
connect` when the read shows the screen and bouncer both missing, and reports
what the state says. Exit 3 there prints no state, so read `phone-state`
before concluding the phone is still locked.

## JSON

`phone-state` always prints JSON (there is no `--json` flag); the others print
human text unless given `--json`. `--verbose` logs decisions to stderr.

| command | keys |
|---|---|
| `phone-state` | serial, transport, screen, keyguard, bouncer, lockout, stay_on, pin_source |
| `phone-wake` | serial, screen, action (`already`/`woke`/`failed`) |
| `phone-unlock` | serial, action (`already`/`unlocked`/`lockout`/`locked`), attempts, screen, keyguard, bouncer, lockout, pin_source |
| `phone-prepare` | serial, transport, screen, keyguard, stay_on, pin_source |
| `phone-reboot` | serial, transport, boot_completed, pm_ready, screen, keyguard, stay_on, pin_source |

Values worth knowing:

- `screen` — `on`/`off` only when `dumpsys display` and `dumpsys power` agree;
  otherwise `unknown`. `doze` is `off`.
- `keyguard` — `showing`/`dismissed`/`unknown`, from the SystemUI service dump,
  falling back to the `KeyguardServiceDelegate` block of `dumpsys window
  policy`. The second read only runs when the first answered `unknown`.
- `bouncer` — `visible`/`hidden`/`unknown`: the PIN entry field.
- `lockout` — `none`/`timer`/`unknown`. `timer` means further PIN attempts are
  being spent against a countdown; stop.
- `stay_on` — `none`, `usb`, `ac`, `wireless`, or a `|` join of them; `unknown`
  when the mask has bits outside 1-7 or the read failed. Bit 8 (dock) is
  outside that range, so a phone set to stay on across AC, USB, wireless and
  dock reports `15` and this field is **permanently** `unknown` there — a
  retry will not change it. Read the setting directly instead.

## Recipes

Unlock a phone whose panel is off (wake is implicit):

```sh
phone-unlock --serial 127.0.0.1:5555 --json
phone-unlock --attempts 1 --verbose      # one try only, decisions on stderr
```

Reboot into a usable state:

```sh
phone-reboot --yes --timeout 240 --stay-on usb --unlock
```

`--yes` is required whenever stdin is not a TTY, and that check runs before any
adb call, so a script that forgot it changed nothing. The wait needs
`sys.boot_completed=1` **and** `pm path android` to answer; a boot timeout is
exit 1 and the JSON says which of the two was missing. A TCP serial is
reconnected during the wait, because a reboot drops it.

Restore stay-on after the suite:

```sh
phone-prepare --restore
```

## What breaks, and what to do

| symptom | cause | fix |
|---|---|---|
| `more than one transport is attached and none of them is USB` | two adb entries for one phone, neither USB | pass `--serial`, or set `$ANDROID_SERIAL` |
| exit 5, `no usable PIN` | nothing set, and the default secrets path is a NixOS file | `export PHONE_PIN=...` or `PHONE_SECRETS=/path` |
| exit 4, `locked out` | lockout timer from earlier wrong attempts | wait it out; do not raise `--attempts` |
| exit 2 `refusing to reboot without --yes` | non-interactive stdin in a script/CI | add `--yes` |
| exit 2 `the recorded value belongs to <serial>` | record written over USB, restore attempted over TCP | run `phone-prepare` again on the current serial, or delete the record |
| exit 2 `cannot write the stay-on record` | state dir not writable | point `$PHONE_TOOLS_STATE` at a writable file |
| `stay_on: unknown` | mask has bits outside 1-7 (dock is bit 8), or the read failed | read the setting yourself; do not assume a mode, and do not retry — on this phone it never parses |
| `screen` or `keyguard` `unknown` | a dump was truncated on a busy phone | rerun once; treat a repeat as not prepared |
| exit 1 from prepare | wake or unlock did not reach the goal | read the JSON/stderr; retrying blindly spends PIN attempts |

Stay-on bookkeeping lives in one small JSON file, `stay_on.json` under
`$XDG_STATE_HOME/phone-tools/` (default `~/.local/state/phone-tools/`), keyed
to one serial. `$PHONE_TOOLS_STATE` overrides the path. It is a record, not a
lock: a suite can undo the change itself with the `previous` value and plain
`settings put global stay_on_while_plugged_in`.

`$PHONE_TOOLS_POLL_INTERVAL` tunes the reboot poll (default 0.5 s).

## What this cannot do

- **Tap, type or screenshot.** These commands only wake, unlock, set stay-on
  and reboot. `input text <pin>` is used internally for the PIN only; for
  everything else use the `chrome-cdp` skill or `adb shell input`.
- **Type the PIN from a variable.** There is no `--pin` flag by design. Put the
  digits in `$PHONE_PIN` or the secrets file.
- **Unlock an unset PIN.** The unlock assumes a PIN keyguard; a swipe or
  pattern lock is not handled.
- **Prepare two phones in one call.** One process, one serial, one record.
