"""Claude Code interface — runs `claude -p --output-format stream-json`.

Same contract as agent_pi.run(): one non-interactive turn in, a PiResult out,
every tool call forwarded to `on_event` WHILE the agent works. Claude Code's
stream is translated into the pi event shapes that agent_pi.ToolCallTracker
already understands, so agents.py, the tracer and the visualizer need no
knowledge of which coding agent produced a run.

It rides the engineer's own `claude` login (subscription or API key), exactly
like typing `claude` in a terminal. Nothing here reads or stores credentials.

Differences from pi worth knowing:
- Sessions: `--session-id` only CREATES (reusing one errors), `--resume`
  continues. A marker file in `session_dir` records which ids exist, so
  "run" and "continue" stay the same call for the caller.
- Models: `sonnet`, `opus`, `haiku` or a full `claude-*` id. No provider prefix.
- Cost: `total_cost_usd` is list-price arithmetic. On a subscription it is
  not what you are billed, only a consistent yardstick across runs.
- Permissions: headless mode cannot ask, so each agent is granted exactly the
  tools its `tools:` list names (`--tools` + `--allowedTools`). What it may
  CHANGE in the repo is still enforced afterwards by permissions.py.

Environment knobs (all optional):
  CLAUDE_CODE_PATH            claude binary, default `claude`
  SSSF_CC_PERMISSION_MODE     default `acceptEdits`
  SSSF_CC_SETTING_SOURCES     e.g. `project,local` to keep your personal
                              hooks/plugins/CLAUDE.md out of agent runs
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Callable, Optional

from .data_types import PiRequest, PiResult, UsageBreakdown
from .utils import operator_env

CLAUDE_PATH = os.environ.get("CLAUDE_CODE_PATH", "claude")
PERMISSION_MODE = os.environ.get("SSSF_CC_PERMISSION_MODE", "acceptEdits")
SETTING_SOURCES = os.environ.get("SSSF_CC_SETTING_SOURCES", "")

MODEL_ALIASES = {"opus", "sonnet", "haiku", "fable"}

# SSSF `thinking` levels -> claude --effort levels. `off`/`minimal` have no
# Claude equivalent, so they floor at `low`.
EFFORT = {"off": "low", "minimal": "low", "low": "low", "medium": "medium",
          "high": "high", "xhigh": "xhigh", "max": "max"}

# SSSF tool names (pi vocabulary) -> Claude Code tool names.
TOOL_MAP = {"read": "Read", "bash": "Bash", "edit": "Edit", "write": "Write",
            "grep": "Grep", "find": "Glob", "ls": "Glob"}
# The pi `subagents.ts` extension has no file to load here; Claude's own
# subagent tool is the equivalent capability.
SUBAGENT_TOOLS = {"subagent_create", "subagent_continue", "subagent_list",
                  "subagent_remove"}
SUBAGENT_TOOL = "Task"


# ── config-time checks ───────────────────────────────────────────────────────

def resolve_model(pattern: str) -> str:
    """Accept `sonnet`/`opus`/`haiku` or a `claude-*` id; reject anything else
    now, so a pi-style `provider/model` never reaches a spawn."""
    if pattern in MODEL_ALIASES or pattern.startswith("claude-"):
        return pattern
    raise ValueError(
        f"model {pattern!r} is not a Claude Code model — use sonnet, opus, haiku "
        f"or a full claude-* id (no provider prefix). Set `model:` on this agent: "
        f"the roster default is a pi model.")


def available() -> Optional[str]:
    """None when the claude binary is usable, else the reason it is not."""
    if shutil.which(CLAUDE_PATH):
        return None
    return (f"claude binary {CLAUDE_PATH!r} not found on PATH — install Claude Code "
            f"or set CLAUDE_CODE_PATH in .env")


def map_tools(tools: Optional[list[str]]) -> list[str]:
    """Translate an SSSF tool allowlist; unknown names pass through untouched
    so Claude-native names (WebFetch, mcp__*) can be listed directly."""
    mapped: list[str] = []
    for name in tools or []:
        target = (SUBAGENT_TOOL if name in SUBAGENT_TOOLS
                  else TOOL_MAP.get(name, name))
        if target not in mapped:
            mapped.append(target)
    return mapped


# ── session handling ─────────────────────────────────────────────────────────

def _claude_session(request: PiRequest) -> tuple[str, Path]:
    """SSSF ids are free-form; Claude demands a UUID. uuid5 keeps the mapping
    stable, so the same SSSF session id always reaches the same conversation."""
    sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"sssf:{request.session_id}"))
    return sid, Path(request.session_dir) / f"{sid}.started"


# ── stream translation ───────────────────────────────────────────────────────

def _blocks(message: dict) -> list[dict]:
    content = message.get("content", [])
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _tool_result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content
                       if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _translate(event: dict, names: dict[str, dict]) -> list[dict]:
    """Claude stream event -> zero or more pi-shaped tool events."""
    etype = event.get("type")
    out: list[dict] = []
    if etype == "assistant":
        for block in _blocks(event.get("message", {})):
            if block.get("type") == "tool_use":
                call = {"toolCallId": block.get("id"), "toolName": block.get("name"),
                        "args": block.get("input") or {}}
                names[str(block.get("id"))] = call
                out.append({"type": "tool_execution_start", **call})
    elif etype == "user":
        for block in _blocks(event.get("message", {})):
            if block.get("type") != "tool_result":
                continue
            call = names.pop(str(block.get("tool_use_id")), {})
            out.append({"type": "tool_execution_end",
                        "toolCallId": block.get("tool_use_id"),
                        "toolName": call.get("toolName"),
                        "args": call.get("args", {}),
                        "isError": bool(block.get("is_error")),
                        "result": {"content": [{"type": "text",
                                                "text": _tool_result_text(block.get("content"))}]}})
    return out


def _fold_result(result: PiResult, event: dict) -> None:
    """Fill usage, cost and window from the terminal `result` event."""
    usage = event.get("usage") or {}
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    cost = float(event.get("total_cost_usd") or 0.0)
    total = inp + out + cache_read + cache_write
    result.usage = UsageBreakdown(
        input_tokens=inp, output_tokens=out,
        cache_read_tokens=cache_read, cache_write_tokens=cache_write,
        reasoning_tokens=int((usage.get("output_tokens_details") or {})
                             .get("thinking_tokens") or 0),
        total_tokens=total, total_cost=cost)
    result.tokens = total
    result.cost = cost
    windows = [int(m.get("contextWindow") or 0)
               for m in (event.get("modelUsage") or {}).values()
               if isinstance(m, dict)]
    result.context_window = max(windows, default=0)


# ── run ──────────────────────────────────────────────────────────────────────

def run(request: PiRequest, on_event: Optional[Callable[[dict], None]] = None,
        on_spawn: Optional[Callable[[int], None]] = None,
        on_exit: Optional[Callable[[int], None]] = None) -> PiResult:
    """Run one non-interactive Claude Code turn (create or continue)."""
    problem = available()
    if problem:
        raise RuntimeError(problem)
    model = resolve_model(request.model)
    session_id, marker = _claude_session(request)
    marker.parent.mkdir(parents=True, exist_ok=True)
    resuming = marker.exists()

    prompt_file = marker.parent / "system_prompt.md"
    prompt_file.write_text(request.system_prompt)

    cmd = [CLAUDE_PATH, "-p", "--output-format", "stream-json", "--verbose",
           "--model", model,
           "--effort", EFFORT.get(request.thinking, "medium"),
           "--resume" if resuming else "--session-id", session_id,
           "--permission-mode", PERMISSION_MODE,
           "--append-system-prompt-file", str(prompt_file)]
    if SETTING_SOURCES:
        cmd += ["--setting-sources", SETTING_SOURCES]
    tools = map_tools(request.tools)
    if tools:
        cmd += ["--tools", ",".join(tools), "--allowedTools", ",".join(tools)]
    # Harness extensions are pi files; claude has no `-e`. Ignored on purpose.

    raw_path = Path(request.raw_output_path)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path = raw_path.with_suffix(".stderr.log")

    result = PiResult(session_id=request.session_id)
    names: dict[str, dict] = {}
    final: dict = {}
    # Prompt goes over stdin, not argv: no length ceiling, and a closed stdin
    # is what stops claude waiting for piped input that never comes.
    with stderr_path.open("a") as err:
        process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=err, text=True, bufsize=1,
                                   cwd=request.cwd, env=operator_env())
        if on_spawn:
            on_spawn(process.pid)
        try:
            assert process.stdin is not None
            process.stdin.write(request.prompt)
            process.stdin.close()
        except BrokenPipeError:
            pass
        with raw_path.open("a") as raw:
            assert process.stdout is not None
            for line in process.stdout:
                raw.write(line)
                raw.flush()                  # events land on disk as they happen
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                etype = event.get("type")
                if etype == "system" and event.get("subtype") == "init":
                    marker.write_text(session_id)   # the conversation now exists
                elif etype == "assistant" and not event.get("parent_tool_use_id"):
                    message = event.get("message", {})
                    text = "".join(b.get("text", "") for b in _blocks(message)
                                   if b.get("type") == "text")
                    if text:
                        result.text = text            # last top-level text wins
                    usage = message.get("usage") or {}
                    turn = sum(int(usage.get(k) or 0) for k in
                               ("input_tokens", "output_tokens",
                                "cache_read_input_tokens",
                                "cache_creation_input_tokens"))
                    if turn:
                        result.context_tokens = turn  # occupancy = last turn
                elif etype == "result":
                    final = event
                if on_event:
                    for translated in _translate(event, names):
                        on_event(translated)

    result.returncode = process.wait()
    if on_exit:
        on_exit(process.pid)
    if final:
        _fold_result(result, final)
        if isinstance(final.get("result"), str) and final["result"]:
            result.text = final["result"]
    if not result.text and (result.returncode != 0 or final.get("is_error")):
        tail = stderr_path.read_text()[-800:].strip() if stderr_path.exists() else ""
        reason = final.get("result") or final.get("subtype") or tail
        raise RuntimeError(f"claude exited {result.returncode}: {reason}")
    return result
