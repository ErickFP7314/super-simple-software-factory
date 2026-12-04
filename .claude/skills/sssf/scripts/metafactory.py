#!/usr/bin/env -S uv run
# /// script
# dependencies = []
# ///
"""Metafactory: the factory that builds your factories.

A factory exists in three states. This script manages the first two:

  template  the files in this skill (base, plus specialized overlays: crud, rag, hotfix)
  factory   a repo that was stamped from a template (a "running factory" once it has a purpose)

Usage:
    uv run <skill>/scripts/metafactory.py templates
    uv run <skill>/scripts/metafactory.py spin <base|crud,rag,...> <dest-dir>
    uv run <skill>/scripts/metafactory.py list
    uv run <skill>/scripts/metafactory.py upgrade [factory]          # add what is missing, never overwrite
    uv run <skill>/scripts/metafactory.py drift [factory] [--diff]   # where the factory differs from its template
    uv run <skill>/scripts/metafactory.py backport <factory> <path>... --reason "..." [--yes]
    uv run <skill>/scripts/metafactory.py changelog [n]

`factory` is a registered name or a directory (default: the current directory).
`backport` copies an improved file from a factory back into the template, so
every NEW factory starts with it. It shows the diff and changes nothing unless
you pass --yes. Every backport is appended to templates/CHANGELOG.jsonl, which
nothing edits or deletes. The registry lives in ~/.sssf/registry.json
(override the folder with SSSF_HOME).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
TEMPLATES = SKILL / "templates"
OVERLAYS = TEMPLATES / "factories"
TEMPLATE_LOG = TEMPLATES / "CHANGELOG.jsonl"


def home() -> Path:
    return Path(os.environ.get("SSSF_HOME", Path.home() / ".sssf"))


def registry_path() -> Path:
    return home() / "registry.json"


# ── what a template is ───────────────────────────────────────────────────────

def overlays() -> dict[str, dict]:
    out = {}
    for meta in sorted(OVERLAYS.glob("*/factory.json")):
        out[meta.parent.name] = json.loads(meta.read_text())
    return out


def _walk(src: Path, dest_prefix: str):
    if not src.exists():
        return
    if src.is_file():
        yield dest_prefix, src
        return
    for p in sorted(src.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            yield f"{dest_prefix}/{p.relative_to(src).as_posix()}", p


def file_map(names: list[str]) -> list[tuple[str, Path]]:
    """(path inside a factory, source file in the skill) for the base plus the given overlays."""
    items: list[tuple[str, Path]] = []
    items += _walk(TEMPLATES / "adws", "adws")
    items += _walk(TEMPLATES / "prompt_engineering", "adws/adw_data/prompt_engineering")
    items += _walk(TEMPLATES / "harness_engineering", "adws/adw_data/harness_engineering")
    for cfg in ("sssf.config.yaml", "sssf.claude.config.yaml"):
        items += _walk(TEMPLATES / cfg, f"adws/adw_sssf_config/{cfg}")
    items += _walk(TEMPLATES / "env.sample", ".env.sample")
    items += _walk(TEMPLATES / "justfile", "justfile")
    for name in names:
        if name not in overlays():
            raise SystemExit(f"unknown template {name!r}; available: base, {', '.join(overlays())}")
        o = OVERLAYS / name
        items += _walk(o / "adws", "adws")
        items += _walk(o / "adw_data", "adws/adw_data")
    return items


def stamp_files(dest: Path, names: list[str], force: bool, stamped: list, skipped: list) -> None:
    for rel, src in file_map(names):
        target = dest / rel
        if target.exists() and not force:
            skipped.append(str(target))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src.read_bytes())
        stamped.append(str(target))


def _agent_blocks(text: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=  - name: )", text)
    blocks = {}
    for part in parts[1:]:
        m = re.match(r"  - name:\s*(\S+)", part)
        if m:
            blocks[m.group(1)] = part.rstrip("\n") + "\n"
    return blocks


def upgrade_configs(dest: Path) -> list[str]:
    """Append agents that the template has and the factory's roster lacks. Never edits an existing agent."""
    added = []
    for cfg in ("sssf.config.yaml", "sssf.claude.config.yaml"):
        target = dest / "adws/adw_sssf_config" / cfg
        if not target.is_file():
            continue
        have = set(_agent_blocks(target.read_text()))
        missing = [(n, b) for n, b in _agent_blocks((TEMPLATES / cfg).read_text()).items() if n not in have]
        if missing:
            with target.open("a") as f:
                f.write("".join("\n" + b for _, b in missing))
            added += [f"{cfg}: agent {n}" for n, _ in missing]
    return added


# ── registry ─────────────────────────────────────────────────────────────────

def load_registry() -> dict:
    try:
        return json.loads(registry_path().read_text())
    except (OSError, json.JSONDecodeError):
        return {"factories": []}


def save_registry(reg: dict) -> None:
    home().mkdir(parents=True, exist_ok=True)
    tmp = registry_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=2))
    tmp.replace(registry_path())


def register(path: Path, template: list[str]) -> None:
    reg = load_registry()
    reg["factories"] = [f for f in reg["factories"] if f["path"] != str(path)]
    reg["factories"].append({"name": path.name, "path": str(path), "template": template,
                             "created": time.strftime("%Y-%m-%dT%H:%M:%S")})
    save_registry(reg)


def resolve_factory(arg: str | None) -> Path:
    if not arg or arg == ".":
        return Path.cwd().resolve()
    for f in load_registry()["factories"]:
        if f["name"] == arg:
            return Path(f["path"])
    p = Path(arg).expanduser()
    if p.is_dir():
        return p.resolve()
    raise SystemExit(f"no registered factory or directory named {arg!r}")


def factory_overlays(path: Path) -> list[str]:
    meta = path / "adws/adw_data/factory.json"
    try:
        return [n for n in json.loads(meta.read_text()).get("overlays", []) if n in overlays()]
    except (OSError, json.JSONDecodeError):
        return [n for n in overlays() if (path / f"adws/adw_{n}.py").is_file()]


# ── the operations ───────────────────────────────────────────────────────────

def list_templates() -> list[dict]:
    log = read_log(200)
    out = [{"name": "base", "title": "Base", "description": "Los 13 workflows base, el roster, el agente dueño y las decisiones humanas.",
            "adw": "", "changes": sum(1 for e in log if e.get("template") == "base")}]
    for name, meta in overlays().items():
        out.append({**meta, "changes": sum(1 for e in log if e.get("template") == name)})
    return out


def spin(names: list[str], dest: Path) -> dict:
    existed = dest.exists()
    dest.mkdir(parents=True, exist_ok=True)
    stamped: list[str] = []
    skipped: list[str] = []
    stamp_files(dest, names, False, stamped, skipped)
    gi = dest / ".gitignore"
    entries = ["adws/adw_data/sessions/", "adws/adw_data/sssf.db*", ".env", "__pycache__/", "*.pyc"]
    have = gi.read_text().splitlines() if gi.exists() else []
    missing = [e for e in entries if e not in have]
    if missing:
        with gi.open("a") as f:
            f.write("\n# sssf runtime\n" + "\n".join(missing) + "\n")
    meta = dest / "adws/adw_data/factory.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"overlays": names, "spun": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=2))
    git = "existing repo"
    if not (dest / ".git").exists():
        if existed:
            git = "NOT a git repo: run `git init` and make a first commit before any chain that commits"
        else:
            subprocess.run(["git", "init", "-q"], cwd=dest, check=False)
            git = "git repo initialized (make a first commit before any chain that commits)"
    register(dest, names)
    return {"dest": str(dest), "stamped": len(stamped), "skipped": len(skipped), "git": git}


def upgrade(path: Path) -> dict:
    names = factory_overlays(path)
    stamped: list[str] = []
    skipped: list[str] = []
    stamp_files(path, names, False, stamped, skipped)
    added = upgrade_configs(path)
    return {"factory": str(path), "overlays": names, "added_files": [Path(s).relative_to(path).as_posix() for s in stamped],
            "added_agents": added}


def drift(path: Path) -> list[dict]:
    rows = []
    for rel, src in file_map(factory_overlays(path)):
        target = path / rel
        if not target.is_file():
            rows.append({"path": rel, "state": "missing"})
        elif target.read_bytes() != src.read_bytes():
            rows.append({"path": rel, "state": "differs"})
    return rows


def diff_text(path: Path, rel: str) -> str:
    src = dict(file_map(factory_overlays(path))).get(rel)
    if not src:
        return ""
    a = src.read_text(errors="replace").splitlines(keepends=True)
    b = (path / rel).read_text(errors="replace").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, f"template/{rel}", f"factory/{rel}"))


def _template_name(rel: str, src: Path) -> str:
    return src.relative_to(OVERLAYS).parts[0] if OVERLAYS in src.parents else "base"


def backport(path: Path, rels: list[str], reason: str, yes: bool) -> list[dict]:
    mapping = dict(file_map(factory_overlays(path)))
    results = []
    for rel in rels:
        src = mapping.get(rel)
        target = path / rel
        if not src:
            results.append({"path": rel, "result": "refused: not a template file"})
        elif not target.is_file():
            results.append({"path": rel, "result": "refused: the factory has no such file"})
        elif target.read_bytes() == src.read_bytes():
            results.append({"path": rel, "result": "nothing to backport: identical"})
        elif not yes:
            results.append({"path": rel, "result": "dry run: pass --yes to apply", "diff": diff_text(path, rel)})
        else:
            before = hashlib.sha256(src.read_bytes()).hexdigest()[:12]
            src.write_bytes(target.read_bytes())
            after = hashlib.sha256(src.read_bytes()).hexdigest()[:12]
            with TEMPLATE_LOG.open("a") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "template": _template_name(rel, src),
                                    "path": rel, "from_factory": path.name, "reason": reason,
                                    "sha_before": before, "sha_after": after}) + "\n")
            results.append({"path": rel, "result": "backported into the template"})
    return results


def read_log(n: int = 20) -> list[dict]:
    if not TEMPLATE_LOG.exists():
        return []
    rows = []
    for line in TEMPLATE_LOG.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return rows[-n:][::-1]


# ── cli ──────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("templates")
    p = sub.add_parser("spin"); p.add_argument("template"); p.add_argument("dest")
    sub.add_parser("list")
    p = sub.add_parser("upgrade"); p.add_argument("factory", nargs="?")
    p = sub.add_parser("drift"); p.add_argument("factory", nargs="?"); p.add_argument("--diff", action="store_true")
    p = sub.add_parser("backport"); p.add_argument("factory"); p.add_argument("paths", nargs="+")
    p.add_argument("--reason", required=True); p.add_argument("--yes", action="store_true")
    p = sub.add_parser("changelog"); p.add_argument("n", nargs="?", type=int, default=20)
    a = ap.parse_args()

    if a.cmd == "templates":
        for t in list_templates():
            print(f"{t['name']:8} {t.get('title', ''):16} {t['description']}  ({t['changes']} backport(s))")
    elif a.cmd == "spin":
        names = [] if a.template == "base" else [x for x in a.template.split(",") if x]
        r = spin(names, Path(a.dest).expanduser().resolve())
        print(f"factory ready at {r['dest']}\n  stamped {r['stamped']} file(s), {r['skipped']} already there\n  git: {r['git']}")
        print("next: cp .env.sample .env (pi roster), or use adws/adw_sssf_config/sssf.claude.config.yaml")
    elif a.cmd == "list":
        for f in load_registry()["factories"]:
            state = "ok" if Path(f["path"]).is_dir() else "MISSING"
            print(f"{f['name']:24} {state:8} {','.join(f['template']) or 'base':16} {f['path']}")
    elif a.cmd == "upgrade":
        r = upgrade(resolve_factory(a.factory))
        print(f"{r['factory']} (overlays: {', '.join(r['overlays']) or 'none'})")
        print(f"  added {len(r['added_files'])} file(s), {len(r['added_agents'])} agent(s); nothing was overwritten")
        for x in r["added_files"] + r["added_agents"]:
            print(f"    + {x}")
    elif a.cmd == "drift":
        path = resolve_factory(a.factory)
        rows = drift(path)
        for r in rows:
            print(f"{r['state']:8} {r['path']}")
            if a.diff and r["state"] == "differs":
                print(diff_text(path, r["path"]))
        print(f"{len(rows)} file(s) differ from the template" if rows else "identical to the template")
    elif a.cmd == "backport":
        for r in backport(resolve_factory(a.factory), a.paths, a.reason, a.yes):
            print(f"{r['path']}: {r['result']}")
            if r.get("diff"):
                print(r["diff"])
    elif a.cmd == "changelog":
        for e in read_log(a.n):
            print(f"{e['ts']}  {e['template']:8} {e['path']}  from {e['from_factory']}: {e['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
