#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""SSSF Factory UI — a small local control surface for an installed factory.

    uv run .claude/skills/sssf/apps/factory-ui/server.py            # cwd is the repo
    uv run .../server.py --project /path/to/repo --port 4900

Principles (from the Tiny Software Factories lessons):
  - the human is NEAR the loop: inbox of what needs attention, one-click review
  - agent-access parity: every button is one call of the API listed at /api/index,
    so a Claude session can do anything the UI can
  - Core 4 per agent: context, model, prompt, tools, all visible in one place
  - observability: runs -> phases -> agents -> tool calls -> raw files (zoom up/down)

Safety: binds to 127.0.0.1, rejects foreign Host/Origin headers, needs the
X-SSSF-UI header on every POST, never shells out (argv lists only), and serves
files only from inside adws/adw_data/sessions/. It starts nothing by itself:
runs and cron jobs happen only when you press the button / enable the job.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent.parent            # .claude/skills/sssf


def _load_metafactory():
    import importlib.util
    spec = importlib.util.spec_from_file_location("metafactory", SKILL / "scripts" / "metafactory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MF = _load_metafactory()
THINKING = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,80}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
MAX_FILE = 200_000


class Factory:
    def __init__(self, project: Path):
        self.root = project.resolve()
        self.adws = self.root / "adws"
        self.data = self.adws / "adw_data"
        self.db = self.data / "sssf.db"
        self.cfg_dir = self.adws / "adw_sssf_config"
        self.crons_path = self.data / "ui_crons.json"
        self.runs_dir = self.data / "ui_runs"
        self.children: dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()

    # ── db ───────────────────────────────────────────────────────────────
    def ro(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        return con

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        if not self.db.exists():
            return []
        with self.ro() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def installed(self) -> bool:
        return self.adws.is_dir() and any(self.adws.glob("adw_*.py"))

    # ── listings ─────────────────────────────────────────────────────────
    def list_adws(self) -> list[dict]:
        out = []
        for p in sorted(self.adws.glob("adw_*.py")):
            doc = p.read_text(errors="replace")
            m = re.search(r"Phases?:\s*(.+)", doc)
            out.append({"name": p.stem, "phases": m.group(1).strip() if m else ""})
        return out

    def list_configs(self) -> list[str]:
        return sorted(p.name for p in self.cfg_dir.glob("*.yaml")) if self.cfg_dir.is_dir() else []

    def config_path(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yaml", name or ""):
            raise ValueError("bad config name")
        p = self.cfg_dir / name
        if not p.is_file():
            raise ValueError(f"config not found: {name}")
        return p

    # ── roster (text-level parse/edit so comments survive) ───────────────
    def roster(self, name: str) -> dict:
        lines = self.config_path(name).read_text().splitlines()
        defaults: dict = {}
        agents: list[dict] = []
        section = cur = sub = None
        for line in lines:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            ind = len(line) - len(line.lstrip())
            body = line.strip()
            if ind == 0:
                section = body.rstrip(":")
                cur = sub = None
                continue
            if section == "defaults" and ind == 2:
                k, _, v = body.partition(":")
                sub = k if not v.strip() else None
                if v.strip():
                    defaults[k] = _scalar(v)
                else:
                    defaults[k] = []
            elif section == "defaults" and ind >= 4 and body.startswith("- ") and sub:
                defaults[sub].append(_scalar(body[2:]))
            elif section == "agents":
                if ind == 2 and body.startswith("- name:"):
                    cur = {"name": _scalar(body.split(":", 1)[1]), "tools": [], "writes": None}
                    agents.append(cur)
                    sub = None
                elif cur is not None and ind == 4 and ":" in body and not body.startswith("- "):
                    k, _, v = body.partition(":")
                    if k in ("tools", "writes", "prompt_engineering"):
                        sub = k
                        if k == "writes":
                            cur["writes"] = [] if not v.strip().startswith("[]") else []
                        elif k == "prompt_engineering":
                            cur[k] = {}
                    else:
                        sub = None
                        cur[k] = _scalar(v)
                elif cur is not None and ind >= 6 and sub:
                    if sub in ("tools", "writes") and body.startswith("- "):
                        (cur[sub] if cur[sub] is not None else []).append(_scalar(body[2:]))
                    elif sub == "prompt_engineering" and ":" in body:
                        k, _, v = body.partition(":")
                        cur[sub][k] = _scalar(v)
        for a in agents:
            for kind, rel in (a.get("prompt_engineering") or {}).items():
                f = self.root / rel
                a.setdefault("prompts", {})[kind] = {
                    "path": rel, "text": f.read_text(errors="replace")[:6000] if f.is_file() else None}
        eff_tools = defaults.get("tools", [])
        for a in agents:
            a["model_effective"] = a.get("model", defaults.get("model"))
            a["thinking_effective"] = a.get("thinking", defaults.get("thinking"))
            a["tools_effective"] = a["tools"] or eff_tools
        return {"config": name, "defaults": {k: v for k, v in defaults.items() if k != "protected_files"},
                "agents": agents}

    def set_roster(self, name: str, agent: str, key: str, value: str) -> dict:
        if key not in ("model", "thinking"):
            raise ValueError("only model/thinking are editable here")
        if key == "model" and not MODEL_RE.match(value):
            raise ValueError("bad model id")
        if key == "thinking" and value not in THINKING:
            raise ValueError(f"thinking must be one of {sorted(THINKING)}")
        path = self.config_path(name)
        lines = path.read_text().splitlines()
        target_ind, start, end = (2, None, len(lines))
        if agent == "__defaults__":
            for i, l in enumerate(lines):
                if l.startswith("defaults:"):
                    start = i + 1
            end = next((i for i in range(start or 0, len(lines))
                        if lines[i].strip() and not lines[i].startswith(" ")
                        and not lines[i].startswith("#") and i >= (start or 0)), len(lines))
            target_ind = 2
        else:
            for i, l in enumerate(lines):
                if re.match(rf"^  - name:\s*{re.escape(agent)}\s*$", l):
                    start = i + 1
                    break
            if start is not None:
                end = next((i for i in range(start, len(lines))
                            if re.match(r"^  - name:", lines[i])), len(lines))
            target_ind = 4
        if start is None:
            raise ValueError(f"agent not found: {agent}")
        pat = re.compile(rf"^{' ' * target_ind}{key}:(\s*)([^#\n]*?)(\s*#.*)?$")
        for i in range(start, end):
            m = pat.match(lines[i])
            if m:
                lines[i] = f"{' ' * target_ind}{key}: {value}{m.group(3) or ''}"
                break
        else:
            lines.insert(start, f"{' ' * target_ind}{key}: {value}")
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(path)
        return self.roster(name)

    # ── sessions ─────────────────────────────────────────────────────────
    def overview(self) -> dict:
        sessions = self.q(
            "select s.adw_id, s.adw_name, s.request, s.status, s.started_at, s.ended_at, "
            "s.total_tokens, s.total_cost, coalesce(s.archived,0) archived, "
            "(select count(*) from processes p where p.adw_id=s.adw_id and p.ended_at is null) alive, "
            "(select count(*) from phases f where f.adw_id=s.adw_id) phases, "
            "(select count(*) from phases f where f.adw_id=s.adw_id and f.status='fail') failed "
            "from sessions s order by s.started_at desc limit 60")
        attention = []
        for s in sessions:
            if s["archived"]:
                continue
            if s["alive"]:
                continue
            reason = "falló" if s["status"] not in ("pass", "success", "completed") or s["failed"] else "por revisar"
            attention.append({"adw_id": s["adw_id"], "reason": reason, "request": s["request"],
                              "adw_name": s["adw_name"], "status": s["status"]})
        counts: dict[str, list[str]] = {}
        for s in sessions:
            key = re.sub(r"\s+", " ", (s["request"] or "").strip().lower())[:120]
            if key:
                counts.setdefault(key, []).append(s["adw_id"])
        repeated = [{"request": k, "times": len(v)} for k, v in counts.items() if len(v) >= 3]
        pending = self.q("select count(*) n from decisions where status='pending'")
        return {"pending_decisions": pending[0]["n"] if pending else 0,
                "installed": self.installed(), "project": str(self.root),
                "db": self.db.exists(), "sessions": sessions, "attention": attention,
                "repeated": repeated,
                "running": sum(1 for s in sessions if s["alive"]),
                "tokens": sum(s["total_tokens"] or 0 for s in sessions),
                "cost": round(sum(s["total_cost"] or 0 for s in sessions), 4)}

    def session(self, adw_id: str) -> dict:
        _id(adw_id)
        s = self.q("select * from sessions where adw_id=?", (adw_id,))
        if not s:
            raise ValueError("unknown session")
        phases = self.q("select phase_id,seq,name,kind,owner,description,status,attempt,retries,error,"
                        "started_at,ended_at from phases where adw_id=? order by seq", (adw_id,))
        for p in phases:  # the framework writes success|fail|running; the UI speaks pass|fail|running
            if p["status"] == "success":
                p["status"] = "pass"
        return {
            "session": s[0],
            "phases": phases,
            "agents": self.q("select agent,coding_agent,model,color,context_tokens,context_window,"
                             "last_used_at from agent_sessions where adw_id=?", (adw_id,)),
            "gates": self.q("select phase_id,attempt,gate,passed,violations_json,checks_json,created_at "
                            "from gate_results where adw_id=? order by id", (adw_id,)),
            "envelopes": self.q("select envelope_id,phase_id,agent,output_type,valid,attempt,created_at,"
                                "substr(payload_json,1,1500) payload from envelopes where adw_id=? "
                                "order by created_at", (adw_id,)),
            "processes": self.q("select kind,name,pid,started_at,ended_at from processes where adw_id=?",
                                (adw_id,)),
        }

    def events(self, adw_id: str, after: int, limit: int = 200) -> list[dict]:
        _id(adw_id)
        rows = self.q("select rowid rid, phase_id, type, name, tokens, started_at, ended_at, "
                      "substr(payload_json,1,400) payload from events where adw_id=? and rowid>? "
                      "order by rowid limit ?", (adw_id, after, limit))
        for r in rows:
            r["summary"] = _summarize(r)
        return rows

    def event(self, rid: int) -> dict:
        rows = self.q("select rowid rid,* from events where rowid=?", (rid,))
        if not rows:
            raise ValueError("unknown event")
        return rows[0]

    def session_dir(self, adw_id: str) -> Path:
        return self.data / "sessions" / _id(adw_id)

    def files(self, adw_id: str) -> list[dict]:
        base = self.session_dir(adw_id)
        if not base.is_dir():
            return []
        out = []
        for p in sorted(base.rglob("*")):
            if p.is_file() and not p.is_symlink():
                out.append({"path": str(p.relative_to(base)), "size": p.stat().st_size})
            if len(out) >= 300:
                break
        return out

    def file(self, adw_id: str, rel: str) -> dict:
        base = self.session_dir(adw_id).resolve()
        p = (base / rel).resolve()
        if base not in p.parents or not p.is_file():
            raise ValueError("path outside the session folder")
        data = p.read_bytes()[:MAX_FILE]
        return {"path": rel, "truncated": p.stat().st_size > MAX_FILE,
                "text": data.decode("utf-8", errors="replace")}

    def review(self, adw_id: str, archived: bool) -> dict:
        _id(adw_id)
        con = sqlite3.connect(self.db, timeout=5)
        try:
            con.execute("update sessions set archived=? where adw_id=?", (int(archived), adw_id))
            con.commit()
        finally:
            con.close()
        return {"adw_id": adw_id, "archived": archived}

    def git_log(self) -> list[dict]:
        try:
            out = subprocess.run(
                ["git", "log", "-n", "40", "--date=iso-strict",
                 "--pretty=format:%h%x1f%ad%x1f%an%x1f%s", "--shortstat"],
                cwd=self.root, capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        rows, cur = [], None
        for line in out.splitlines():
            if "\x1f" in line:
                h, d, a, s = line.split("\x1f", 3)
                cur = {"hash": h, "date": d, "author": a, "subject": s, "stat": ""}
                rows.append(cur)
            elif line.strip() and cur:
                cur["stat"] = line.strip()
        return rows

    # ── decisions: the human-near-the-loop inbox ─────────────────────────
    def decisions(self) -> dict:
        cols = "id, adw_id, question, context, status, note, answered_by, created_at, answered_at"
        return {"pending": self.q(f"select {cols} from decisions where status='pending' order by created_at"),
                "recent": self.q(f"select {cols} from decisions where status!='pending' "
                                 "order by answered_at desc limit 15")}

    def decide(self, decision_id: str, answer: str, note: str) -> dict:
        _id(decision_id)
        if answer not in ("approved", "rejected"):
            raise ValueError("answer must be approved or rejected")
        con = sqlite3.connect(self.db, timeout=5)
        try:
            cur = con.execute(
                "update decisions set status=?, answer=?, note=?, answered_by='ui', answered_at=? "
                "where id=? and status='pending'",
                (answer, answer, note[:500], time.strftime("%Y-%m-%dT%H:%M:%S"), decision_id))
            con.commit()
        finally:
            con.close()
        if cur.rowcount != 1:
            raise ValueError("that decision is not pending (already answered, or unknown id)")
        return {"id": decision_id, "status": answer}

    # ── catalog of specialized factories and factory features ────────────
    def catalog(self) -> dict:
        def has(adw: str) -> bool:
            return (self.adws / f"{adw}.py").is_file()
        specials = []
        for name, meta in MF.overlays().items():
            specials.append({**meta, "installed": has(meta.get("adw", ""))})
        features = [
            {"name": "decisions", "title": "Humano cerca del bucle",
             "description": "Una cadena puede detenerse y preguntarte antes de un paso crítico. Respondes desde la vista Decisiones, el panel de Claude Code o la terminal.",
             "installed": (self.adws / "decide.py").is_file(),
             "how": "uv run adws/decide.py list | approve <id> | reject <id>"},
            {"name": "owner", "title": "Agente dueño de la fábrica",
             "description": "Lee cómo fueron los últimos runs (fallos, gates, rechazos) y propone cambios pequeños a los prompts como un parche. No cambia nada: tú apruebas y el código aplica.",
             "installed": has("adw_owner_review"), "adw": "adw_owner_review",
             "prompt_example": "the builder keeps forgetting to add tests"},
        ]
        return {"specials": specials, "features": features, "skill": str(SKILL),
                "cli": {"install": f'uv run "{SKILL}/scripts/install.py" --with crud,rag,hotfix',
                        "upgrade": f'uv run "{SKILL}/scripts/metafactory.py" upgrade .',
                        "spin": f'uv run "{SKILL}/scripts/metafactory.py" spin crud,rag,hotfix ~/mi-fabrica'}}

    def changelog(self) -> list[dict]:
        p = self.data / "changelog" / "CHANGELOG.jsonl"
        rows = []
        if p.exists():
            for line in p.read_text().splitlines():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return rows[-100:][::-1]

    # ── metafactory ──────────────────────────────────────────────────────
    def meta(self) -> dict:
        reg = MF.load_registry()["factories"]
        return {"templates": MF.list_templates(), "overlays": MF.factory_overlays(self.root),
                "drift": MF.drift(self.root) if self.installed() else [],
                "factories": [{**f, "exists": Path(f["path"]).is_dir()} for f in reg],
                "log": MF.read_log(30), "skill": str(SKILL),
                "spin_cmd": f'uv run "{SKILL}/scripts/metafactory.py" spin crud,rag,hotfix ~/mi-fabrica'}

    def meta_diff(self, rel: str) -> dict:
        return {"path": rel, "diff": MF.diff_text(self.root, rel)}

    def meta_backport(self, paths: list[str], reason: str) -> list[dict]:
        if not reason.strip():
            raise ValueError("a backport needs a reason: it is written to the template changelog")
        return MF.backport(self.root, [str(p) for p in paths], reason.strip()[:300], True)

    def meta_upgrade(self) -> dict:
        return MF.upgrade(self.root)

    # ── launching / stopping ─────────────────────────────────────────────
    def launch(self, adw: str, prompt: str, config: str, adw_id: str | None, source: str) -> dict:
        names = {a["name"] for a in self.list_adws()}
        if adw not in names:
            raise ValueError(f"unknown ADW: {adw}")
        if not prompt.strip():
            raise ValueError("empty prompt")
        cmd = ["uv", "run", f"adws/{adw}.py", prompt]
        if config:
            cmd += ["--config", f"adws/adw_sssf_config/{self.config_path(config).name}"]
        if adw_id:
            cmd += ["--adw-id", _id(adw_id)]
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        log = self.runs_dir / f"{stamp}-{adw}.log"
        with log.open("w") as fh:
            fh.write(f"$ {' '.join(cmd[:3])} <prompt> {' '.join(cmd[4:])}\n# source: {source}\n")
        out = log.open("a")
        proc = subprocess.Popen(cmd, cwd=self.root, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        with self.lock:
            self.children[log.name] = proc
        return {"log": log.name, "pid": proc.pid, "adw": adw, "config": config}

    def runlog(self, name: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.log", name):
            raise ValueError("bad log name")
        p = self.runs_dir / name
        if not p.is_file():
            raise ValueError("no such log")
        proc = self.children.get(name)
        m = re.search(r"adw[_ -]?id\W+([A-Za-z0-9_-]{6,})", p.read_text(errors="replace"), re.I)
        return {"text": p.read_text(errors="replace")[-6000:],
                "running": bool(proc and proc.poll() is None),
                "returncode": proc.poll() if proc else None,
                "adw_id": m.group(1) if m else None}

    def stop(self, adw_id: str) -> dict:
        _id(adw_id)
        rows = self.q("select kind,pid,command from processes where adw_id=? and ended_at is null "
                      "order by (kind='adw')", (adw_id,))
        killed = []
        for r in rows:  # children first, workflow last
            pid = r["pid"]
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if "adw_" not in cmdline and "claude" not in cmdline and "pi" not in cmdline.split():
                continue  # recycled pid: not ours
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except OSError:
                pass
        return {"signalled": killed}

    # ── cron prompts (only while this server runs) ───────────────────────
    def crons(self) -> list[dict]:
        try:
            return json.loads(self.crons_path.read_text())
        except (OSError, json.JSONDecodeError):
            return []

    def save_crons(self, crons: list[dict]) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        self.crons_path.write_text(json.dumps(crons, indent=2))

    def cron_edit(self, body: dict) -> list[dict]:
        crons = self.crons()
        op = body.get("op")
        if op == "add":
            every = max(5, int(body.get("every_min", 60)))
            if body.get("adw") not in {a["name"] for a in self.list_adws()}:
                raise ValueError("unknown ADW")
            crons.append({"id": f"c{int(time.time())}", "name": str(body.get("name", "cron"))[:60],
                          "every_min": every, "adw": body["adw"], "prompt": str(body.get("prompt", "")),
                          "config": body.get("config", ""), "enabled": False, "last_run": 0})
        else:
            cid = body.get("id")
            hit = next((c for c in crons if c["id"] == cid), None)
            if not hit:
                raise ValueError("unknown cron")
            if op == "toggle":
                hit["enabled"] = bool(body.get("enabled"))
                if hit["enabled"]:
                    hit["last_run"] = time.time()  # first fire after one full interval
            elif op == "delete":
                crons.remove(hit)
            else:
                raise ValueError("bad op")
        self.save_crons(crons)
        return crons

    def cron_loop(self) -> None:
        while True:
            time.sleep(20)
            try:
                crons = self.crons()
                dirty = False
                for c in crons:
                    if not c.get("enabled"):
                        continue
                    prev = self.children.get(c.get("last_log", ""))
                    if prev and prev.poll() is None:
                        continue  # never overlap with its own previous run
                    if time.time() - c.get("last_run", 0) >= c["every_min"] * 60:
                        res = self.launch(c["adw"], c["prompt"], c.get("config", ""), None, f"cron:{c['name']}")
                        c["last_run"], c["last_log"] = time.time(), res["log"]
                        dirty = True
                if dirty:
                    self.save_crons(crons)
            except Exception as exc:  # a bad cron must not kill the loop
                print("cron error:", exc)


def _id(value: str) -> str:
    if not ID_RE.match(value or ""):
        raise ValueError("bad id")
    return value


def _scalar(v: str):
    v = v.strip()
    v = re.sub(r"\s+#.*$", "", v).strip()
    if v in ("[]", ""):
        return [] if v == "[]" else ""
    return v.strip("\"'")


def _summarize(row: dict) -> str:
    try:
        p = json.loads(row.get("payload") or "{}")
    except json.JSONDecodeError:
        p = {}
    t, n = row["type"], row["name"] or ""
    if t == "tool_call":
        return f"{p.get('agent', '')}: {n}"[:160]
    if t == "agent_start":
        return f"{n} arranca ({p.get('model', '?')}, {p.get('thinking', '?')})"
    if t == "agent_end":
        return f"{n} termina, contexto {p.get('context_tokens', '?')}/{p.get('context_window', '?')}"
    if t.startswith("gate"):
        return f"{n}: {'FALLA' if t == 'gate_fail' else 'ok'}"
    return f"{n} {p.get('error', '') or ''}".strip()[:160]


FACTORY: Factory
PORT = 4900


class Handler(BaseHTTPRequestHandler):
    server_version = "sssf-ui"

    def log_message(self, *_):
        pass

    def _ok_origin(self) -> bool:
        allowed = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        if self.headers.get("Host") not in allowed:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.split("//", 1)[-1] in allowed

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self' 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, default=str).encode())

    def do_GET(self):
        if not self._ok_origin():
            return self._json({"error": "forbidden host"}, 403)
        url = urlparse(self.path)
        a = {k: v[0] for k, v in parse_qs(url.query).items()}
        f = FACTORY
        try:
            routes = {
                "/api/index": lambda: INDEX,
                "/api/overview": f.overview,
                "/api/session": lambda: f.session(a.get("id", "")),
                "/api/events": lambda: f.events(a.get("id", ""), int(a.get("after", 0))),
                "/api/event": lambda: f.event(int(a.get("rowid", 0))),
                "/api/files": lambda: f.files(a.get("id", "")),
                "/api/file": lambda: f.file(a.get("id", ""), a.get("path", "")),
                "/api/adws": f.list_adws,
                "/api/configs": f.list_configs,
                "/api/roster": lambda: f.roster(a.get("config", "")),
                "/api/crons": f.crons,
                "/api/git": f.git_log,
                "/api/runlog": lambda: f.runlog(a.get("name", "")),
                "/api/decisions": f.decisions,
                "/api/catalog": f.catalog,
                "/api/changelog": f.changelog,
                "/api/meta": f.meta,
                "/api/meta/diff": lambda: f.meta_diff(a.get("path", "")),
            }
            if url.path in ("/", "/index.html"):
                return self._send(200, (HERE / "index.html").read_bytes(), "text/html")
            if url.path in routes:
                return self._json(routes[url.path]())
            self._json({"error": "not found"}, 404)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._json({"error": str(exc)}, 400)

    def do_POST(self):
        if not self._ok_origin() or self.headers.get("X-SSSF-UI") != "1":
            return self._json({"error": "forbidden"}, 403)
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(min(n, 200_000)) or b"{}")
            f, path = FACTORY, urlparse(self.path).path
            if path == "/api/run":
                return self._json(f.launch(body.get("adw", ""), body.get("prompt", ""),
                                           body.get("config", ""), body.get("adw_id") or None, "ui"))
            if path == "/api/stop":
                return self._json(f.stop(body.get("adw_id", "")))
            if path == "/api/review":
                return self._json(f.review(body.get("adw_id", ""), bool(body.get("archived", True))))
            if path == "/api/roster":
                return self._json(f.set_roster(body.get("config", ""), body.get("agent", ""),
                                               body.get("key", ""), str(body.get("value", ""))))
            if path == "/api/crons":
                return self._json(f.cron_edit(body))
            if path == "/api/decide":
                return self._json(f.decide(body.get("id", ""), body.get("answer", ""), str(body.get("note", ""))))
            if path == "/api/meta/backport":
                return self._json(f.meta_backport(body.get("paths", []), str(body.get("reason", ""))))
            if path == "/api/meta/upgrade":
                return self._json(f.meta_upgrade())
            self._json({"error": "not found"}, 404)
        except (ValueError, KeyError, OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)


INDEX = {
    "note": "Every UI control is one of these calls (agent-access parity). POST needs header X-SSSF-UI: 1.",
    "GET": ["/api/overview", "/api/session?id=", "/api/events?id=&after=", "/api/event?rowid=",
            "/api/files?id=", "/api/file?id=&path=", "/api/adws", "/api/configs",
            "/api/roster?config=", "/api/crons", "/api/git", "/api/runlog?name=",
            "/api/decisions", "/api/catalog", "/api/changelog", "/api/meta", "/api/meta/diff?path="],
    "POST": {"/api/run": "{adw, prompt, config?, adw_id?}", "/api/stop": "{adw_id}",
             "/api/review": "{adw_id, archived}", "/api/roster": "{config, agent|__defaults__, key: model|thinking, value}",
             "/api/crons": "{op: add|toggle|delete, ...}",
             "/api/decide": "{id, answer: approved|rejected, note?}",
             "/api/meta/backport": "{paths: [...], reason}", "/api/meta/upgrade": "{}"},
}


def main() -> None:
    global FACTORY, PORT
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=".", help="repo root with adws/ (default: cwd)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("SSSF_UI_PORT", 4900)))
    args = ap.parse_args()
    PORT = args.port
    FACTORY = Factory(Path(args.project))
    if not FACTORY.installed():
        print(f"warning: no adws/ found in {FACTORY.root} — the UI will show an empty factory")
    threading.Thread(target=FACTORY.cron_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"SSSF Factory UI  http://127.0.0.1:{PORT}   project: {FACTORY.root}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
