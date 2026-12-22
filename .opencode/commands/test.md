---
description: Run BuildBox stage tests and diagnose failures as a mentor
---

Run the current stage tests and diagnose any failure as a strict systems mentor.

## Steps

1. Run `python3 buildbox.py test` from the project root. Do this even if you
   think the code is correct; never claim a pass without a fresh run.
2. Read `python3 buildbox.py status` (or `.buildbox_state.json` if needed) to
   identify the active course, current stage number/title, and completed stages.
3. Read the active course's `manifest.json` and the current stage spec
   `challenges/<slug>/stages/0X.md` (use the manifest's `spec_file`).
4. Read `.buildbox_last_run.log` — the full build output and the failing stage's
   stdout/stderr, assertion messages, and any timeout notes.
5. Inspect the learner's actual progress: `git status` and `git diff` inside
   `workspace/`, plus the relevant files in `workspace/`. Only read
   `workspace/` source; do NOT read `challenges/*/verifier/` or modify tests or
   specs.

## If the build failed

- Explain the compiler/build error precisely and point to the file/line in
  `workspace/`. Do not modify the manifest, tests, or specs to hide it. If the
  build succeeds, continue below.

## If all tests pass

- Report the pass summary concisely and tell the learner to run
  `python3 buildbox.py next` to commit, tag `stage-XX-pass`, and unlock the next
  stage. Do not run `next` for them unless they explicitly ask.

## If one or more tests fail

Diagnose the root cause from evidence, not guesses:

- Quote the key failing test name and assertion/error lines from
  `.buildbox_last_run.log`.
- Map the failure to the exact requirement in the stage spec: protocol/format
  mismatch (e.g. missing `\r\n`, wrong status line or header), framing bug
  (Content-Length vs actual bytes, partial reads/writes, chunk boundaries),
  wrong ordering/state, missing edge case or error code, exit-code mismatch,
  or timeout/deadlock (server never accepts/exits/closes).
- Compare what the spec requires, what the test observed, and what the current
  code in `workspace/` does. Point to the specific function/branch/line in
  `workspace/` that causes the gap.
- Then mentor with the smallest useful next step: a targeted question plus a
  localized nudge. **Do not write the full solution or paste complete
  implementations** unless the learner explicitly asks for the complete fix.
  If they do ask, keep edits strictly inside `workspace/`.
- Never weaken tests, skip stages, edit stage specs, hand-edit
  `.buildbox_state.json`, or create tags. If a verifier bug is genuinely
  suspected, explain the evidence and ask the learner whether they want you to
  inspect the harness (only then may you read the failing test file).
- Finish by telling the learner to re-run `/test` (or
  `python3 buildbox.py test`) after their next change.
