"""Human-near-the-loop gates: the run stops and asks, a person answers, it goes on.

`ask()` writes a pending row into the `decisions` table and waits. Anyone can
answer it from anywhere that can write the database: `adws/decide.py` (CLI),
the Factory UI, the Claude Code panel. The wait is bounded, and silence is
never consent: a timeout records `expired` and the caller gets a rejection.

Use it inside an `engineer` phase (the engineer lane is the human's lane):

    with run.phase(PhaseParams(name="approve", kind="engineer", owner=run.engineer,
                               description="Ask the human before anything is committed")) as ph:
        answer = decisions.ask(run, ph, "Commit these changes?", context=diff_stat)
    if not answer.approved:
        return run.finish(accepted=False, reason=answer.reason)

Environment:
  SSSF_DECISION_TIMEOUT_MIN   minutes to wait, default 60
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone

POLL_SECONDS = 2.0


def now_iso() -> str:   # same format as utils.now_iso, kept local so `decide.py` needs no dependencies
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Answer:
    status: str          # approved | rejected | expired
    note: str = ""
    decision_id: str = ""

    @property
    def approved(self) -> bool:
        return self.status == "approved"

    @property
    def reason(self) -> str:
        why = {"rejected": "the human rejected it", "expired": "nobody answered in time"}.get(
            self.status, self.status)
        return f"{why}{': ' + self.note if self.note else ''} ({self.decision_id})"


def _timeout_seconds() -> float:
    try:
        return float(os.environ.get("SSSF_DECISION_TIMEOUT_MIN", "60")) * 60
    except ValueError:
        return 3600.0


def ask(run, ph, question: str, context: str = "",
        options: tuple[str, ...] = ("approve", "reject"),
        timeout_seconds: float | None = None) -> Answer:
    """Record a pending decision, wait for it, return the answer."""
    conn = run.tracer.conn
    n = conn.execute("SELECT COUNT(*) FROM decisions WHERE adw_id=?", (run.adw_id,)).fetchone()[0] + 1
    decision_id = f"{run.adw_id}-d{n}"
    conn.execute(
        "INSERT INTO decisions (id, adw_id, phase_id, question, context, options_json, status, created_at)"
        " VALUES (?,?,?,?,?,?, 'pending', ?)",
        (decision_id, run.adw_id, ph.phase.phase_id, question, context[:8000],
         json.dumps(list(options)), now_iso()))
    ph.log(decision=decision_id, waiting_for="human", question=question)
    run.console.note(f"WAITING for a human: {question}\n"
                     f"    answer with:  uv run adws/decide.py approve {decision_id}   "
                     f"(or reject), or from the Factory UI / Claude panel")

    deadline = time.monotonic() + (timeout_seconds if timeout_seconds is not None else _timeout_seconds())
    reader = sqlite3.connect(run.tracer.db_path, timeout=5)   # own connection: sees other writers
    try:
        while True:
            row = reader.execute("SELECT status, note FROM decisions WHERE id=?", (decision_id,)).fetchone()
            if row and row[0] != "pending":
                ph.log(decision=decision_id, answered=row[0], note=row[1] or "")
                return Answer(row[0], row[1] or "", decision_id)
            if time.monotonic() >= deadline:
                conn.execute("UPDATE decisions SET status='expired', answered_by='timeout', answered_at=?"
                             " WHERE id=? AND status='pending'", (now_iso(), decision_id))
                ph.log(decision=decision_id, answered="expired")
                return Answer("expired", "", decision_id)
            time.sleep(POLL_SECONDS)
    finally:
        reader.close()


def answer(db_path: str, decision_id: str, status: str, note: str = "", by: str = "cli") -> bool:
    """Answer a pending decision. Returns False if it was not pending (already answered)."""
    if status not in ("approved", "rejected"):
        raise ValueError("status must be approved or rejected")
    con = sqlite3.connect(db_path, timeout=5)
    try:
        cur = con.execute(
            "UPDATE decisions SET status=?, answer=?, note=?, answered_by=?, answered_at=?"
            " WHERE id=? AND status='pending'",
            (status, status, note, by, now_iso(), decision_id))
        con.commit()
        return cur.rowcount == 1
    finally:
        con.close()
