#!/usr/bin/env -S uv run
# /// script
# dependencies = []
# ///
"""Answer the questions a run is waiting on (human-near-the-loop gates).

Usage:
    uv run adws/decide.py list                      # pending decisions
    uv run adws/decide.py show <id>                 # full question and context
    uv run adws/decide.py approve <id> [--note ".."]
    uv run adws/decide.py reject  <id> [--note ".."]

The Factory UI and the Claude Code panel answer through the same table.
Silence is never consent: an unanswered decision expires and the run stops.
"""

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from adw_modules import decisions  # noqa: E402

DB = "adws/adw_data/sssf.db"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["list", "show", "approve", "reject"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--note", default="")
    ap.add_argument("--db", default=DB)
    args = ap.parse_args()
    if not Path(args.db).exists():
        print(f"no database at {args.db}: run this from the repo root of an installed factory")
        return 2
    con = sqlite3.connect(args.db, timeout=5)
    if args.action == "list":
        rows = con.execute("SELECT id, adw_id, question, created_at FROM decisions "
                           "WHERE status='pending' ORDER BY created_at").fetchall()
        for r in rows:
            print(f"{r[0]}  [{r[3]}]  {r[2]}")
        print(f"{len(rows)} pending" if rows else "nothing pending")
        return 0
    if not args.id:
        print("an <id> is required")
        return 2
    if args.action == "show":
        row = con.execute("SELECT id, status, question, context FROM decisions WHERE id=?", (args.id,)).fetchone()
        if not row:
            print("unknown decision")
            return 1
        print(f"{row[0]}  status={row[1]}\n\n{row[2]}\n\n{row[3]}")
        return 0
    status = "approved" if args.action == "approve" else "rejected"
    ok = decisions.answer(args.db, args.id, status, args.note, by="cli")
    print(f"{args.id}: {status}" if ok else f"{args.id}: not pending (already answered, or unknown id)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
