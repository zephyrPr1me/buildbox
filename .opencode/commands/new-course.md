---
description: Generate a complete BuildBox course from "<topic> in <language>"
---

Generate a complete, hands-on BuildBox course from the user's request:

**$ARGUMENTS**

Follow every rule below exactly.

## 0. Scope and toolchain check

- Parse the request as `<topic> in <language>` (also accept forms like
  `"<topic> (<language>)"`). If the language is genuinely ambiguous, ask one
  short clarifying question before generating anything.
- Derive a lowercase kebab-case `<slug>`, e.g. `mini-http-rust`,
  `git-internals-go`, `redis-clone-rust`.
- Check that the requested toolchain is actually available on this machine
  (`command -v cargo rustc go python3 node gcc g++ make ...`). Also check for an
  existing `.opencode/` rule about package preference. If the toolchain is
  missing, tell the learner clearly and ask whether to switch language or use a
  Docker-based build; do NOT generate a broken course and do NOT install tools
  without permission.
- You are now allowed (because `/new-course` was invoked) to create files under
  `challenges/<slug>/`, including `verifier/` and `starter/`.
- Do NOT write a solution under any directory. The starter must be
  minimal/skeleton only. The learner implements everything.

## 1. Design 6 to 8 stages

Design a logical progression of **6 to 8 stages** for a realistic systems
project in the requested topic/language:

1. Stage 1: smallest observable skeleton (parse CLI flags / bind a port / read
   stdin / create a file) that fails cleanly in the untouched starter.
2. Core happy-path protocol/system behavior.
3. Parsing, encoding, state or data-model features.
4. Edge cases, errors, exit codes, framing/byte-level correctness.
5. Persistence, filesystem artifacts, or deeper protocol features.
6. Concurrency / multiplexing / robustness / limits / cleanup.
7. (If 7–8 stages) Advanced protocol behavior, crash-safety, or performance
   constraints.

Each stage must be independently testable as a black box and must build on
earlier stages (BuildBox runs tests cumulatively from Stage 1).

## 2. Create `challenges/<slug>/`

```text
challenges/<slug>/
├── manifest.json
├── starter/
│   ├── <minimal compiling/runnable project with clear TODO markers>
│   └── (optional Dockerfile only if special system dependencies are needed)
├── stages/
│   ├── 01.md
│   ├── ...
│   └── 0N.md
└── verifier/
    ├── test_01.py
    ├── ...
    └── test_0N.py
```

### 2a. `manifest.json`

Must match this schema exactly (2-digit stage files):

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

Rules for the manifest:

- `slug` matches the directory name; `stages[].number` is `1..N` in order; ids
  are unique kebab-case; every `spec_file` and `test_file` exists.
- `build_cmd` compiles the project inside `workspace/` (leave `""` for pure
  interpreted projects). Examples: `"cargo build --release"`, `"go build -o buildbox-bin ."`,
  `"make"`, `"gcc -O2 -Wall -o app main.c"`.
- `run_cmd` must be executable from **any working directory** once `build_cmd`
  has run. BuildBox resolves path-like tokens that exist inside `workspace/` to
  absolute paths before exporting them to tests, so use e.g. `"python3 main.py"`,
  `"./target/release/mini-http"`, `"./buildbox-bin"`, `"./app"`. Never use
  `cargo run`, `go run`, or other commands that need the workspace as cwd.
- `timeout_sec` is the per-stage budget in seconds (tests also read it as
  `BUILDBOX_TIMEOUT`).

### 2b. `starter/`

- A minimal, compiling/runnable starter project with clear `TODO` markers:
  `pyproject.toml`/`main.py`, `Cargo.toml` + `src/main.rs`, `go.mod` + `main.go`,
  `Makefile` + `main.c`, `package.json` + `index.js`, etc.
- It **must build cleanly** with `build_cmd` and **must not crash the test
  harness**. For example it may parse CLI args, print
  `TODO: implement stage 1` to stderr, and exit non-zero — or return an empty
  placeholder response. It must not implement any stage's behavior or contain
  solution code.
- For servers, accept `--port <PORT>` (or equivalent documented argument) so
  tests can bind an ephemeral port on `127.0.0.1`.
- Include a `.gitignore` if build artifacts will be created (e.g. `target/`,
  `buildbox-bin`, `__pycache__/`, `app`).

### 2c. `stages/01.md` ... `0N.md`

Crisp, unambiguous engineering specs written to the learner. Each spec must
contain:

- Goal and what the previous stage already provides.
- Exact interface: CLI flags/env vars, exit codes, protocol format, header
  names/casing requirements, byte sequences (use explicit `\r\n` notation),
  file formats, stdout/stderr expectations, concurrency/ordering rules.
- At least one concrete input/output example (wire bytes or shell transcript).
- Explicit edge cases and error behavior (status codes, error text, exit codes).
- A short "Done when" checklist.
- **Never include solution code, full implementations, or algorithm
  walkthroughs.** Pseudocode or a one-line hint is acceptable only if it does not
  give away the implementation. Do not mention internal verifier test names or
  hidden fixtures.

### 2d. `verifier/test_01.py` ... `test_0N.py`

Standalone Python 3 black-box tests:

- Use `unittest` and end with `if __name__ == "__main__": unittest.main(verbosity=2)`.
  They are executed directly as `python3 verifier/test_XX.py -v` with no project
  dependencies (standard library only).
- **Never import or read the learner's source files.** Test only observable
  behavior: TCP/UDP traffic, stdio, exit codes, filesystem artifacts produced in
  temp directories.
- Do not hardcode repository paths. BuildBox exports:
  - `BUILDBOX_WORKSPACE` — absolute path to `workspace/`
  - `BUILDBOX_RUN_ARGV` — JSON list, the resolved run command (e.g.
    `["python3", "/abs/workspace/main.py"]`)
  - `BUILDBOX_RUN_CMD` — shell-quoted string of the same command
  - `BUILDBOX_TIMEOUT` — per-stage timeout in seconds
  - `BUILDBOX_CHALLENGE_DIR`, `BUILDBOX_PROJECT_ROOT`, `BUILDBOX_STAGE`
- Spawn the program as an external process, appended with scenario args, from a
  fresh `tempfile.mkdtemp()` working directory so relative file artifacts do not
  pollute the project. Example skeleton:

```python
import json, os, shutil, signal, socket, subprocess, tempfile, time, unittest

RUN_ARGV = json.loads(os.environ["BUILDBOX_RUN_ARGV"])
TIMEOUT = float(os.environ.get("BUILDBOX_TIMEOUT", "10"))

class Program:
    def __init__(self, extra_args=None, cwd=None, env=None):
        self.cwd = cwd or tempfile.mkdtemp(prefix="buildbox-case-")
        e = os.environ.copy()
        if env:
            e.update(env)
        self.proc = subprocess.Popen(
            [*RUN_ARGV, *(extra_args or [])],
            cwd=self.cwd, env=e,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )
    def stop(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        try:
            out, err = self.proc.communicate(timeout=1)
        except Exception:
            out, err = b"", b""
        return out, err
```

- Always register cleanup (`self.addCleanup(...)`; remove temp dirs with
  `shutil.rmtree(..., ignore_errors=True)`; kill process groups so servers and
  their children never leak between tests).
- Use ephemeral ports: bind `("127.0.0.1", 0)` to get a free port, close it, then
  pass that port to the program. Retry connecting until ready or until
  `TIMEOUT` expires.
- Every socket/process wait and `communicate()` must have a timeout derived
  from `TIMEOUT`/`timeout_sec` so a hung program fails fast instead of hanging
  the harness.
- When the program exits early, produce a clear assertion message that includes
  the exit code and stderr (so a red-phase failure is informative, not a
  traceback from the test harness).
- Tests for stage N must still pass against a fully compliant server after
  later stages change defaults (e.g. send explicit `Connection: close` if an
  earlier stage relied on close, or parse responses by `Content-Length` rather
  than reading until EOF). Run tests against your reasoning about the final
  behavior, and when practical validate by temporarily implementing a reference
  solution OUTSIDE the project tree (e.g. under `/tmp`), running every test
  file against it, then deleting it. Never leave a solution in the project.
- Each stage file should have several focused tests covering the happy path and
  the edge cases named in that stage's spec.

## 3. Initialize and red-phase verify (mandatory)

From the project root:

1. `chmod +x buildbox.py` if needed (already executable).
2. Run `python3 buildbox.py init <slug>`. This wipes `workspace/` (backing up
   dirty work automatically) and copies `starter/` in.
3. Run `python3 buildbox.py test`. Against the untouched starter:
   - The build step must succeed (no syntax/compile errors, no missing file).
   - The tests must actually run (each file prints `Ran N tests`), with no
     harness crash, import error, or timeout caused by the test code itself.
   - Stage 1 must **FAIL specifically because the feature is unimplemented**
     (e.g. process exits with the TODO message / connection refused / empty
     response), and the failure output must be clean and accurate.
4. If the failure is a verifier bug, manifest error, or starter build error,
   fix it and re-run `python3 buildbox.py init <slug>` followed by
   `python3 buildbox.py test` until red-phase is clean. Do not proceed while
   Stage 1 passes or the harness errors.
5. Verify manifest/file consistency and that no solution code exists in
   `starter/` or `stages/`. Leave `workspace/` containing the untouched
   starter at Stage 1 (state `current_stage: 1`, `completed_stages: []`).

## 4. Present the result

Reply with:

- Course title, slug, language, and selected run/build commands.
- A roadmap table/list of all stages (number, title, 1-line goal).
- The full Stage 1 specification content (or a concise but complete summary
  with the exact Stage 1 contract).
- Red-phase result: what passed/failed and why the Stage 1 failure is the
  expected unimplemented-feature failure.
- The exact commands for the learner to start:
  `python3 buildbox.py status`, `python3 buildbox.py test`,
  `python3 buildbox.py next`.
- Do NOT implement any stage yourself. Do not ask the learner to paste the
  solution to you; they implement in `workspace/` and you mentor via `/hint`
  and `/test`.
