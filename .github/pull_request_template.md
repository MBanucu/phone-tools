<!-- The title is a Conventional Commit subject (`fix(state): ...`), reused by
     the squash commit on main. -->

## What

<!-- The change in a sentence or two, and the exit code, JSON field or test
     that shows it works. -->

## Why

Closes #

<!-- Required. AGENTS.md keeps one issue per PR, and a PR with no issue behind
     it is not merged. Use `Closes #N`, one issue only: a second concern gets
     its own issue and its own PR. -->

## Device impact

<!-- read-only, or the commands a run executes on the phone and what they
     change: the keyguard, stay-on, the record under
     ~/.local/state/phone-tools/. Never paste the PIN, a token or an
     unredacted adb serial. -->

## Checks

- [ ] `python -m unittest discover -s test -t . -v` passes
- [ ] The diff carries no secret: no PIN, token, key or unredacted adb serial
- [ ] `phone_tools/VERSION` is bumped only when this change needs a new tag
