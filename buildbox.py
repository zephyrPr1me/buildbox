#!/usr/bin/env python3
"""BuildBox - a zero-dependency local harness for hands-on systems courses.

Manages courses stored in challenges/<slug>/ with an isolated git-tracked
workspace in workspace/. State lives in .buildbox_state.json and the last
test run is written to .buildbox_last_run.log.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHALLENGES_DIR = ROOT / "challenges"
WORKSPACE_DIR = ROOT / "workspace"
STATE_FILE = ROOT / ".buildbox_state.json"
LOG_FILE = ROOT / ".buildbox_last_run.log"
BACKUPS_DIR = ROOT / "backups"

BUILD_TIMEOUT_SEC = 600
GIT_NAME = "BuildBox Learner"
GIT_EMAIL = "learner@buildbox.local"

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


class BuildBoxError(Exception):
    """User-facing BuildBox error."""


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _color_enabled() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def paint(text: str, color: str) -> str:
    if not _color_enabled():
        return text
    return f"{color}{text}{RESET}"


def info(msg: str) -> None:
    print(msg)


def ok(msg: str) -> None:
    print(paint(msg, GREEN))


def warn(msg: str) -> None:
    print(paint(msg, YELLOW))


def fail(msg: str) -> None:
    print(paint(msg, RED), file=sys.stderr)


def rule(char: str = "=", width: int = 72) -> str:
    return char * width


# ---------------------------------------------------------------------------
# State and manifest helpers
# ---------------------------------------------------------------------------

def load_state() -> dict | None:
    if not STATE_FILE.exists():
        return None
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildBoxError(f"Cannot read state file {STATE_FILE.name}: {exc}") from exc
    if not isinstance(data, dict) or "challenge" not in data:
        raise BuildBoxError(f"State file {STATE_FILE.name} is malformed; run init again.")
    data.setdefault("current_stage", 1)
    data.setdefault("completed_stages", [])
    return data


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _require_str(obj: dict, key: str, where: str, allow_empty: bool = False) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise BuildBoxError(f"{where}: '{key}' must be a non-empty string")
    return value


def challenge_dir(slug: str) -> Path:
    return CHALLENGES_DIR / slug


def load_manifest(slug: str, *, validate_files: bool = True) -> dict:
    cdir = challenge_dir(slug)
    manifest_path = cdir / "manifest.json"
    if not manifest_path.is_file():
        raise BuildBoxError(
            f"No manifest.json found for course '{slug}' in challenges/{slug}/"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildBoxError(f"Invalid JSON in {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise BuildBoxError(f"{manifest_path}: top-level value must be an object")
    return validate_manifest(manifest, slug, cdir, validate_files=validate_files)


def validate_manifest(
    manifest: dict, slug: str, cdir: Path, *, validate_files: bool = True
) -> dict:
    where = f"challenges/{slug}/manifest.json"
    for key in ("slug", "title", "language", "run_cmd"):
        _require_str(manifest, key, where)
    if "build_cmd" not in manifest:
        raise BuildBoxError(f"{where}: 'build_cmd' is required (use \"\" for none)")
    if not isinstance(manifest["build_cmd"], str):
        raise BuildBoxError(f"{where}: 'build_cmd' must be a string")
    if manifest["slug"] != slug:
        raise BuildBoxError(
            f"{where}: slug '{manifest['slug']}' does not match directory '{slug}'"
        )

    stages = manifest.get("stages")
    if not isinstance(stages, list) or not stages:
        raise BuildBoxError(f"{where}: 'stages' must be a non-empty list")

    seen_ids: set[str] = set()
    for index, stage in enumerate(stages, start=1):
        label = f"{where}: stages[{index - 1}]"
        if not isinstance(stage, dict):
            raise BuildBoxError(f"{label} must be an object")
        if stage.get("number") != index:
            raise BuildBoxError(
                f"{label}: 'number' must be {index} (stages must be numbered 1..N in order)"
            )
        for key in ("id", "title", "spec_file", "test_file"):
            _require_str(stage, key, label)
        if stage["id"] in seen_ids:
            raise BuildBoxError(f"{label}: duplicate stage id '{stage['id']}'")
        seen_ids.add(stage["id"])
        timeout = stage.get("timeout_sec", 10)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise BuildBoxError(f"{label}: 'timeout_sec' must be a positive number")
        stage["timeout_sec"] = timeout

        if validate_files:
            for key in ("spec_file", "test_file"):
                rel = stage[key]
                target = (cdir / rel).resolve()
                try:
                    target.relative_to(cdir.resolve())
                except ValueError:
                    raise BuildBoxError(f"{label}: '{key}' escapes the course directory")
                if not target.is_file():
                    raise BuildBoxError(f"{label}: missing {key} '{rel}'")

    if validate_files and not (cdir / "starter").is_dir():
        raise BuildBoxError(f"{where}: missing 'starter/' directory")
    return manifest


def require_active() -> tuple[dict, dict, str]:
    state = load_state()
    if not state:
        raise BuildBoxError(
            "No active course. Run 'python3 buildbox.py init <slug>' "
            "or 'python3 buildbox.py list' first."
        )
    slug = state["challenge"]
    manifest = load_manifest(slug)
    return state, manifest, slug


def stage_by_number(manifest: dict, number: int) -> dict:
    for stage in manifest["stages"]:
        if stage["number"] == number:
            return stage
    raise BuildBoxError(
        f"Stage {number} does not exist (course has {len(manifest['stages'])} stages)"
    )


def print_spec(slug: str, stage: dict) -> None:
    cdir = challenge_dir(slug)
    spec_path = cdir / stage["spec_file"]
    if not spec_path.is_file():
        raise BuildBoxError(f"Missing stage spec: {spec_path}")
    print()
    print(paint(rule("="), CYAN))
    print(paint(f"  STAGE {stage['number']} — {stage['title']}", BOLD + CYAN if _color_enabled() else BOLD))
    print(paint(rule("="), CYAN))
    print(spec_path.read_text(encoding="utf-8").rstrip())
    print(paint(rule("="), CYAN))
    print()


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def git(args: list[str], cwd: Path, *, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise BuildBoxError("git is not installed or not on PATH") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise BuildBoxError(f"git {' '.join(args)} failed: {detail}")
    return proc


def workspace_is_dirty() -> bool:
    if not WORKSPACE_DIR.exists():
        return False
    if not (WORKSPACE_DIR / ".git").exists():
        return any(WORKSPACE_DIR.iterdir())
    result = git(["status", "--porcelain"], WORKSPACE_DIR, check=False)
    return bool(result.stdout.strip())


def init_workspace_git() -> None:
    git(["init", "-q"], WORKSPACE_DIR)
    # Make sure commits work even without a global git identity.
    if not git(["config", "user.name"], WORKSPACE_DIR, check=False).stdout.strip():
        git(["config", "user.name", GIT_NAME], WORKSPACE_DIR)
    if not git(["config", "user.email"], WORKSPACE_DIR, check=False).stdout.strip():
        git(["config", "user.email", GIT_EMAIL], WORKSPACE_DIR)
    git(["add", "-A"], WORKSPACE_DIR)
    git(["commit", "-q", "--allow-empty", "-m", "chore: init starter"], WORKSPACE_DIR)


# ---------------------------------------------------------------------------
# Test execution
# ---------------------------------------------------------------------------

def resolve_run_argv(run_cmd: str, workspace: Path) -> list[str]:
    """Turn manifest run_cmd into an argv list with workspace-relative paths resolved.

    Relative file tokens that exist inside workspace/ (e.g. main.py or
    ./target/release/app) become absolute paths, so a test can launch the
    program from an isolated temporary working directory.
    """
    tokens = shlex.split(run_cmd)
    if not tokens:
        raise BuildBoxError("manifest run_cmd is empty")
    resolved: list[str] = []
    for index, token in enumerate(tokens):
        if "{workspace}" in token:
            resolved.append(token.replace("{workspace}", str(workspace)))
            continue
        candidate = workspace / token
        looks_like_path = index == 0 or "/" in token or "." in token
        if looks_like_path and not token.startswith("-") and candidate.exists():
            resolved.append(str(candidate.resolve()))
        else:
            resolved.append(token)
    return resolved


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def execute_tests(manifest: dict, target_stage: int, *, reason: str = "") -> tuple[bool, list[str]]:
    """Build and run cumulative stage tests 1..target_stage.

    Writes the full log to .buildbox_last_run.log and returns (passed, summary_lines).
    """
    slug = manifest["slug"]
    cdir = challenge_dir(slug)
    workspace = WORKSPACE_DIR
    if not workspace.is_dir():
        raise BuildBoxError(
            "workspace/ does not exist. Run 'python3 buildbox.py init "
            f"{slug}' first."
        )

    started = time.time()
    log: list[str] = []
    summary: list[str] = []

    def log_section(title: str) -> None:
        log.append("")
        log.append(rule("="))
        log.append(title)
        log.append(rule("="))

    log.append("BuildBox run log")
    log.append(f"course: {slug} — {manifest['title']}")
    log.append(f"target stage: {target_stage}/{len(manifest['stages'])}" + (f" ({reason})" if reason else ""))
    log.append(f"started: {datetime.now().isoformat(timespec='seconds')}")

    # ---- Build step -------------------------------------------------------
    build_cmd = manifest["build_cmd"].strip()
    log_section("BUILD")
    build_output = ""
    if build_cmd:
        log.append(f"$ {build_cmd}")
        print(f"{paint('Build', BOLD)}: running `{build_cmd}` ...")
        try:
            proc = subprocess.run(
                build_cmd,
                shell=True,
                cwd=str(workspace),
                capture_output=True,
                timeout=BUILD_TIMEOUT_SEC,
            )
            build_output = _decode(proc.stdout) + _decode(proc.stderr)
            build_rc = proc.returncode
        except subprocess.TimeoutExpired as exc:
            build_output = _decode(exc.stdout) + _decode(exc.stderr)
            build_rc = -1
            build_output += f"\nBuild timed out after {BUILD_TIMEOUT_SEC}s\n"
        log.append(build_output.rstrip())
        log.append(f"[build exit code: {build_rc}]")
        if build_rc != 0:
            LOG_FILE.write_text("\n".join(log) + "\n", encoding="utf-8")
            fail("Build FAILED. Compiler/build output:")
            print(build_output.rstrip())
            fail(f"\nFull log written to {LOG_FILE.name}")
            return False, [f"BUILD FAILED (exit {build_rc}) — see {LOG_FILE.name}"]
        print(f"{paint('Build', BOLD)}: ok")
    else:
        log.append("(no build step)")

    # ---- Resolve run command & environment --------------------------------
    run_argv = resolve_run_argv(manifest["run_cmd"], workspace)
    log_section("RUN COMMAND")
    log.append(f"run_cmd: {manifest['run_cmd']}")
    log.append(f"resolved argv: {json.dumps(run_argv)}")

    base_env = os.environ.copy()
    base_env.update(
        {
            "BUILDBOX_WORKSPACE": str(workspace.resolve()),
            "BUILDBOX_RUN_CMD": shlex.join(run_argv),
            "BUILDBOX_RUN_ARGV": json.dumps(run_argv),
            "BUILDBOX_PROJECT_ROOT": str(ROOT),
            "BUILDBOX_CHALLENGE_DIR": str(cdir.resolve()),
            "BUILDBOX_CHALLENGE": slug,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    # ---- Run cumulative tests --------------------------------------------
    all_passed = True
    for stage in manifest["stages"]:
        number = stage["number"]
        if number > target_stage:
            break
        timeout_sec = float(stage["timeout_sec"])
        test_path = (cdir / stage["test_file"]).resolve()
        outer_timeout = max(timeout_sec * 3.0 + 5.0, 20.0)
        env = base_env.copy()
        env["BUILDBOX_TIMEOUT"] = str(timeout_sec)
        env["BUILDBOX_STAGE"] = str(number)

        log_section(f"STAGE {number}: {stage['title']}")
        log.append(f"test_file: {stage['test_file']}")
        log.append(f"timeout_sec: {timeout_sec:g} (outer limit {outer_timeout:g}s)")
        log.append(f"command: {sys.executable} {test_path} -v")

        stage_start = time.time()
        timed_out = False
        with tempfile.TemporaryDirectory(prefix=f"buildbox-stage{number:02d}-") as tdir:
            try:
                proc = subprocess.run(
                    [sys.executable, str(test_path), "-v"],
                    cwd=tdir,
                    env=env,
                    capture_output=True,
                    timeout=outer_timeout,
                )
                output = _decode(proc.stdout) + _decode(proc.stderr)
                returncode = proc.returncode
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                output = _decode(exc.stdout) + _decode(exc.stderr)
                output += f"\n[BuildBox] Test process exceeded outer timeout of {outer_timeout:g}s and was killed.\n"
                returncode = -1
        elapsed = time.time() - stage_start

        harness_error = None
        if not timed_out and returncode == 0 and re.search(r"Ran 0 tests", output):
            harness_error = "test file ran 0 tests (missing unittest.main()?)"
        if not timed_out and returncode == 0 and not re.search(r"Ran \d+ tests?", output):
            # A standalone unittest file always prints a "Ran N test(s)" summary.
            # Scripts using pytest/plain asserts must be converted to unittest
            # so BuildBox can trust a zero exit code.
            harness_error = (
                "test file produced no unittest summary; tests must be runnable "
                "directly with python3 <test_file> and end with unittest.main()"
            )

        log.append(output.rstrip())
        log.append(f"[exit code: {returncode}; elapsed: {elapsed:.2f}s]")

        if harness_error:
            all_passed = False
            log.append(f"[HARNESS ERROR] {harness_error}")
            summary.append(f"  {paint('ERROR', RED)} Stage {number:<2} {stage['title']}  [{harness_error}]")
            log.append("")
            log.append(f"[RESULT] STAGE {number} HARNESS ERROR: {harness_error}")
            continue

        passed = returncode == 0
        if not passed:
            all_passed = False
        status = paint("PASS", GREEN) if passed else paint("FAIL", RED)
        log.append("")
        log.append(f"[RESULT] STAGE {number} {'PASS' if passed else 'FAIL'}")
        summary.append(f"  {status}  Stage {number:<2} {stage['title']}  ({elapsed:.1f}s)")
        if not passed:
            # Surface the most useful failure line in the summary.
            # Prefer an actual error/assertion line over unittest's trailing
            # "FAILED (failures=N)" roll-up.
            lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
            candidates = [
                ln
                for ln in lines
                if ln.startswith(("AssertionError", "FAIL:", "ERROR:"))
                or "Error:" in ln
                or ln.startswith("HARNESS ERROR")
            ]
            detail = candidates[-1] if candidates else (lines[-1] if lines else "")
            if detail:
                summary.append(f"          {paint('↳ ' + detail, DIM)}")

    log.append("")
    log.append(rule("="))
    log.append(f"OVERALL: {'PASS' if all_passed else 'FAIL'} (target stage {target_stage}, {time.time() - started:.2f}s)")
    LOG_FILE.write_text("\n".join(log) + "\n", encoding="utf-8")

    return all_passed, summary


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    slug = args.slug
    manifest = load_manifest(slug)
    cdir = challenge_dir(slug)
    starter = cdir / "starter"

    # Preserve any uncommitted/untracked work before wiping workspace/.
    if WORKSPACE_DIR.exists() and workspace_is_dirty():
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUPS_DIR / f"{slug}-{stamp}"
        suffix = 1
        while backup.exists():
            backup = BACKUPS_DIR / f"{slug}-{stamp}-{suffix}"
            suffix += 1
        shutil.copytree(WORKSPACE_DIR, backup, symlinks=True)
        warn(f"Existing workspace had uncommitted changes; backed up to {backup.relative_to(ROOT)}/")

    if WORKSPACE_DIR.exists():
        shutil.rmtree(WORKSPACE_DIR)
    shutil.copytree(starter, WORKSPACE_DIR, symlinks=True)
    init_workspace_git()

    state = {"challenge": slug, "current_stage": 1, "completed_stages": []}
    save_state(state)

    total = len(manifest["stages"])
    ok(f"Initialized BuildBox course: {manifest['title']}")
    info(f"  slug:      {slug}")
    info(f"  language:  {manifest['language']}")
    info(f"  stages:    {total}")
    info(f"  workspace: {WORKSPACE_DIR.relative_to(ROOT)}/ (fresh git repo, starter code)")
    info(f"  run:       {manifest['build_cmd'] + ' && ' if manifest['build_cmd'].strip() else ''}{manifest['run_cmd']}")
    info("")
    info("Next: implement Stage 1 in workspace/, then run `python3 buildbox.py test`.")
    print_spec(slug, stage_by_number(manifest, 1))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    state = None
    try:
        state = load_state()
    except BuildBoxError:
        state = None
    active = state.get("challenge") if state else None

    if not CHALLENGES_DIR.is_dir():
        info("No courses found. Ask OpenCode to run /new-course <topic> in <language>.")
        return 0

    entries: list[tuple[str, dict | None, str | None]] = []
    for path in sorted(CHALLENGES_DIR.iterdir()):
        if not path.is_dir():
            continue
        try:
            manifest = load_manifest(path.name)
            entries.append((path.name, manifest, None))
        except BuildBoxError as exc:
            entries.append((path.name, None, str(exc)))

    if not entries:
        info("No courses found. Ask OpenCode to run /new-course <topic> in <language>.")
        return 0

    info(paint("Available BuildBox courses:", BOLD))
    for slug, manifest, error in entries:
        marker = paint("*", CYAN) if slug == active else " "
        if error:
            warn(f" {marker} {slug}  [invalid: {error}]")
            continue
        total = len(manifest["stages"])
        info(
            f" {marker} {paint(slug, BOLD)}  ({manifest['language']}, {total} stages) — {manifest['title']}"
        )
    if active:
        info(f"\n{paint('*', CYAN)} = active course")
    info("\nStart a course with: python3 buildbox.py init <slug>")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state, manifest, slug = require_active()
    total = len(manifest["stages"])
    current = int(state.get("current_stage", 1))
    completed = [int(n) for n in state.get("completed_stages", [])]
    if current > total:
        current = total
    stage = stage_by_number(manifest, current)
    all_done = len(completed) >= total

    info(paint("BuildBox status", BOLD))
    info(f"  Course:      {manifest['title']} ({paint(slug, BOLD)})")
    info(f"  Language:    {manifest['language']}")
    if all_done:
        info(f"  Stage:       {current}/{total} — {stage['title']} {paint('(COMPLETED)', GREEN)}")
    else:
        info(f"  Stage:       {current}/{total} — {stage['title']}")
    info(f"  Completed:   {', '.join(str(n) for n in sorted(completed)) if completed else '(none)'}")
    info(f"  Workspace:   {WORKSPACE_DIR.relative_to(ROOT)}/")

    if not WORKSPACE_DIR.exists():
        warn("  workspace/ is missing — run `python3 buildbox.py init " + slug + "` to recreate it.")
        return 0
    if not (WORKSPACE_DIR / ".git").exists():
        warn("  workspace/ is not a git repository.")
        return 0

    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], WORKSPACE_DIR, check=False).stdout.strip()
    tags = git(["tag", "--list", "stage-*-pass"], WORKSPACE_DIR, check=False).stdout.split()
    status = git(["status", "--short"], WORKSPACE_DIR, check=False).stdout.rstrip()
    info(f"  Git branch:  {branch or '(unknown)'}")
    info(f"  Git tags:    {', '.join(sorted(tags)) if tags else '(none)'}")
    info("")
    info(paint("Git status (workspace/):", BOLD))
    if status:
        for line in status.splitlines():
            info(f"  {line}")
    else:
        info("  (clean working tree)")
    if not all_done:
        info(f"\nNext: implement Stage {current} in workspace/, then run `python3 buildbox.py test`.")
    else:
        info("\nCourse complete. Run `python3 buildbox.py list` to pick another course.")
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    state, manifest, slug = require_active()
    total = len(manifest["stages"])
    if args.stage is not None:
        target = args.stage
        if target < 1 or target > total:
            raise BuildBoxError(f"--stage must be between 1 and {total}")
        reason = "explicit --stage"
    else:
        target = int(state.get("current_stage", 1))
        target = max(1, min(target, total))
        reason = "current stage"

    info(paint(f"BuildBox test — {manifest['title']}", BOLD))
    info(f"  course: {slug}   target: stages 1..{target} of {total}")
    print()
    passed, summary = execute_tests(manifest, target, reason=reason)
    info(paint("Stage-by-stage results:", BOLD))
    for line in summary:
        info(line)
    info("")
    info(f"Full log: {LOG_FILE.relative_to(ROOT)}")
    if passed:
        ok(f"RESULT: PASS — stages 1..{target} all passed.")
        completed = state.get("completed_stages", [])
        if target >= int(state.get("current_stage", 1)) and target not in completed:
            info(f"Run `python3 buildbox.py next` to lock in Stage {target} and unlock the next stage.")
        return 0
    fail(f"RESULT: FAIL — see {LOG_FILE.name} for full output.")
    return 1


def cmd_next(args: argparse.Namespace) -> int:
    state, manifest, slug = require_active()
    total = len(manifest["stages"])
    completed = [int(n) for n in state.get("completed_stages", [])]
    if len(completed) >= total:
        ok("Course already complete — every stage has been locked in.")
        info("Run `python3 buildbox.py list` to pick another course.")
        return 0

    current = int(state.get("current_stage", 1))
    stage = stage_by_number(manifest, current)

    info(paint(f"Verifying Stage {current}: {stage['title']}", BOLD))
    passed, summary = execute_tests(manifest, current, reason="next verification")
    for line in summary:
        info(line)
    info("")
    if not passed:
        fail(
            f"Stage {current} has not passed yet. Fix the failing tests and re-run "
            f"`python3 buildbox.py test` (full log: {LOG_FILE.name})."
        )
        return 1

    # Commit workspace changes, if any.
    git(["add", "-A"], WORKSPACE_DIR)
    has_staged = git(["diff", "--cached", "--quiet"], WORKSPACE_DIR, check=False).returncode != 0
    if has_staged:
        git(["commit", "-q", "-m", f"feat: complete stage {current:02d} — {stage['title']}"], WORKSPACE_DIR)
    else:
        info("No workspace changes to commit (already committed).")

    tag = f"stage-{current:02d}-pass"
    git(["tag", "-f", tag], WORKSPACE_DIR, check=False)
    # -f on an existing tag still needs a message-free lightweight tag; verify.
    tags = git(["tag", "--list", tag], WORKSPACE_DIR, check=False).stdout.split()
    if tag not in tags:
        raise BuildBoxError(f"Failed to create git tag {tag} in workspace/")

    if current not in completed:
        completed.append(current)
    completed = sorted(set(completed))
    state["completed_stages"] = completed

    if current >= total:
        state["current_stage"] = current
        save_state(state)
        info("")
        ok(f"Stage {current} complete ({tag} tagged). All {total} stages finished — course complete!")
        info("Inspect your work with `git log --oneline` and `git tag` inside workspace/.")
        return 0

    state["current_stage"] = current + 1
    save_state(state)
    info("")
    ok(f"Stage {current} complete — committed and tagged {tag}.")
    print_spec(slug, stage_by_number(manifest, current + 1))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="buildbox.py",
        description=(
            "BuildBox — stage-by-stage systems programming courses with isolated "
            "starter code, git-tracked workspace, and black-box tests."
        ),
        epilog=(
            "Typical loop:\n"
            "  python3 buildbox.py list\n"
            "  python3 buildbox.py init <slug>\n"
            "  ... implement the stage in workspace/ ...\n"
            "  python3 buildbox.py test\n"
            "  python3 buildbox.py next\n"
            "  python3 buildbox.py status\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p_init = sub.add_parser(
        "init",
        help="load a course's starter into workspace/ and show Stage 1",
        description=(
            "Validate challenges/<slug>/manifest.json, back up workspace/ if dirty, "
            "replace it with the course starter, initialize a fresh git repo, and set "
            "the state to Stage 1."
        ),
    )
    p_init.add_argument("slug", help="course slug under challenges/")
    p_init.set_defaults(func=cmd_init)

    p_status = sub.add_parser(
        "status",
        help="show active course, current stage, progress, and workspace git status",
    )
    p_status.set_defaults(func=cmd_status)

    p_test = sub.add_parser(
        "test",
        help="build and run cumulative black-box tests for stages 1..current",
        description=(
            "Run manifest build_cmd in workspace/, then run cumulative tests from "
            "Stage 1 through the current stage (or --stage N). Full output is saved "
            "to .buildbox_last_run.log."
        ),
    )
    p_test.add_argument(
        "--stage",
        type=int,
        default=None,
        metavar="N",
        help="run tests cumulatively up to stage N instead of the current stage",
    )
    p_test.set_defaults(func=cmd_test)

    p_next = sub.add_parser(
        "next",
        help="verify the current stage, commit+tag workspace/, and unlock the next stage",
    )
    p_next.set_defaults(func=cmd_next)

    p_list = sub.add_parser("list", help="list all available courses in challenges/")
    p_list.set_defaults(func=cmd_list)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except BuildBoxError as exc:
        fail(f"BuildBox error: {exc}")
        return 1
    except KeyboardInterrupt:
        fail("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
