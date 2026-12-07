"""The stdio command used for direct MCP calls (the oracle, and the API client)."""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SERVER_CMD = "treino mcp"

# OpenSSH on Windows exits 255 when PROGRAMDATA is missing. The mcp stdio
# client keeps only get_default_environment() unless `env` adds these.
# Copied only when the parent process actually has them.
STDIO_ENV_KEYS = (
    "PROGRAMDATA",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "SystemRoot",
    "SSH_AUTH_SOCK",
    "PATH",
)


def stdio_server_env() -> dict[str, str]:
    """mcp's default environment, plus the OpenSSH keys the parent has.

    The stdio client merges `env` over ``get_default_environment()``. Passing
    the union here also works if a client treats `env` as a replacement.
    Credentials in the parent process are not copied.
    """
    try:
        from mcp.client.stdio import get_default_environment
    except ImportError as error:
        raise SystemExit(
            'Live mode needs the mcp package: pip install -e ".[mcp,eval]"'
        ) from error
    env = dict(get_default_environment())
    for key in STDIO_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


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


def _expand_dp0(raw: str, directory: Path) -> Path:
    """``%dp0%`` and ``%~dp0`` are the directory of the cmd shim."""
    folder = str(directory)
    if not folder.endswith(("\\", "/")):
        folder += "\\"
    expanded = re.sub(
        r"%dp0%|%~dp0",
        lambda _match: folder,
        raw,
        flags=re.IGNORECASE,
    )
    return Path(expanded)


def _script_from_shim(text: str, directory: Path) -> Path | None:
    """The ``.js`` entry a npm ``claude.cmd`` would hand to node.

    Current npm shims use ``%dp0%``. Older ones use ``%~dp0``.
    """
    patterns = (
        r'"([^"]+\.js)"',
        r"%~dp0\\([^\"%\r\n]+\.js)",
        r"%~dp0/([^\"%\r\n]+\.js)",
        r"%dp0%\\([^\"%\r\n]+\.js)",
        r"%dp0%/([^\"%\r\n]+\.js)",
        r"(?<![\w\"])([A-Za-z]:\\[^\"\r\n]+\.js)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            raw = match.group(1)
            if "%dp0%" in raw.lower() or "%~dp0" in raw.lower():
                candidate = _expand_dp0(raw, directory)
            elif pattern.startswith(r"%~dp0") or pattern.startswith(r"%dp0%"):
                candidate = directory / raw
            else:
                candidate = Path(raw)
            if candidate.is_file():
                return candidate
    return None


def _node_for_shim(directory: Path) -> str | None:
    """``node.exe`` beside the wrapper, otherwise ``node`` on PATH."""
    beside = directory / "node.exe"
    if beside.is_file():
        return str(beside)
    return shutil.which("node")


def _without_cmd_wrapper(path: Path) -> list[str]:
    """Run ``node`` plus the script. ``cmd.exe`` breaks multiline prompts and ``""``."""
    if path.suffix.lower() not in {".cmd", ".bat"}:
        return [str(path)]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    script = _script_from_shim(text, path.parent)
    node = _node_for_shim(path.parent)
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
    command, *extra = parts
    return [*_without_cmd_wrapper(Path(command)), *extra]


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
    env = stdio_server_env()
    return StdioServerParameters(command=command, args=args, cwd=cwd, env=env or None)


def split_command(raw: str | None = None) -> list[str]:
    """Split a Claude or server command. Empty input is refused."""
    if raw is None or not str(raw).strip():
        raise ValueError("command is empty")
    return split_server_command(raw)
