# Working in this repository

The device-work contract the phone projects share, in one place. Whoever —
person or agent — is about to touch the phone reads this first.

## Before any device work

```bash
phone-prepare --json --stay-on
```

Stop on a non-zero exit code and report it; do not hand-drive the keyguard.
`phone-prepare` wakes the panel, sets stay-on, unlocks, and prints one JSON
object with the serial it chose. The exit codes are `0` prepared, `1` still
locked, `2` usage, `3` no/ambiguous device, `4` lockout, `5` no usable PIN.

- **Two adb transports to the same phone are normal** (USB and Wi-Fi). Never
  rely on the default serial; `phone-state` prints the one it chose and prefers
  USB over TCP for the same phone. Pass `--serial` when the choice matters.
- **`POWER` toggles the panel**; `KEYCODE_WAKEUP` is the only repeatable wake.
  `phone-wake` is idempotent and verifies both `Display State=ON` and
  `mWakefulness=Awake`.
- **A suite the length of a full e2e run needs `stay-on usb`**, and restores the
  previous value afterwards. `phone-prepare` records the previous
  `stay_on_while_plugged_in`; `phone-prepare --restore` writes it back.
- **`unknown` is not success.** A field the device does not expose is reported
  as `unknown`, and a script branches on the exit code rather than on prose.
- **The phone is somebody's daily uplink.** Prefer a read-only path; put back
  every setting a run changed; leave `org.phonelink.proxy` running.

## The PIN

`$PHONE_PIN`, else `--pin-file PATH`, else `$PHONE_SECRETS`, else
`/etc/nixos/phone-socks-secrets`. A readable copy is linked at
`~/.config/phone-tools/phone-socks-secrets`, so device work does not need
`sudo` just to read it.

There is no `--pin` option, on purpose: the PIN is read from a file or stdin and
never appears in a process list, a log, an issue or a chat message. If no
source is readable, the tool exits `5` with one actionable sentence; it never
guesses.

## Releases are an agent decision

When a change needs a tag before a consumer can use it, do the whole release in
the same piece of work: bump `phone_tools/VERSION`, make sure CI is green, tag
`vX.Y.Z`, let `release.yml` publish and open the GitHub release from the tag,
verify the published coordinate resolves, and record the result. Do not stop to ask. Green CI, one issue per PR,
Conventional Commits and no secret in the artifact are the gates that remain.

## Commits

Conventional Commits, one change per commit. Author and committer
`MBanucu <michael.banucu@googlemail.com>`.
