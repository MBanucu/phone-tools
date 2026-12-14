---
name: Change
about: One change, the problem it fixes, and how a run proves it is done
title: "type(scope): "
labels: ""
assignees: ""
---

<!-- The title is a Conventional Commit subject: feat, fix, docs, test, ci,
     build, chore, refactor or perf, plus the command or module it touches
     (`fix(state): ...`). The PR that closes this issue reuses it. -->

## Problem

<!-- What is wrong today and for whom -- a person, a suite, an agent. Name the
     observed behaviour and the exit code or JSON field that shows it, not the
     fix. -->

## Proposed change

<!-- One change. If this needs two, it needs two issues: AGENTS.md keeps one
     issue per PR. -->

## Device impact

<!-- The commands a run executes on the phone and what they change: the
     keyguard, stay-on, the record under ~/.local/state/phone-tools/. Write
     "read-only" when nothing is written. Never paste the PIN, a token or an
     unredacted adb serial. -->

## Acceptance

<!-- How a reviewer sees it is done: the command and its exit code, the JSON
     field, the test name. `unknown` is not success, and neither is prose. -->

## Out of scope

<!-- The adjacent thing this deliberately leaves alone, so it can be its own
     issue instead of a bigger PR. -->
