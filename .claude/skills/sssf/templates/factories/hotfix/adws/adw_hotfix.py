#!/usr/bin/env -S uv run
# /// script
# dependencies = ["pydantic", "python-dotenv", "pyyaml", "rich"]
# ///
"""ADW Hotfix — a bug report in, a proven minimal fix out.

Usage:
    uv run adws/adw_hotfix.py "<the bug: what happens, what should happen>" [--config ...] [--adw-id ...]

Phases: engineer(request) -> repro(builder) -> red_check(code) -> fix(builder)
        -> green_check(code) -> review(reviewer) -> approve(human) -> commit(git)

The proof is mechanical, not a promise:
  1. The builder writes ONLY a failing test and names the command that runs it.
  2. Code runs that command. It must FAIL. A "reproduction" that passes before
     any fix reproduces nothing, and the run stops there.
  3. The builder fixes the bug. A gate checks the repro test was not edited.
  4. Code runs the command again. It must PASS.
  5. A reviewer rules on it, a human approves, then it is committed.

Rules the agents follow: adws/adw_data/factory_briefs/hotfix.md. The test
command is parsed and run by code with no shell and a 300 s timeout.
"""

import argparse
import sys
from pathlib import Path

from adw_modules import agents, changelog, decisions, factory_gates, gates, git_helper, session, utils
from adw_modules.data_types import AgentCall, BuildOutput, PhaseParams, ReproOutput, ReviewOutput

REQUIRED_AGENTS = ["builder", "reviewer"]
MAX_REPRO, MAX_FIX = 2, 2
BRIEF = Path("adws/adw_data/factory_briefs/hotfix.md")


def main(prompt: str, config: str = "adws/adw_sssf_config/sssf.config.yaml", adw_id: str | None = None) -> int:
    cfg = agents.load_config(config)
    agents.validate(cfg, REQUIRED_AGENTS)
    run = session.ensure(cfg, adw_id)
    brief = BRIEF.read_text() if BRIEF.is_file() else ""
    task = f"{brief}\n\n## Bug report\n\n{prompt}"

    with run.phase(PhaseParams(name="request", kind="engineer", owner=run.engineer,
                               description="Capture the bug report")) as ph:
        ph.log(input=prompt)

    repro, red = None, False
    for i in range(1, MAX_REPRO + 1):
        with run.phase(PhaseParams(name=f"repro_{i}", kind="agent", owner="builder", retries=1,
                                   description="Write ONLY a failing test that reproduces the bug, "
                                               "and name the command that runs it")) as ph:
            repro = ph.call(AgentCall(output_type=ReproOutput, prompt=task,
                                      gates=[gates.diff_matches_claims, factory_gates.has_test_command]))
        with run.phase(PhaseParams(name=f"red_check_{i}", kind="code", owner="quality",
                                   description="Run the repro command: it must FAIL before any fix, "
                                               "or it proves nothing")) as ph:
            code, out = factory_gates.run_command(repro.test_command)
            red = code != 0
            ph.log(command=repro.test_command, exit=code, red=red)
        if red:
            break
        task += (f"\n\n## Correction\n\nYour test passed before any fix (exit 0), so it does not reproduce "
                 f"the bug. Make it fail for the reason in the report.")
    if not red:
        return run.finish(accepted=False, reason="the reproduction test never failed: it does not reproduce the bug")

    protect = factory_gates.files_unchanged(repro.changed_files)
    previous, green = repro, False
    for i in range(1, MAX_FIX + 1):
        with run.phase(PhaseParams(name=f"fix_{i}", kind="agent", owner="builder", retries=1,
                                   description="Make the smallest change that turns the repro test green, "
                                               "without editing the test")) as ph:
            previous = ph.call(AgentCall(output_type=BuildOutput, prompt=task, previous=previous,
                                         gates=[gates.diff_matches_claims, protect]))
        with run.phase(PhaseParams(name=f"green_check_{i}", kind="code", owner="quality",
                                   description="Run the repro command again: it must PASS now")) as ph:
            code, out = factory_gates.run_command(repro.test_command)
            green = code == 0
            ph.log(command=repro.test_command, exit=code, green=green)
        if green:
            break
        previous = factory_gates.as_verify(False, "repro test", [f"`{repro.test_command}` exited {code}\n{out}"])
    if not green:
        return run.finish(accepted=False, reason=f"the repro test still fails after {MAX_FIX} fix attempt(s)")

    with run.phase(PhaseParams(name="review", kind="agent", owner="reviewer", retries=1,
                               description="Rule on whether the fix is minimal and addresses the reported bug")) as ph:
        review = ph.call(AgentCall(output_type=ReviewOutput, prompt=task, previous=previous,
                                   gates=[gates.artifacts_exist, gates.verdict_consistent]))
    if not review.approved:
        return run.finish(accepted=False, reason="the reviewer did not approve: " + "; ".join(review.blocking))

    with run.phase(PhaseParams(name="approve", kind="engineer", owner=run.engineer,
                               description="A human confirms the fix before it is committed")) as ph:
        answer = decisions.ask(run, ph, "Commit this hotfix?",
                               context=f"{previous.summary}\n\nrepro: {repro.test_command}\n\n{git_helper.diff_stat('HEAD')}")
    if not answer.approved:
        return run.finish(accepted=False, reason=answer.reason)

    with run.phase(PhaseParams(name="commit", kind="code", owner="git",
                               description="Land the approved fix and its repro test together")) as ph:
        message = previous.commit_message or f"sssf({run.adw_id}): hotfix"
        sha = git_helper.commit_all(message)
        changelog.append(cfg, "hotfix", previous.summary, run.adw_id,
                         sorted(set(repro.changed_files + previous.changed_files)),
                         approved_by=run.engineer, reason=answer.note)
        ph.log(sha=sha, message=message)

    return run.finish()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", help="inline text or a path to a prompt file")
    parser.add_argument("--config", default="adws/adw_sssf_config/sssf.config.yaml")
    parser.add_argument("--adw-id", default=None, help="join or pin an existing session")
    args = parser.parse_args()
    sys.exit(main(utils.resolve_prompt(args.prompt), args.config, args.adw_id))
