"""Gates and checks for the specialized factories (crud, rag, hotfix, owner).

Same rule as gates.py: verify what is mechanically checkable, never guess.
Anything an agent hands over as a COMMAND is run here by code, with no shell,
a timeout and the output kept verbatim as evidence.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

from .data_types import EnvelopeBase, GateReport, VerifyOutput

CRUD_OPERATIONS = {"create", "read", "update", "delete", "list"}
TAIL = 1500


# ── running an agent-declared command ────────────────────────────────────────

def run_command(command: str, timeout: int = 300, cwd: str | Path | None = None) -> tuple[int, str]:
    """Run `command` as an argv (shlex-split, NO shell). Returns (exit code, output tail)."""
    try:
        argv = shlex.split(command)
    except ValueError as error:
        return 2, f"command could not be parsed: {error}"
    if not argv:
        return 2, "empty command"
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except FileNotFoundError:
        return 127, f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    return done.returncode, (done.stdout + done.stderr)[-TAIL:]


def as_verify(passed: bool, what: str, failures: list[str]) -> VerifyOutput:
    return VerifyOutput(status="success" if passed else "fail",
                        summary=f"{what}: {'passed' if passed else str(len(failures)) + ' failure(s)'}",
                        notes_for_next_agent="" if passed else "Fix every failure below; the output is verbatim.",
                        passed=passed, failures=failures)


# ── crud ─────────────────────────────────────────────────────────────────────

def _manifest(run) -> dict:
    return json.loads((Path(run.context_handoff_dir) / "crud_manifest.json").read_text())


def crud_manifest(envelope: EnvelopeBase, run) -> GateReport:
    """The plan must carry a manifest naming every entity and all five operations."""
    report = GateReport()
    try:
        manifest = _manifest(run)
    except (OSError, json.JSONDecodeError) as error:
        return report.check("crud_manifest.json", False, f"missing or not valid JSON: {error}")
    entities = manifest.get("entities") or []
    report.check("entities", bool(entities), f"{len(entities)} entity(ies)" if entities else "no entities listed")
    for e in entities:
        name = e.get("name", "?")
        missing = CRUD_OPERATIONS - set(e.get("operations", []))
        report.check(f"{name}: operations", not missing,
                     "create/read/update/delete/list" if not missing else f"missing {sorted(missing)}")
        report.check(f"{name}: tests declared", bool(e.get("files", {}).get("tests")),
                     "tests file declared" if e.get("files", {}).get("tests") else "no tests file declared")
    return report


def crud_files_exist(envelope: EnvelopeBase, run) -> GateReport:
    """Every file the manifest promised must exist after the build."""
    report = GateReport()
    try:
        entities = _manifest(run).get("entities") or []
    except (OSError, json.JSONDecodeError):
        return report.check("crud_manifest.json", False, "cannot read the manifest")
    for e in entities:
        for kind, rel in (e.get("files") or {}).items():
            ok = Path(rel).is_file()
            report.check(f"{e.get('name', '?')}.{kind}: {rel}", ok, "exists" if ok else "declared file does not exist")
    return report


# ── hotfix ───────────────────────────────────────────────────────────────────

def has_test_command(envelope: EnvelopeBase, run) -> GateReport:
    cmd = getattr(envelope, "test_command", "")
    return GateReport().check("test_command", bool(cmd.strip()),
                              cmd if cmd.strip() else "the reproduction must come with the command that runs it")


def files_unchanged(paths: list[str]):
    """Gate factory: the given files must be byte-identical to now (the repro test is not the fixer's to edit)."""
    import hashlib
    before = {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths if Path(p).is_file()}

    def gate(envelope: EnvelopeBase, run) -> GateReport:
        report = GateReport()
        for p, digest in before.items():
            now = hashlib.sha256(Path(p).read_bytes()).hexdigest() if Path(p).is_file() else None
            report.check(p, now == digest, "unchanged" if now == digest else "the fix edited the reproduction test")
        if not before:
            report.check("repro files", False, "no reproduction file to protect: the repro declared no changed files")
        return report
    gate.__name__ = "files_unchanged"
    return gate


# ── owner ────────────────────────────────────────────────────────────────────

def patch_within(prefixes: list[str]):
    """Gate factory: the proposed patch touches only `prefixes` and applies cleanly."""
    def gate(envelope: EnvelopeBase, run) -> GateReport:
        report = GateReport()
        patch = Path(getattr(envelope, "patch_path", "") or "")
        if not getattr(envelope, "target_files", None) and (not patch.is_file() or not patch.read_text().strip()):
            return report.check("patch", True, "no change proposed (the owner found no pattern)")
        if not patch.is_file():
            return report.check("patch", False, "patch_path does not exist")
        text = patch.read_text()
        paths = {m.group(2) for m in re.finditer(r"^(\+\+\+|---) [ab]/(\S+)", text, re.M)}
        bad = sorted(p for p in paths if not any(p.startswith(x) for x in prefixes) or ".." in p)
        report.check("patch scope", bool(paths) and not bad,
                     f"{len(paths)} file(s), all inside {prefixes}" if paths and not bad
                     else f"outside the allowed scope {prefixes}: {bad}" if bad else "the patch touches no file")
        done = subprocess.run(["git", "apply", "--check", str(patch)], capture_output=True, text=True)
        report.check("git apply --check", done.returncode == 0,
                     "applies cleanly" if done.returncode == 0 else done.stderr.strip()[-400:])
        return report
    gate.__name__ = "patch_within"
    return gate


# ── rag ──

def rag_declared(envelope: EnvelopeBase, run) -> GateReport:
    """The builder must hand over the means to measure retrieval, not just the pipeline."""
    report = GateReport()
    cmd, ev = getattr(envelope, "query_command", ""), getattr(envelope, "eval_path", "")
    report.check("query_command", bool(cmd.strip()), cmd or "missing: how do we ask the pipeline a question?")
    report.check("eval_path", bool(ev) and Path(ev).is_file(), ev if ev and Path(ev).is_file() else "eval set file missing")
    return report


def rag_evaluate(query_command: str, eval_path: str, k: int, min_hit: float) -> VerifyOutput:
    """hit@k over an eval set. `<query_command> "<question>"` must print a JSON list of source ids."""
    try:
        queries = json.loads(Path(eval_path).read_text()).get("queries", [])
    except (OSError, json.JSONDecodeError) as error:
        return as_verify(False, "retrieval eval", [f"eval set unreadable ({eval_path}): {error}"])
    if len(queries) < 5:
        return as_verify(False, "retrieval eval",
                         [f"the eval set has {len(queries)} question(s); at least 5 are needed to mean anything"])
    hits, failures = 0, []
    for item in queries:
        question, expected = item.get("q", ""), item.get("expected_source", "")
        code, out = run_command(f"{query_command} {shlex.quote(question)}", timeout=120)
        try:
            got = [str(x) for x in json.loads(out.strip().splitlines()[-1])][:k] if code == 0 else []
        except (json.JSONDecodeError, IndexError):
            got = []
        if any(expected and expected in g for g in got):
            hits += 1
        else:
            failures.append(f"q={question!r} expected {expected!r}, got {got or 'nothing'} (exit {code})")
    rate = hits / len(queries)
    ok = rate >= min_hit
    return as_verify(ok, f"hit@{k} = {rate:.2f} (needs >= {min_hit:.2f}, {hits}/{len(queries)} questions)",
                     failures if not ok else [])
