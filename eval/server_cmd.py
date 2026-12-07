"""The stdio command used for direct MCP calls (the oracle, and the API client)."""

from __future__ import annotations

import os
import re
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
    try:
        parts = [_unquote(part) for part in shlex.split(text, posix=(os.name != "nt"))]
    except ValueError as error:
        raise ValueError(
            "TREINO_EVAL_SERVER_CMD must not contain a quote inside a token"
        ) from error
    if not parts or any(not part for part in parts):
        raise ValueError("TREINO_EVAL_SERVER_CMD is empty")
    if any('"' in part or "'" in part for part in parts):
        raise ValueError("TREINO_EVAL_SERVER_CMD must not contain a quote inside a token")
    return parts


def _script_from_shim(text: str, directory: Path) -> Path | None:
    """The ``.js`` entry a npm ``claude.cmd`` would hand to node."""
    patterns = (
        r"%~dp0\\([^\"%\r\n]+\.js)",
        r"%~dp0/([^\"%\r\n]+\.js)",
        r'"([^"]+\.js)"',
        r"(?<![\w\"])([A-Za-z]:\\[^\"\r\n]+\.js)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        raw = match.group(1)
        candidate = (directory / raw) if pattern.startswith(r"%~dp0") else Path(raw)
        if candidate.is_file():
            return candidate
    return None


def _without_cmd_wrapper(path: Path) -> list[str]:
    """Run ``node`` plus the script. ``cmd.exe`` breaks multiline prompts and ``""``."""
    if path.suffix.lower() not in {".cmd", ".bat"}:
        return [str(path)]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    script = _script_from_shim(text, path.parent)
    node = shutil.which("node")
    if script is not None and node:
        return [node, str(script)]
    raise SystemExit(
        "claude resolved to a .cmd or .bat wrapper. cmd.exe cuts multiline prompts "
        "and breaks empty arguments. Set TREINO_EVAL_CLAUDE_BIN to claude.exe, "
        "or to node plus the Claude Code script."
    )


def claude_binary() -> list[str]:
    """``TREINO_EVAL_CLAUDE_BIN``, or ``shutil.which('claude')``.

    A Windows ``claude.cmd`` is resolved to ``node`` and the script. When that
    script cannot be read, the call fails instead of going through ``cmd.exe``.
    """
    raw = os.environ.get("TREINO_EVAL_CLAUDE_BIN", "").strip()
    if raw:
        parts = split_command(raw)
    else:
        found = shutil.which("claude")
        if not found:
            raise SystemExit("claude was not found on PATH")
        parts = [found]
    if len(parts) == 1:
        return _without_cmd_wrapper(Path(parts[0]))
    return parts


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
