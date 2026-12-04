"""The factory's append-only change log: who changed what, why, and who approved it.

One JSON object per line in `<data_dir>/changelog/CHANGELOG.jsonl`. Nothing here
edits or deletes a line. Decisions and diffs together are the audit trail.
"""

from __future__ import annotations

import json
from pathlib import Path

from .utils import ensure_dir, now_iso


def path_for(cfg) -> Path:
    return Path(cfg.defaults.data_dir) / "changelog" / "CHANGELOG.jsonl"


def append(cfg, kind: str, summary: str, adw_id: str = "", files: list[str] | None = None,
           approved_by: str = "", reason: str = "") -> dict:
    entry = {"ts": now_iso(), "kind": kind, "summary": summary, "adw_id": adw_id,
             "files": files or [], "approved_by": approved_by, "reason": reason}
    p = path_for(cfg)
    ensure_dir(p.parent)
    with p.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def read(data_dir: str | Path, limit: int = 100) -> list[dict]:
    p = Path(data_dir) / "changelog" / "CHANGELOG.jsonl"
    if not p.exists():
        return []
    rows = []
    for line in p.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:][::-1]
