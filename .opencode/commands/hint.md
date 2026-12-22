---
description: Give a 3-tier progressive hint for the current BuildBox stage
---

Give the learner a progressive nudge for the current BuildBox stage without
spoiling the solution.

## Steps

1. Run `python3 buildbox.py status` to identify the active course and current
   stage.
2. Read the active course's `manifest.json` and the current stage spec
   `challenges/<slug>/stages/0X.md`.
3. Inspect the learner's current progress in `workspace/` — `git diff`,
   `git status`, and the relevant source files. Also optionally check the most
   recent `.buildbox_last_run.log` if present.
4. Do NOT read `challenges/*/verifier/` (tests), do NOT modify any files, and do
   NOT run `python3 buildbox.py next`. This command is read-only mentoring.
5. If the current stage is already marked completed for all stages, say the
   course is complete and suggest `/new-course` or `python3 buildbox.py list`.

## Output format — 3-tier progressive hint

Tailor every tier to the learner's actual code and the current stage spec. Keep
each tier short and end with one concrete next step. Never include full
solution code.

**Tier 1 — Concept / Protocol check**
Restate the single most important requirement from the stage spec that their
current code likely violates or has not addressed. Ask one Socratic question
that makes them verify it themselves (e.g. "What exact bytes must terminate the
response headers, and does your writer emit them?"). Point to the relevant
section of the spec.

**Tier 2 — Structural hint**
Describe where in their `workspace/` code the gap lives (file/function/branch or
missing component) and what structure is missing — e.g. "your `handle_client`
writes the body but never parses `Content-Length` before reading the next
request"; "the accept loop is single-threaded so the slow-client test blocks".
Do not give the algorithm line by line; guide the decomposition.

**Tier 3 — Small isolated pseudocode / API pointer**
Give at most a few lines of language-level pseudocode or the names/signatures
of the relevant standard-library APIs (e.g. `socket.settimeout`, `recv_until`,
`threading.Thread`, `os.read`/`select.select`, `struct.pack`) and the invariant
they must preserve. Keep it an isolated pointer the learner must integrate, not
a drop-in implementation of the stage. Never reveal hidden test fixtures.

Close with: "Try adjusting that in `workspace/`, then run `/test`."
