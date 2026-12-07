"""The stdio command used for direct MCP calls (the oracle, and the API client)."""

from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SERVER_CMD = "treino mcp"


def _unquote(part: str) -> str:
    if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
        return part[1:-1]
    return part


def split_server_command(raw: str | None = None) -> list[str]:
    """Split ``TREINO_EVAL_SERVER_CMD`` with ``shlex``. Default is ``treino mcp``.

    On Windows, ``posix=False`` keeps backslashes, then wrapping quotes are removed
    so ``CreateProcess`` receives a real path.
    """
    text = (DEFAULT_SERVER_CMD if raw is None else raw).strip()
    parts = [_unquote(part) for part in shlex.split(text, posix=(os.name != "nt"))]
    if not parts or any(not part for part in parts):
        raise ValueError("TREINO_EVAL_SERVER_CMD is empty")
    return parts


def claude_binary() -> list[str]:
    """``TREINO_EVAL_CLAUDE_BIN``, or ``shutil.which('claude')``.

    On Windows that lookup returns ``claude.cmd``.
    """
    raw = os.environ.get("TREINO_EVAL_CLAUDE_BIN", "").strip()
    if raw:
        return split_command(raw)
    found = shutil.which("claude")
    if not found:
        raise SystemExit("claude was not found on PATH")
    return [found]


def server_argv() -> list[str]:
    """``TREINO_EVAL_SERVER_CMD``, or ``treino mcp`` when the variable is unset."""
    raw = os.environ.get("TREINO_EVAL_SERVER_CMD")
    if raw is None or not raw.strip():
        return split_server_command(None)
    return split_server_command(raw)


def server_parameters():
    """``StdioServerParameters`` for one direct MCP connection."""
    try:
        from mcp.client.stdio import StdioServerParameters
    except ImportError as error:
        raise SystemExit(
            'Live mode needs the mcp package: pip install -e ".[mcp,eval]"'
        ) from error

    command, *args = split_server_command(os.environ.get("TREINO_EVAL_SERVER_CMD"))
    cwd = str(ROOT) if command == "treino" else None
    return StdioServerParameters(command=command, args=args, cwd=cwd)


def split_command(raw: str | None = None) -> list[str]:
    """Split a Claude or server command. Empty input is refused."""
    if raw is None or not str(raw).strip():
        raise ValueError("command is empty")
    return split_server_command(raw)
