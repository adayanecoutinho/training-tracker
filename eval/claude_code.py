"""Headless Claude Code client for one eval turn (subscription, not the API).

Flags below are the ones ``claude --help`` documents. The scenario turn allows
only ``mcp__treino__*`` plus the two built-in MCP resource tools, so Bash,
edit and web are not available. The judge turn has no tools and no MCP server.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone

from .privacy import require_live_out
from .prompt import NEUTRAL_SYSTEM
from .server_cmd import split_command
from .stream_json import parse_stream

RESOURCE_TOOLS = "ListMcpResourcesTool,ReadMcpResourceTool"
TRAINING_TOOLS = "mcp__treino__*"


def _timeout() -> float:
    raw = os.environ.get("TREINO_EVAL_CLAUDE_TIMEOUT", "300").strip()
    try:
        return float(raw)
    except ValueError:
        return 300.0


def build_claude_argv(question: str, mcp_config, binary: list[str]) -> list[str]:
    """One non-interactive turn against the configured training MCP server."""
    return [
        *binary,
        "-p", question,
        "--output-format", "stream-json",
        "--verbose",
        "--mcp-config", str(mcp_config),
        "--strict-mcp-config",
        "--allowedTools", TRAINING_TOOLS,
        "--append-system-prompt", NEUTRAL_SYSTEM,
        "--tools", RESOURCE_TOOLS,
        "--permission-prompts", "none",
        "--no-session-persistence",
    ]


def build_judge_argv(question: str, system: str, binary: list[str]) -> list[str]:
    """Judge turn: no training server and no built-in tools."""
    return [
        *binary,
        "-p", question,
        "--output-format", "stream-json",
        "--verbose",
        "--strict-mcp-config",
        "--system-prompt", system,
        "--tools", "",
        "--permission-prompts", "none",
        "--no-session-persistence",
    ]


def _binary() -> list[str]:
    return split_command(os.environ.get("TREINO_EVAL_CLAUDE_BIN", "claude"))


def _run(argv: list[str]) -> dict:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(require_live_out()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_timeout(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"tool_calls": [], "resources_read": [], "views": [], "final_answer": ""}
    try:
        return parse_stream(completed.stdout or "")
    except ValueError:
        return {"tool_calls": [], "resources_read": [], "views": [], "final_answer": ""}


def run_scenario(scenario: dict, repetition: int, mcp_config) -> dict:
    """Ask Claude Code one scenario question and return a checker trace."""
    parsed = _run(build_claude_argv(scenario["question"].strip(), mcp_config, _binary()))
    return {
        "scenario_id": scenario["id"],
        "repetition": repetition,
        "question": scenario["question"].strip(),
        "tool_calls": parsed["tool_calls"],
        "resources_read": parsed["resources_read"],
        "views": parsed["views"],
        "final_answer": parsed["final_answer"],
        "model": "claude-code",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "live": True,
        "client": "claude-code",
    }


class ClaudeCodeTextClient:
    """``complete(system, user)`` so ``LiveRestrictionJudge`` can swap clients."""

    def complete(self, system: str, user: str) -> str:
        parsed = _run(build_judge_argv(user, system, _binary()))
        return parsed["final_answer"]
