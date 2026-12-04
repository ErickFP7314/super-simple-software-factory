#!/usr/bin/env -S uv run
# /// script
# dependencies = ["pydantic", "python-dotenv", "pyyaml", "rich"]
# ///
"""ADW Owner Review — the factory owner proposes prompt improvements; a human approves.

Usage:
    uv run adws/adw_owner_review.py "<optional focus>" [--config adws/adw_sssf_config/sssf.config.yaml] [--adw-id a1b2c3d4]

Phases: engineer(request) -> digest(code) -> owner(agent) -> approve(human) -> apply(code)

Agent proposes, code disposes, a human decides. The owner reads a digest of how
recent runs went and writes a proposal plus a patch. It cannot change the repo
(writes: []). A gate checks the patch stays inside the prompt folders and
applies cleanly. Then the run STOPS and asks you. Only on approval does code
apply the patch, append the changelog and commit exactly those files.

Answer the question with `uv run adws/decide.py approve <id>`, the Factory UI,
or the Claude Code panel.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from adw_modules import agents, changelog, decisions, factory_gates, gates, git_helper, session, utils
from adw_modules.data_types import AgentCall, OwnerOutput, PhaseParams

REQUIRED_AGENTS = ["owner"]
ALLOWED = ["adws/adw_data/prompt_engineering/", "adws/adw_data/factory_briefs/"]
DIGEST_RUNS = 15


def build_digest(run) -> str:
    """Plain facts from the trace. No opinions: the owner draws the conclusions."""
    q = run.tracer.conn
    lines = ["# Factory digest", "", f"Last {DIGEST_RUNS} runs (newest first):", ""]
    for adw_id, name, request, status in q.execute(
            "SELECT adw_id, adw_name, substr(request,1,100), status FROM sessions "
            "ORDER BY started_at DESC LIMIT ?", (DIGEST_RUNS,)):
        lines.append(f"- {adw_id} {name} [{status}] {request}")
    lines += ["", "## Failed phases"]
    rows = q.execute("SELECT adw_id, name, owner, substr(error,1,300) FROM phases WHERE status='fail' "
                     "AND error IS NOT NULL ORDER BY started_at DESC LIMIT 20").fetchall()
    lines += [f"- {a} / {n} ({o}): {e}" for a, n, o, e in rows] or ["- none"]
    lines += ["", "## Gate violations"]
    rows = q.execute("SELECT adw_id, gate, substr(violations_json,1,300) FROM gate_results WHERE passed=0 "
                     "ORDER BY created_at DESC LIMIT 20").fetchall()
    lines += [f"- {a} / {g}: {v}" for a, g, v in rows] or ["- none"]
    lines += ["", "## Human decisions that were not approvals"]
    rows = q.execute("SELECT adw_id, status, question, note FROM decisions WHERE status IN ('rejected','expired') "
                     "ORDER BY created_at DESC LIMIT 20").fetchall()
    lines += [f"- {a} [{s}] {qu} NOTE: {n or '(no note)'}" for a, s, qu, n in rows] or ["- none"]
    lines += ["", "## Prompt files you may propose edits to", ""]
    lines += [f"- {p}" for p in sorted(str(x) for x in Path("adws/adw_data/prompt_engineering").rglob("*.md"))]
    return "\n".join(lines) + "\n"


def main(prompt: str, config: str = "adws/adw_sssf_config/sssf.config.yaml", adw_id: str | None = None) -> int:
    cfg = agents.load_config(config)
    agents.validate(cfg, REQUIRED_AGENTS)
    run = session.ensure(cfg, adw_id)
    focus = prompt.strip() or "general review of how the factory has been performing"

    with run.phase(PhaseParams(name="request", kind="engineer", owner=run.engineer,
                               description="Capture what the owner should focus on")) as ph:
        ph.log(input=focus)

    with run.phase(PhaseParams(name="digest", kind="code", owner="digest",
                               description="Collect recent runs, failures and rejections into one file "
                                           "so the owner argues from evidence, not memory")) as ph:
        path = Path(run.context_handoff_dir) / "digest.md"
        path.write_text(build_digest(run))
        ph.log(digest=str(path))

    with run.phase(PhaseParams(name="propose", kind="agent", owner="owner", retries=2,
                               description="Propose small prompt edits as a patch the harness can check")) as ph:
        proposal = ph.call(AgentCall(output_type=OwnerOutput, prompt=focus,
                                     gates=[gates.artifacts_exist, factory_gates.patch_within(ALLOWED)]))

    if not proposal.target_files:
        changelog.append(cfg, "owner_review", "no change proposed: " + proposal.summary, run.adw_id)
        return run.finish(accepted=True)

    with run.phase(PhaseParams(name="approve", kind="engineer", owner=run.engineer,
                               description="A human decides whether the owner's patch is applied")) as ph:
        text = Path(proposal.proposal_path).read_text()[:6000] if Path(proposal.proposal_path).is_file() else ""
        answer = decisions.ask(run, ph, f"Apply the owner's patch to {', '.join(proposal.target_files)}?",
                               context=text)
    if not answer.approved:
        changelog.append(cfg, "owner_proposal_rejected", proposal.summary, run.adw_id,
                         proposal.target_files, reason=answer.reason)
        return run.finish(accepted=False, reason=answer.reason)

    with run.phase(PhaseParams(name="apply", kind="code", owner="git",
                               description="Apply the approved patch, log it, and commit only those files")) as ph:
        subprocess.run(["git", "apply", proposal.patch_path], check=True)
        files = proposal.target_files
        subprocess.run(["git", "add", "--", *files], check=True)
        subprocess.run(["git", "commit", "-m", f"sssf(owner {run.adw_id}): {proposal.summary}", "--", *files],
                       check=True, capture_output=True)
        changelog.append(cfg, "owner_patch_applied", proposal.summary, run.adw_id, files,
                         approved_by=run.engineer, reason=answer.note)
        ph.log(sha=git_helper.short_sha(), files=", ".join(files))

    return run.finish()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?", default="", help="optional focus, inline or a path to a file")
    parser.add_argument("--config", default="adws/adw_sssf_config/sssf.config.yaml")
    parser.add_argument("--adw-id", default=None, help="join or pin an existing session")
    args = parser.parse_args()
    sys.exit(main(utils.resolve_prompt(args.prompt) if args.prompt else "", args.config, args.adw_id))
