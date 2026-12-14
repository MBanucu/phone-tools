# phone-tools

![A terminal showing nix run github:MBanucu/phone-tools -- --version printing phone-state 0.1.3, then the same command's phone-state JSON with the serial redacted: transport usb, screen on, keyguard dismissed, bouncer hidden, lockout unknown, stay_on unknown, pin_source null](docs/images/phone-state.png)

The Android-side toolkit shared by the phone projects: five stdlib-only
commands that report one phone's state, wake it, clear the keyguard, prepare it
for a device suite, and wait for a reboot.

- `phone_tools/` — the Python package and the five console scripts:
  `phone-state`, `phone-wake`, `phone-unlock`, `phone-prepare`, `phone-reboot`.

The DokeOS autostart toggler is not here: it is
[`MBanucu/blackview-autostart`](https://github.com/MBanucu/blackview-autostart),
which publishes the AAR and the `autostart-allow.sh` CLI.

## Device work

Read [`AGENTS.md`](AGENTS.md) before touching a phone: `phone-prepare --json
--stay-on` first, stop on a non-zero exit, the PIN never on a command line, and
`unknown` is not success. It is the contract the phone projects point at.

## Install

```bash
pip install phone-tools                     # PyPI, all five commands
nix run github:MBanucu/phone-tools           # phone-state on the attached phone
nix run github:MBanucu/phone-tools -- --version
```

From a checkout, with no build step and no third-party dependency:

```bash
git clone https://github.com/MBanucu/phone-tools.git
cd phone-tools
pip install -e .
phone-prepare --json
```

The Nix flake exposes `packages.<system>.phone-tools` for `x86_64-linux` and
`aarch64-linux`, with `default` pointing at it, and a `devShell` that puts the
package, `python3` and `adb` on `PATH`. It reads the same version as pip:

```bash
nix build .#phone-tools
nix develop
nix run .# -- --version
```

`phone_tools/VERSION` is the single version source. `pyproject.toml`, the flake
and `.github/workflows/release.yml` all read that one file; bump it once and
the tag must match it. Every command prints `<command> <version>` for
`--version`.

## CLI contract

All five commands share one device-selection rule, one PIN rule and one set of
exit codes, so a suite can branch on the code instead of parsing prose.

| command | contract |
| --- | --- |
| `phone-state` | one JSON object describing the selected phone; never changes it |
| `phone-wake` | `KEYCODE_WAKEUP`, verified from display and power state; idempotent |
| `phone-unlock` | wake if needed, type the PIN, verify; bounded attempts, lockout-aware |
| `phone-prepare` | wake, `stay-on usb`, unlock, print the prepared state; one call per suite |
| `phone-reboot` | reboot, wait for `sys.boot_completed` and the package manager, optionally unlock |

Every command accepts `--serial`, `--adb PATH` and `--version`. The four
commands with human output also accept `--json` and `--verbose`;
`phone-state` always prints one JSON object and has neither flag. `--pin-file`
and `--attempts` are accepted by the commands that can type a PIN. `--json`
writes exactly **one compact JSON object on stdout, one line, with no prose**;
diagnostics go to stderr.

### JSON shape

The fields are stable and snake_case. `unknown` is a real value for a field the
device does not expose (and `pin_source` is `null`); it is never a guess.

| command | keys and example |
| --- | --- |
| `phone-state` | `{"serial":"R58M12345AB","transport":"usb","screen":"on","keyguard":"dismissed","bouncer":"hidden","lockout":"none","stay_on":"usb","pin_source":"file"}` |
| `phone-wake` | `{"serial":"R58M12345AB","screen":"on","action":"woke"}` — `action` is `woke`, `already` or `failed` |
| `phone-unlock` | `{"serial":"R58M12345AB","action":"unlocked","attempts":1,"screen":"on","keyguard":"dismissed","bouncer":"hidden","lockout":"none","pin_source":"file"}` |
| `phone-prepare` | `{"serial":"R58M12345AB","transport":"usb","screen":"on","keyguard":"dismissed","stay_on":"usb","pin_source":"env"}` |
| `phone-reboot` | `{"serial":"R58M12345AB","transport":"usb","boot_completed":true,"pm_ready":true,"screen":"on","keyguard":"dismissed","stay_on":"usb","pin_source":"env"}` |

`phone-prepare --restore --json` prints `{"serial":...,"restored":true,"stay_on":...}`
instead of the prepared state. The PIN itself never appears in any object.

### Exit codes

| exit | meaning |
| --- | --- |
| `0` | done, or already in the requested state |
| `1` | the device was reachable but the goal was not reached: the panel would not wake, the keyguard stayed locked, or the reboot wait timed out |
| `2` | usage error, including a missing `--yes` on a non-TTY and `--restore` with no record |
| `3` | no device, an ambiguous device, a requested serial that is not attached, adb could not run, or the state could not be read (`phone-prepare` also when the stay-on setting cannot be read) |
| `4` | lockout; the PIN was not typed again |
| `5` | no usable PIN source; `phone-reboot` exits 5 before rebooting |

Which commands use which: `phone-state` uses `0`, `2`, `3`; `phone-wake` uses
`0`, `1`, `2`, `3`; `phone-unlock`, `phone-prepare` and `phone-reboot` use all
six.

### Device selection, and the two transports

`--serial` > `$ANDROID_SERIAL` > exactly one attached phone. USB and TCP entries
with the same `model`/`device` fingerprint are treated as **one phone**, which
is normal here: the same handset is often attached over USB and wireless adb at
the same time. The USB transport is chosen even when the requested serial was
the TCP one, and the same rule applies after `phone-reboot` reconnects it.

Two different phones, no usable device, a requested serial that is not attached,
or the same fingerprint twice with no USB entry is exit `3`, with the
`adb devices -l` list on stderr. The tool never guesses and never picks the
first line `adb` printed.

### PIN resolution, and never on the command line

The PIN is resolved in this order:

1. `$PHONE_PIN` when it is non-empty;
2. `--pin-file PATH`;
3. `$PHONE_SECRETS`;
4. `/etc/nixos/phone-socks-secrets`.

There is deliberately **no `--pin`**. A PIN in `argv` is visible in `ps` and
shell history, so the value is read here, piped on stdin to the remote shell's
`read`, and passed to `input text` on the phone. It is absent from every adb
`argv`, from stdout, stderr and `--verbose`; `phone-state` only reports the
source as `env`, `file` or `null`.

If `$PHONE_SECRETS` points at a readable copy — for example
`~/.config/phone-tools/phone-socks-secrets`, a symlink to
`~/MEGA/unimportant files/phone-socks-secrets` — the tool needs no `sudo`. It
never calls `sudo` itself: an unreadable file is one message naming the file and
the two ways to provide the PIN, then exit `5`.

### Attempts and lockout

`--attempts` defaults to `2` and is capped at `5`. An already-dismissed keyguard
is success and sends no `input text`. After a wrong entry the full state is read
again; if it reports a lockout the run stops immediately with exit `4` instead
of spending the remaining attempts. Every invocation starts with a fresh
lockout read, so repeating the command cannot build a wrong-PIN loop. A build
that exposes no lockout field reports `unknown`, which is not treated as
`none`; the state read and the post-attempt recheck are what bound the damage.

## `phone-state`

`phone_tools/` is Python ≥3.10, standard library only, and shells out to `adb`;
it needs no Android SDK and no third-party package. `phone-state` prints one
JSON object and exits 0:

```json
{"serial":"R58M12345AB","transport":"usb","screen":"on","keyguard":"dismissed","bouncer":"hidden","lockout":"none","stay_on":"usb","pin_source":"file"}
```

| field | source |
| --- | --- |
| `serial`, `transport` | selected from `adb devices -l`; `transport` is `usb` or `tcp` |
| `screen` | `dumpsys display`'s `Display State=` and `dumpsys power`'s `mWakefulness=`; both must agree |
| `keyguard`, `bouncer` | `dumpsys activity service com.android.systemui`: `mIsKeyguardShowing:` and `mBouncerVisible=`. When that dump has no keyguard line (the API 35 AVD), `dumpsys window policy`'s `KeyguardServiceDelegate` `showing=` is the fallback |
| `lockout` | lockout fields in the same SystemUI dump; `unknown` when the build exposes none |
| `stay_on` | `settings get global stay_on_while_plugged_in` read back as a bitmask |
| `pin_source` | `env` if `$PHONE_PIN` is set, else `file` if `$PHONE_SECRETS` has a `PHONE_PIN=` line, else `null` |

`unknown` is a real answer: a field the device does not expose prints
`unknown` (and `pin_source` prints `null`), never a guess. The vocabularies are
`screen`: `on`/`off`/`unknown`; `keyguard`: `showing`/`dismissed`/`unknown`;
`bouncer`: `visible`/`hidden`/`unknown`; `lockout`: `none`/`timer`/`unknown`;
`stay_on`: `none`, `ac`, `usb`, `wireless`, combinations such as `ac|usb`, or
`unknown`; `pin_source`: `env`/`file`/`null`. The PIN itself is never read into
the output, never printed, and never passed to `adb` as an argument;
`pin_source` only says where a PIN *could* come from.

### Usage

```bash
phone-state
phone-state --serial 192.168.77.232:5555
phone-state --adb ~/Android/Sdk/platform-tools/adb
phone-state --version
```

## `phone-wake`

`phone-wake` turns the panel on with `KEYCODE_WAKEUP` and nothing else. The
power key is a toggle on this device — a retry with it can switch the panel
back off — so `KEYCODE_POWER` does not appear in the package at all. An
already-on panel is success and sends no key.

When the panel is off, one `adb shell` runs the retry loop **on the phone**:
`KEYCODE_WAKEUP`, then `dumpsys display` and `dumpsys power` must both report
`Display State=ON` and `mWakefulness=Awake`. There is no host-side sleeping
between attempts.

```bash
phone-wake                 # human text
phone-wake --json          # {"serial":...,"screen":"on","action":"woke"}
phone-wake --serial 192.168.77.232:5555
```

| option | meaning |
| --- | --- |
| `--serial SERIAL` | adb serial (default: `$ANDROID_SERIAL`, else the only attached phone) |
| `--adb PATH` | adb executable (default: `adb`) |
| `--json` | one JSON object instead of human text |
| `--verbose` | log the states and decisions on stderr |
| `--version` | print the package version |

Exit `0` means the panel is on (woken now or already on); `1` means it stayed
off; `2` is usage; `3` is no or ambiguous device.

## `phone-unlock`

`phone-unlock` resolves the device and PIN first, then reads the state. An
already-dismissed keyguard is success and the bouncer is never touched: no
`input text` is sent. Otherwise it wakes the panel, raises the PIN bouncer with
`wm dismiss-keyguard`, types the PIN **once**, polls the keyguard on the phone,
and re-reads the full state to verify.

```bash
PHONE_PIN=1234 phone-unlock
phone-unlock --pin-file ~/.phone-secrets --json
phone-unlock --attempts 3 --verbose
```

| option | meaning |
| --- | --- |
| `--serial SERIAL` | adb serial (default: `$ANDROID_SERIAL`, else the only attached phone) |
| `--adb PATH` | adb executable (default: `adb`) |
| `--pin-file PATH` | secrets file with a `PHONE_PIN=` line (default: `$PHONE_SECRETS`, else `/etc/nixos/phone-socks-secrets`) |
| `--attempts N` | PIN entries to allow, default 2, capped at 5 |
| `--json` | one JSON object instead of human text |
| `--verbose` | log the states and decisions on stderr |
| `--version` | print the package version |

There is deliberately **no `--pin`**: the PIN comes from `$PHONE_PIN` or a
secrets file, never from the command line. The value is piped to the remote
shell's `read` on stdin and passed to `input text` there, so it is absent from
every adb argv, from `ps` on the host, from stdout, from stderr and from
`--verbose`. The tool never calls `sudo`; an unreadable secrets file is one
actionable message naming the file and the two ways to provide the PIN.

After a wrong entry the state is read again. If it reports a lockout, the run
stops immediately with exit 4 instead of spending the remaining attempts.
Repeating the command cannot build a wrong-PIN loop, because every run starts
with a fresh lockout read.

| exit | meaning |
| --- | --- |
| `0` | unlocked, or already unlocked |
| `1` | still locked after the allowed attempts |
| `2` | usage error |
| `3` | no or ambiguous device |
| `4` | lockout; the PIN was not typed again |
| `5` | no usable PIN source |

### Field shapes to confirm on the real device

The fake-adb fixtures encode the AOSP shapes the parser targets, but these are
vendor dependent and need one recorded XPLORE 2 run:

- `lockout` — `mLockoutAttemptDeadline` / `mKeyguardLockoutDeadline` (elapsed
  realtime milliseconds, `> 0` means counting down) or a boolean lockout field
  in the SystemUI dump. A build that prints none reports `unknown`.
- `keyguard`/`bouncer` — `mIsKeyguardShowing:` and `mBouncerVisible=` in
  `dumpsys activity service com.android.systemui`. A build that omits the
  keyguard line (the API 35 AVD does) is answered from
  `dumpsys window policy`'s `KeyguardServiceDelegate` block, whose second field
  is `showing=true|false`. A dump missing the bouncer line is read once more,
  then the missing field reports `unknown`; when neither source has a keyguard
  answer it stays `unknown`.
- `screen` — `Display State=ON|OFF` plus `mWakefulness=Awake|Asleep`. `DOZE`
  and the suspend states count as off; anything else is `unknown`.
- `stay_on` — a bitmask (`1` ac, `2` usb, `4` wireless); values outside `0..7`
  report `unknown`. The previous value is read from
  `settings get global stay_on_while_plugged_in`, not parsed from `svc`; the
  prepared run assumes the device writes that setting synchronously and
  accepts `svc power stayon ac|wireless`.
- `boot` — `getprop sys.boot_completed` plus a non-empty `pm path android`.
  A device that reports the old `1` before adbd goes down is a race the first
  poll can see; the fake and the timeout make that visible rather than hiding
  it.

### Tests

`test/fake_adb/adb` is an executable fake driven by the files in
`test/fixtures/`, so the suite needs neither adb nor a phone:

```bash
python3 -m unittest discover -s test -t .
```

The fake records every invocation to `calls.log`; the tests assert the exact
JSON line for each fixture and that a `$PHONE_PIN` never appears in argv,
stdout or stderr. The wake and unlock cases drive the same fake through a
state change (panel off, bouncer raised, wrong PIN, lockout), and count the
recorded `input text` scripts so an extra or missing PIN entry fails. The
suite runs with a `PATH` that contains the fake adb but no real one.


## `phone-prepare`

`phone-prepare` is **the one preflight a device suite calls** before it starts.
It does four things, in this order:

1. select the serial — the same implementation as `phone-state` (`--serial` >
   `$ANDROID_SERIAL` > one device > USB preferred over TCP; anything else is
   exit 3 with the device list);
2. wake the panel with `phone-wake`'s `KEYCODE_WAKEUP` verification;
3. apply `svc power stayon usb` (or `--stay-on ac|wireless|none`);
4. unlock with `phone-unlock`'s bounded, lockout-aware loop.

```bash
PHONE_PIN=1234 phone-prepare --json
phone-prepare --json --stay-on usb
phone-prepare --stay-on none          # leave the setting alone
phone-prepare --restore               # put the recorded value back
```

`--json` prints exactly one line with the subset of `phone-state` fields that
the prepare contract promises (and never the PIN):

```json
{"serial":"R58M12345AB","transport":"usb","screen":"on","keyguard":"dismissed","stay_on":"usb","pin_source":"env"}
```

| option | meaning |
| --- | --- |
| `--serial SERIAL` | adb serial (default: `$ANDROID_SERIAL`, else the only attached phone) |
| `--adb PATH` | adb executable (default: `adb`) |
| `--pin-file PATH` | secrets file with a `PHONE_PIN=` line (default: `$PHONE_SECRETS`, else `/etc/nixos/phone-socks-secrets`) |
| `--attempts N` | PIN entries to allow, default 2, capped at 5 |
| `--stay-on MODE` | `usb` (default), `ac`, `wireless`, or `none`; bare `--stay-on` means `usb` |
| `--restore` | write the stay-on value recorded by the last run back |
| `--json` | one JSON object instead of human text |
| `--verbose` | log the states and decisions on stderr (never the PIN) |
| `--version` | print the package version |

### Stay-on and restore contract

`svc power stayon` overwrites `settings get global stay_on_while_plugged_in`,
so the old value is the useful one. Before changing it, `phone-prepare` reads
the raw value, prints it in human output, and records it in
`$PHONE_TOOLS_STATE` (default `$XDG_STATE_HOME/phone-tools/stay_on.json`, else
`~/.local/state/phone-tools/stay_on.json`):

```
phone-prepare: R58M12345AB usb screen=on keyguard=dismissed stay_on=usb; \
previous stay_on_while_plugged_in=7 (restore with phone-prepare --restore)
```

`phone-prepare --restore` writes that exact value back with `settings put`
(or `settings delete` when the recorded value was `null`) and removes the
record. Restoring with no record is a usage error (exit 2), not a guess; a
record that names another serial is refused the same way.

`--stay-on none` never calls `svc power stayon`. It still records the current
value so a following `--restore` is a successful no-op instead of an error.

Every non-zero exit leaves the setting untouched or restores it:

| exit | meaning |
| --- | --- |
| `0` | prepared: awake, stay-on applied (or left alone), keyguard dismissed |
| `1` | still locked or the panel would not wake |
| `2` | usage error, including `--restore` with no record |
| `3` | no or ambiguous device, or the stay-on setting could not be read |
| `4` | lockout; the PIN was not retried |
| `5` | no usable PIN source |

A suite that gets a non-zero code stops with that code instead of running and
failing three checks later.

## `phone-reboot`

`phone-reboot` sends `adb reboot`, then waits until **both**
`getprop sys.boot_completed` is `1` and `pm path android` answers. A boot flag
with an unresponsive package manager is not ready. `--timeout` defaults to
180 seconds; a timeout exits `1` and reports the last state it saw.

A reboot drops a TCP transport, and adb does not re-establish it by itself, so
the wait runs `adb connect <serial>` whenever the serial stops answering
(`--verbose` logs `reconnected …`). USB serials are left alone: the adb server
re-enumerates them.

```bash
phone-reboot --yes
phone-reboot --yes --unlock --stay-on usb
phone-reboot --yes --timeout 300 --json
```

Without `--yes` and without a TTY, the command exits `2` before it runs any
adb command, so a suite that forgot the flag changes nothing. On a TTY it asks
once instead.

| option | meaning |
| --- | --- |
| `--serial SERIAL` | adb serial (default: `$ANDROID_SERIAL`, else the only attached phone) |
| `--adb PATH` | adb executable (default: `adb`) |
| `--timeout SECONDS` | boot and package-manager wait, default 180 |
| `--yes` | reboot without asking (required when stdin is not a TTY) |
| `--unlock` | run the shared unlock **once** after boot |
| `--pin-file PATH` | secrets file for `--unlock` |
| `--attempts N` | PIN entries for `--unlock`, default 2, capped at 5 |
| `--stay-on MODE` | apply after boot: `usb`, `ac`, `wireless`, or `none` (default `none`); recorded for `phone-prepare --restore` |
| `--json` | print the final state |
| `--verbose` | log the states and decisions on stderr (never the PIN) |
| `--version` | print the package version |

`--json` includes the subset of `phone-state` fields that the reboot contract
promises plus the two wait signals:

```json
{"serial":"R58M12345AB","transport":"usb","boot_completed":true,"pm_ready":true,"screen":"on","keyguard":"dismissed","stay_on":"usb","pin_source":"env"}
```

| exit | meaning |
| --- | --- |
| `0` | booted and ready (and unlocked/stay-on applied if requested) |
| `1` | timed out waiting for boot or the package manager |
| `2` | usage error, or no `--yes` on a non-TTY stdin |
| `3` | no or ambiguous device, or adb failed |
| `4` | lockout during `--unlock` |
| `5` | no usable PIN source for `--unlock`; nothing was rebooted |


## Observed device facts

These are the measurements the implementation is built around, taken on the
reference XPLORE 2. They are not tunables; changing them changes the commands.

- **`POWER` is a toggle.** On an awake phone `KEYCODE_POWER` turns the panel
  **off**, so pressing it again is not an idempotent wake. `KEYCODE_WAKEUP` is
  the repeatable wake: it works from off and is harmless when already on.
  `phone-wake` uses `KEYCODE_WAKEUP` only, and `KEYCODE_POWER` does not appear
  in the package at all.
- **The bouncer is `FLAG_SECURE`.** A screenshot or `screencap` of the PIN
  screen is black, so unlock cannot be verified from pixels. Verification is
  system state: `mIsKeyguardShowing` / `mBouncerVisible` in the SystemUI dump,
  or the `KeyguardServiceDelegate` `showing=` line in the WindowManager policy
  dump on images that omit the SystemUI field, with the display and power
  state. The tool never OCRs and never screenshots.
- **`dumpsys activity` is slower and keyguard-only.** The
  `dumpsys activity service com.android.systemui` dump that carries the
  keyguard and bouncer fields costs noticeably more than `dumpsys display` or
  `dumpsys power`, and it says nothing about whether the panel is on. A state
  snapshot reads it once; the wake retry loop on the phone uses only the cheap
  display and power reads.
- **`svc power stayon` overwrites the setting.** It is not additive, so
  `phone-prepare` records the previous value of
  `stay_on_while_plugged_in` and `--restore` writes it back.
- **Lockout fields vary by build.** `mLockoutAttemptDeadline` (elapsed
  realtime milliseconds, `> 0` means counting down), a boolean lockout field,
  or neither. `unknown` is reported when the build exposes none; it is not
  rounded down to `none`.

## Out of scope

- Finding, pairing or keeping the adb connection. That is `adb-harness`; this
  tool starts from a transport that is already attached and returns exit `3`
  when it cannot pick exactly one.
- `phone-cmd` and the Termux command channel. That is `termux-adb-bridge`; no
  Termux app is required here.
- Generating, storing, rotating or validating secrets. The PIN is read from
  `$PHONE_PIN` or a secrets file and never written anywhere.
- Driving anything past the keyguard. There is no app UI automation here.

## DokeOS autostart

The vendor autostart list is driven by
[`MBanucu/blackview-autostart`](https://github.com/MBanucu/blackview-autostart),
not by this repository:

- the AAR `io.github.mbanucu:blackview-autostart` for an app, with
  `requestToggle` / `MODE_TOGGLE` for the off-and-back-on re-registration a
  reinstall requires;
- `autostart-allow.sh` from its release for the adb path
  (`--on`, `--toggle`, `--off`, `--check`, `--list`; one label per
  invocation). `--toggle` is the off-and-back-on step a reinstall needs.

The DokeOS details live there too: the list activity
(`com.blackview.systemmanager/...AutoStartMainActivity`), how a row is paired
with its switch, and the rule that rows are per package, so reinstalling an app
means toggling its row again.

This repository used to carry a second toggler at `autotoggle/` (package
`org.phonelink.autotoggle`). It has been removed. A phone that still has it
installed should uninstall it; its accessibility grant points at an app that is
no longer built or updated.

## Boot workflow

`phone-reboot` sends the reboot and waits for both `sys.boot_completed=1` and a
responsive package manager, so a caller never races the old adbd or a boot that
is only half up:

```bash
phone-reboot --yes                 # wait up to 180 s
phone-reboot --yes --timeout 120
phone-reboot --yes --unlock        # unlock once it is up
```

Without `--yes` on a non-interactive stdin it refuses and changes nothing. The
wait is bounded: on timeout it exits non-zero and prints the last boot and
package-manager state instead of pretending the phone is ready.

`phone-unlock` is the only unlock: it wakes the panel, raises the PIN bouncer,
types the PIN once and verifies the keyguard from system state. It takes the
PIN from `$PHONE_PIN` or `--pin-file`, never from an argument:

```bash
phone-unlock                        # PIN from $PHONE_PIN or $PHONE_SECRETS
phone-unlock --pin-file ~/.phone-secrets --json
```

A typical pre-unlock check, remembering that the phone is the laptop's only
uplink and has to be unlocked again at the end of it:

```bash
phone-reboot --yes
sleep 30
adb shell dumpsys user | grep -m1 'State:'   # RUNNING_LOCKED
# ... inspect whatever is supposed to run while locked ...
phone-unlock
```

## As an agent skill

The same instructions, written for an agent that has the five commands on
`PATH`, are in `.agents/skills/phone-tools/SKILL.md`: the selection rule, the
PIN sources, the exit-code table, the JSON keys and the traps that cost a run.
Point the agent at the copy in this checkout so edits take effect immediately:

```sh
mkdir -p ~/.agents/skills
ln -sfn ../../projects/phone-tools/.agents/skills/phone-tools ~/.agents/skills/phone-tools
```

Or install it from GitHub:

```sh
npx skills add MBanucu/phone-tools --skill phone-tools --yes
```

The same file ships inside the package, so an agent that only has the wheel
can still read it:

```sh
python -c 'import pathlib, phone_tools; print(pathlib.Path(phone_tools.__file__).parent / "SKILL.md")'
```

## License

phone-tools is licensed under **GPL-3.0-or-later**. See [LICENSE](LICENSE) for
the full text of the GNU General Public License version 3.
