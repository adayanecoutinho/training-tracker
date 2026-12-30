"""Headless Claude Code client for one eval turn (subscription, not the API).

Flags below are the ones ``claude --help`` documents. The scenario turn allows
only the gateway's ``training_`` read tools the oracle listed (as
``mcp__treino__training_*`` names) plus the two built-in MCP resource tools, so
Bash, edit and web are not available. User settings, project settings, hooks and
CLAUDE.md are not loaded. ``--bare`` is not used: it refuses the subscription
login.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timezone

from .privacy import require_live_out
from .prompt import NEUTRAL_SYSTEM
from . import gateway
from .claude_bin import claude_binary
from .stream_json import parse_stream

RESOURCE_TOOLS = ",".join(gateway.RESOURCE_TOOLS)
_TOKEN = re.compile(r"[^A-Za-z0-9_-]")


class ClientError(RuntimeError):
    """The headless client did not return a scoreable answer."""


def _timeout() -> float:
    raw = os.environ.get("TREINO_EVAL_CLAUDE_TIMEOUT", "300").strip()
    try:
        return float(raw)
    except ValueError:
        return 300.0


def _isolation() -> list[str]:
    """No user/project/local settings, and no hooks. CLAUDE.md stays out."""
    return [
        "--setting-sources", "",
        "--settings", '{"disableAllHooks":true}',
    ]


def allowed_tools(tools) -> str:
    """Each listed read tool by its full Claude Code name, then the two resource tools.

    Names are listed one by one: no wildcard, so a tool the gateway might add
    later is not allowed by accident.
    """
    names = [f"mcp__{gateway.SERVER_NAME}__{name}" for name in gateway.allowed_tools(tools)]
    return ",".join([*names, *gateway.RESOURCE_TOOLS])


def build_claude_argv(question: str, mcp_config, binary: list[str], tools=gateway.READ_TOOLS) -> list[str]:
    """One non-interactive turn against the gateway in ``mcp_config``."""
    return [
        *binary,
        "-p", question,
        "--output-format", "stream-json",
        "--verbose",
        "--mcp-config", str(mcp_config),
        "--strict-mcp-config",
        "--allowedTools", allowed_tools(tools),
        "--append-system-prompt", NEUTRAL_SYSTEM,
        "--tools", RESOURCE_TOOLS,
        "--permission-prompts", "none",
        "--no-session-persistence",
        *_isolation(),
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
        *_isolation(),
    ]


def _token(value) -> str:
    cleaned = _TOKEN.sub("", str(value or ""))[:40]
    return cleaned or "-"


def _status(exit_code, subtype, is_error: bool) -> None:
    """Exit code, subtype and is_error. Never the model text."""
    code = "-" if exit_code is None else _token(exit_code)
    print(
        f"claude exit={code} subtype={_token(subtype)} is_error={'true' if is_error else 'false'}",
        file=sys.stderr,
    )


def _failed(subtype: str, exit_code) -> dict:
    _status(exit_code, subtype, True)
    return {
        "tool_calls": [],
        "resources_read": [],
        "resources_failed": [],
        "resource_texts": {},
        "views": [],
        "final_answer": "",
        "is_error": True,
        "subtype": subtype,
        "error": True,
    }


def child_env() -> dict[str, str]:
    """The parent environment without the eval client secret or any eval token variable.

    The headless client gets the gateway token only through ``mcp.json``.
    """
    return {
        key: value for key, value in os.environ.items()
        if not (key.upper().startswith("TREINO_EVAL_")
                and any(word in key.upper() for word in ("SECRET", "TOKEN")))
    }


def _run(argv: list[str], timeout: float | None = None) -> dict:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(require_live_out()),
            env=child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_timeout() if timeout is None else timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _failed("timeout", None)
    if completed.returncode != 0:
        subtype = "nonzero"
        try:
            parsed = parse_stream(completed.stdout or "")
            if parsed.get("subtype"):
                subtype = str(parsed["subtype"])
        except ValueError:
            subtype = "invalid_json"
        return _failed(subtype, completed.returncode)
    try:
        parsed = parse_stream(completed.stdout or "")
    except ValueError:
        return _failed("invalid_json", completed.returncode)
    if parsed.get("is_error"):
        return _failed(str(parsed.get("subtype") or "error"), completed.returncode)
    parsed["error"] = False
    return parsed


def run_scenario(scenario: dict, repetition: int, mcp_config, tools=gateway.READ_TOOLS) -> dict:
    """Ask Claude Code one scenario question and return a checker trace."""
    parsed = _run(build_claude_argv(scenario["question"].strip(), mcp_config, claude_binary(),
                                    tools))
    return {
        "scenario_id": scenario["id"],
        "repetition": repetition,
        "question": scenario["question"].strip(),
        "tool_calls": parsed["tool_calls"],
        "resources_read": parsed["resources_read"],
        "resources_failed": parsed.get("resources_failed") or [],
        # None when the client failed: an empty list would say that nothing failed.
        "resource_reads": parsed.get("resource_reads"),
        "resource_lists": parsed.get("resource_lists"),
        "resource_texts": parsed.get("resource_texts") or {},
        "views": parsed["views"],
        "final_answer": parsed["final_answer"],
        "model": "claude-code",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "live": True,
        "client": "claude-code",
        "error": bool(parsed.get("error")),
    }


class ClaudeCodeTextClient:
    """``complete(system, user)`` so ``LiveRestrictionJudge`` can swap clients."""

    def complete(self, system: str, user: str, timeout: float | None = None) -> str:
        parsed = _run(build_judge_argv(user, system, claude_binary()), timeout=timeout)
        if parsed.get("error"):
            raise ClientError("claude judge call failed")
        return parsed["final_answer"]
