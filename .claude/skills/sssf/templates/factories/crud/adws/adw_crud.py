#!/usr/bin/env -S uv run
# /// script
# dependencies = ["pydantic", "python-dotenv", "pyyaml", "rich"]
# ///
"""ADW CRUD — entities in, a complete create/read/update/delete/list slice out.

Usage:
    uv run adws/adw_crud.py "<entities and fields, or path/to/prompt.md>" [--config ...] [--adw-id ...]

Phases: engineer(request) -> planner -> builder -> test loop (code) -> approve(human) -> commit(git)

What makes this a CRUD factory and not a generic build chain:
  - the planner must write `crud_manifest.json` (every entity, all five
    operations, the files that implement them, a tests file). A gate refuses
    a plan that skips an operation or declares no tests.
  - after the build, a second gate checks that every file the manifest
    promised exists.
  - nothing is committed until a human approves.

The rules the agents follow live in adws/adw_data/factory_briefs/crud.md. Edit
that file to match your stack; the owner agent may propose edits to it too.
Test phases run adw_modules/quality.py: wire its commands first, or the suite
"passes" without running anything.
"""

import argparse
import sys
from pathlib import Path

from adw_modules import agents, changelog, decisions, factory_gates, gates, git_helper, quality, session, utils
from adw_modules.data_types import AgentCall, BuildOutput, PhaseParams, PlanOutput

REQUIRED_AGENTS = ["planner", "builder"]
MAX_FIX_LOOPS = 2
BRIEF = Path("adws/adw_data/factory_briefs/crud.md")


def main(prompt: str, config: str = "adws/adw_sssf_config/sssf.config.yaml", adw_id: str | None = None) -> int:
    cfg = agents.load_config(config)
    agents.validate(cfg, REQUIRED_AGENTS)
    run = session.ensure(cfg, adw_id)
    brief = BRIEF.read_text() if BRIEF.is_file() else ""
    task = f"{brief}\n\n## Request\n\n{prompt}"

    with run.phase(PhaseParams(name="request", kind="engineer", owner=run.engineer,
                               description="Capture the entities to build")) as ph:
        ph.log(input=prompt)

    with run.phase(PhaseParams(name="plan", kind="agent", owner="planner", retries=2,
                               description="Plan the slice and write the manifest the gates check")) as ph:
        plan = ph.call(AgentCall(output_type=PlanOutput, prompt=task,
                                 gates=[gates.artifacts_exist, gates.files_non_empty, gates.json_parses,
                                        factory_gates.crud_manifest]))

    with run.phase(PhaseParams(name="build", kind="agent", owner="builder", retries=1,
                               description="Implement every entity and operation in the manifest")) as ph:
        previous = ph.call(AgentCall(output_type=BuildOutput, prompt=task, previous=plan,
                                     gates=[gates.diff_matches_claims, factory_gates.crud_files_exist]))

    test = None
    for i in range(1, MAX_FIX_LOOPS + 1):
        with run.phase(PhaseParams(name=f"test_{i}", kind="code", owner="quality",
                                   description="Run the suite: a known command, so code runs it")) as ph:
            test = quality.run_tests(run)
            ph.log(passed=test.passed, artifacts=", ".join(test.artifacts))
        if test.passed:
            break
        with run.phase(PhaseParams(name=f"fix_{i}", kind="agent", owner="builder", retries=1,
                                   description="Repair what the suite reported, from its verbatim output")) as ph:
            previous = ph.call(AgentCall(output_type=BuildOutput, prompt=task,
                                         previous=quality.as_envelope(test, "tests"),
                                         gates=[gates.diff_matches_claims, factory_gates.crud_files_exist]))
    if not (test and test.passed):
        return run.finish(accepted=False, reason=f"the suite still failed after {MAX_FIX_LOOPS} fix attempt(s)")

    with run.phase(PhaseParams(name="approve", kind="engineer", owner=run.engineer,
                               description="A human confirms the generated slice before it is committed")) as ph:
        answer = decisions.ask(run, ph, "Commit this CRUD slice?",
                               context=f"{previous.summary}\n\n{git_helper.diff_stat('HEAD')}")
    if not answer.approved:
        return run.finish(accepted=False, reason=answer.reason)

    with run.phase(PhaseParams(name="commit", kind="code", owner="git",
                               description="Land the approved slice with the builder's message")) as ph:
        message = previous.commit_message or f"sssf({run.adw_id}): crud slice"
        sha = git_helper.commit_all(message)
        changelog.append(cfg, "crud_slice", previous.summary, run.adw_id, previous.changed_files,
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
