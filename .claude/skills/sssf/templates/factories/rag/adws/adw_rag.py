#!/usr/bin/env -S uv run
# /// script
# dependencies = ["pydantic", "python-dotenv", "pyyaml", "rich"]
# ///
"""ADW RAG — a retrieval pipeline that has to prove it retrieves.

Usage:
    uv run adws/adw_rag.py "<what to index and what questions it must answer>" [--min-hit 0.7] [--k 3] [--config ...] [--adw-id ...]

Phases: engineer(request) -> builder -> eval(code) [-> fix(builder) -> eval ... bounded]
        -> approve(human) -> commit(git)

The builder creates the pipeline AND an eval set (at least 5 questions, each
with the source it must come from) AND a `query_command`. Code then asks every
question and measures hit@k. The run is accepted only when the hit rate reaches
`--min-hit`. A RAG that "looks right" in one demo query fails here.

`query_command "<question>"` must print one line of JSON: a list of source ids
in rank order. It is run by code with no shell. Rules for the agent:
adws/adw_data/factory_briefs/rag.md.
"""

import argparse
import sys
from pathlib import Path

from adw_modules import agents, changelog, decisions, factory_gates, gates, git_helper, session, utils
from adw_modules.data_types import AgentCall, PhaseParams, RagOutput

REQUIRED_AGENTS = ["builder"]
MAX_FIX_LOOPS = 2
BRIEF = Path("adws/adw_data/factory_briefs/rag.md")


def main(prompt: str, config: str = "adws/adw_sssf_config/sssf.config.yaml", adw_id: str | None = None,
         min_hit: float = 0.7, k: int = 3) -> int:
    cfg = agents.load_config(config)
    agents.validate(cfg, REQUIRED_AGENTS)
    run = session.ensure(cfg, adw_id)
    brief = BRIEF.read_text() if BRIEF.is_file() else ""
    task = f"{brief}\n\n## Request\n\n{prompt}\n\nThe pipeline must reach hit@{k} >= {min_hit}."

    with run.phase(PhaseParams(name="request", kind="engineer", owner=run.engineer,
                               description="Capture what to index and what it must answer")) as ph:
        ph.log(input=prompt, k=k, min_hit=min_hit)

    with run.phase(PhaseParams(name="build", kind="agent", owner="builder", retries=1,
                               description="Build the pipeline, the eval set and the query command")) as ph:
        built = ph.call(AgentCall(output_type=RagOutput, prompt=task,
                                  gates=[gates.diff_matches_claims, factory_gates.rag_declared]))

    result = None
    for i in range(1, MAX_FIX_LOOPS + 1):
        with run.phase(PhaseParams(name=f"eval_{i}", kind="code", owner="quality",
                                   description=f"Ask every eval question and measure hit@{k}; the run needs >= {min_hit}")) as ph:
            result = factory_gates.rag_evaluate(built.query_command, built.eval_path, k, min_hit)
            ph.log(summary=result.summary, passed=result.passed)
        if result.passed:
            break
        with run.phase(PhaseParams(name=f"fix_{i}", kind="agent", owner="builder", retries=1,
                                   description="Improve retrieval using the exact misses the eval reported")) as ph:
            built = ph.call(AgentCall(output_type=RagOutput, prompt=task, previous=result,
                                      gates=[gates.diff_matches_claims, factory_gates.rag_declared]))
    if not (result and result.passed):
        return run.finish(accepted=False, reason=(result.summary if result else "no eval ran"))

    with run.phase(PhaseParams(name="approve", kind="engineer", owner=run.engineer,
                               description="A human confirms the pipeline and its measured quality before commit")) as ph:
        answer = decisions.ask(run, ph, "Commit this RAG pipeline?",
                               context=f"{result.summary}\n\n{git_helper.diff_stat('HEAD')}")
    if not answer.approved:
        return run.finish(accepted=False, reason=answer.reason)

    with run.phase(PhaseParams(name="commit", kind="code", owner="git",
                               description="Land the approved pipeline together with its eval set")) as ph:
        message = built.commit_message or f"sssf({run.adw_id}): rag pipeline"
        sha = git_helper.commit_all(message)
        changelog.append(cfg, "rag_pipeline", result.summary, run.adw_id, built.changed_files,
                         approved_by=run.engineer, reason=answer.note)
        ph.log(sha=sha, message=message)

    return run.finish()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", help="inline text or a path to a prompt file")
    parser.add_argument("--config", default="adws/adw_sssf_config/sssf.config.yaml")
    parser.add_argument("--adw-id", default=None, help="join or pin an existing session")
    parser.add_argument("--min-hit", type=float, default=0.7, help="minimum hit@k to accept (default 0.7)")
    parser.add_argument("--k", type=int, default=3, help="how many top results count (default 3)")
    args = parser.parse_args()
    sys.exit(main(utils.resolve_prompt(args.prompt), args.config, args.adw_id, args.min_hit, args.k))
