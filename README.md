# BuildBox

BuildBox is a self-contained, local systems-programming learning platform driven by
[OpenCode](https://opencode.ai). Ask for a topic and a language, and it generates a
multi-stage hands-on project with:

- an isolated, git-tracked `workspace/` containing minimal starter code,
- unambiguous stage-by-stage Markdown specifications (no solution code),
- cumulative black-box tests that never import your source files,
- staged git commits and `stage-XX-pass` tags as you progress,
- a strict Socratic mentor available through `/test` and `/hint`.

You write every implementation yourself. BuildBox verifies observable behavior.

## Requirements

- Python 3.9+ (standard library only; `buildbox.py` has zero third-party dependencies)
- `git`
- [OpenCode](https://opencode.ai) for `/new-course`, `/test`, and `/hint`
- The toolchain for whichever course language you generate
  (e.g. `python3`, `cargo`, `go`, `gcc`, `node`)

## Repository layout

```text
.
├── AGENTS.md                    # no-spoiler / mentor rules for OpenCode
├── buildbox.py                  # BuildBox CLI
├── challenges/                  # generated courses live here
│   └── mini-http-python/        # included example course (6 stages)
│       ├── manifest.json
│       ├── starter/             # minimal starter copied into workspace/
│       ├── stages/01.md … 06.md
│       └── verifier/test_01.py … test_06.py
├── workspace/                   # active coding workspace (git repo, gitignored)
└── .opencode/
    └── commands/
        ├── new-course.md        # /new-course
        ├── test.md              # /test
        └── hint.md              # /hint
```

Runtime files created in the project root (also gitignored):

- `.buildbox_state.json` — active course, current stage, completed stages
- `.buildbox_last_run.log` — full build + test output from the last run
- `backups/` — workspace backups created when `init` replaces a dirty workspace

## Quick start

```bash
cd buildbox
opencode
```

Then either generate a new course:

```text
/new-course HTTP/1.1 server from scratch in Rust
/new-course Git internals (init, hash-object, cat-file) in Go
```

or start the included sample course:

```bash
python3 buildbox.py init mini-http-python
```

The loop for every stage:

```bash
# 1. Read the current stage spec printed by init / next:
#    challenges/<slug>/stages/0X.md
# 2. Implement the stage inside workspace/ (and only workspace/).
# 3. Run the cumulative black-box tests:
python3 buildbox.py test
# 4. Once it passes, lock in the stage:
python3 buildbox.py next
#    -> commits workspace changes, tags stage-0X-pass, prints the next spec
```

In OpenCode, `/test` runs the tests and diagnoses failures from the log, stage
spec, and `git diff` without dumping the solution; `/hint` gives a three-tier
progressive nudge.

## CLI reference

```text
python3 buildbox.py init <slug>
python3 buildbox.py status
python3 buildbox.py test [--stage N]
python3 buildbox.py next
python3 buildbox.py list
python3 buildbox.py --help
```

### `init <slug>`

- Validates `challenges/<slug>/manifest.json` (schema, stage numbering, spec/test
  files, `starter/` directory).
- Backs up a dirty `workspace/` to `backups/<slug>-<timestamp>/`, then replaces
  `workspace/` with `challenges/<slug>/starter/`.
- Initializes a fresh git repository in `workspace/` with the initial commit
  `chore: init starter`.
- Writes `.buildbox_state.json`:
  `{"challenge": "<slug>", "current_stage": 1, "completed_stages": []}`.
- Prints `stages/01.md`.

### `status`

Shows the active course, current stage number/title, total stages, completed
stages, and the git status/tags of `workspace/`.

### `test [--stage N]`

- Runs `build_cmd` inside `workspace/` (if non-empty). A build failure is written
  to `.buildbox_last_run.log`, printed, and exits non-zero.
- Runs cumulative tests for stages `1..current_stage` (or `1..N` with `--stage`).
- Each stage test is a standalone `unittest` file executed with
  `python3 verifier/test_XX.py -v`. It spawns the program via `run_cmd` in its
  own isolated temporary working directory with strict timeouts.
- Full stdout/stderr goes to `.buildbox_last_run.log`; the terminal shows a
  clear stage-by-stage `PASS`/`FAIL` summary.
- Rejects test files that do not execute any unittest (`Ran 0 tests` or missing
  unittest summary) so an empty/incorrect verifier cannot silently pass.

### `next`

- Re-runs tests for the current stage and refuses to advance unless they pass.
- Commits workspace changes (if any) and creates/updates the tag
  `stage-XX-pass` (e.g. `stage-01-pass`).
- Records the stage in `completed_stages`, advances `current_stage`, and prints
  the next stage spec. On the final stage, prints a course-complete message.

### `list`

Lists all valid courses in `challenges/`, marking the active one.

## Manifest schema

Every course lives in `challenges/<slug>/` and must provide:

```json
{
  "slug": "mini-http-python",
  "title": "Build Your Own HTTP/1.1 Server",
  "language": "python",
  "build_cmd": "",
  "run_cmd": "python3 main.py",
  "stages": [
    {
      "number": 1,
      "id": "bind-port",
      "title": "Bind to a port and accept a TCP connection",
      "spec_file": "stages/01.md",
      "test_file": "verifier/test_01.py",
      "timeout_sec": 10
    }
  ]
}
```

- `stages` are numbered sequentially from `1`; `id` values are unique.
- `build_cmd` runs inside `workspace/` (use `""` for interpreted languages).
- `run_cmd` must work from any directory after `build_cmd`. BuildBox resolves
  path-like tokens that exist in `workspace/` to absolute paths before exporting
  them to tests, so prefer `python3 main.py`, `./target/release/app`,
  `./buildbox-bin`, or `./app` — avoid `cargo run` / `go run`.
- `timeout_sec` is exported to tests as `BUILDBOX_TIMEOUT`.

## Verifier contract

Generated tests are standalone Python 3 `unittest` scripts (standard library
only) that treat the program as a black box:

- Must be runnable directly: `if __name__ == "__main__": unittest.main(verbosity=2)`.
- Must not import or read the learner's source files; assert only observable
  behavior over TCP/UDP, stdio, exit codes, and filesystem artifacts in temp
  directories.
- BuildBox exports:
  - `BUILDBOX_WORKSPACE` — absolute path to `workspace/`
  - `BUILDBOX_RUN_ARGV` — JSON argv list for the resolved `run_cmd`
  - `BUILDBOX_RUN_CMD` — shell-quoted string of the same command
  - `BUILDBOX_TIMEOUT` — stage timeout in seconds
  - `BUILDBOX_STAGE`, `BUILDBOX_CHALLENGE`, `BUILDBOX_CHALLENGE_DIR`,
    `BUILDBOX_PROJECT_ROOT`
- Spawn the program with `cwd=tempfile.mkdtemp(...)`, use ephemeral ports on
  `127.0.0.1`, and clean up process groups and temp directories in
  `addCleanup`.

New courses must pass **red-phase verification**: after `init`, the untouched
starter must build/run cleanly, tests must execute without harness errors, and
Stage 1 must fail specifically because the feature is unimplemented (for
example, the starter exits with a `TODO` message or the port is not open).

## Included sample course: `mini-http-python`

"Build Your Own HTTP/1.1 Server" in Python (`python3 main.py --port <PORT>`):

| Stage | ID | Feature |
|-------|----|---------|
| 1 | `bind-port` | Bind `127.0.0.1:<port>`, accept TCP connections, survive disconnects |
| 2 | `http-response` | Read a request head to `\r\n\r\n`, send exact framed `200 OK` |
| 3 | `routing` | `GET /`, `GET /echo/<segment>`, `404`, `405` + `Allow`, query stripping |
| 4 | `request-body` | Case-insensitive `Content-Length`, binary bodies, `POST /echo`, `400`/`413` |
| 5 | `keep-alive` | Persistent HTTP/1.1, `Connection: close`, HTTP/1.0 close, pipelining |
| 6 | `concurrency-limits` | Slow-client isolation, malformed request lines `400`, 8192-byte head limit `431` |

The sample course starts in red phase: `python3 buildbox.py test` fails cleanly
with the starter's `TODO: implement stage 01` message.

## OpenCode commands

| Command | Purpose |
|---------|---------|
| `/new-course <topic> in <language>` | Generate `manifest.json`, starter, 6–8 stage specs, black-box verifier tests, run `init`, red-phase verify, and present the roadmap + Stage 1 spec |
| `/test` | Run `python3 buildbox.py test`; diagnose failing stage from `.buildbox_last_run.log`, current spec, and `git diff` in `workspace/` without spoiling the solution |
| `/hint` | Provide a 3-tier progressive nudge (concept/protocol check → structural hint → small pseudocode/API pointer) |

`AGENTS.md` enforces the anti-spoiler boundary: while you are solving, OpenCode
must not read or modify `challenges/*/verifier/` (unless you invoke
`/new-course` or explicitly ask to fix a broken harness), must keep all of your
implementation code inside `workspace/`, and must verify progress with
`python3 buildbox.py test` rather than guessing.
