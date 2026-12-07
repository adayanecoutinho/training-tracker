"""Where live eval output is allowed to go.

Traces carry numbers from the server. They stay in ``TREINO_EVAL_OUT``, which
must sit outside every git checkout. The scorecard is the only text that may
be published, and it has no numbers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def inside_git_worktree(path: Path) -> bool:
    """True when ``path`` or a parent contains a ``.git`` file or directory."""
    probe = path.expanduser().resolve()
    if probe.is_file():
        probe = probe.parent
    for candidate in [probe, *probe.parents]:
        if (candidate / ".git").exists():
            return True
    return False


def require_live_out() -> Path:
    """Directory for live traces. Required, and refused inside a git checkout."""
    raw = os.environ.get("TREINO_EVAL_OUT", "").strip()
    if not raw:
        raise SystemExit("TREINO_EVAL_OUT is required for --live")
    path = Path(raw)
    if inside_git_worktree(path):
        raise SystemExit("TREINO_EVAL_OUT must be outside any git repository")
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_mcp_config(out_dir: Path) -> Path:
    """Write ``mcp.json`` next to the traces, from ``TREINO_EVAL_SERVER_CMD``.

    The server name is ``treino``, so the headless client and the oracle call
    the same command. ``TREINO_EVAL_MCP_CONFIG`` is not read.

    Claude Code accepts ``env`` on a stdio server and merges it into the
    process. The same narrow object the oracle passes is written here:
    ``CLAUDE_CODE_MCP_ALLOWLIST_ENV`` would otherwise drop ``PROGRAMDATA``
    and OpenSSH would exit 255. The field does not replace the whole
    environment, and credentials are not copied into the file.
    """
    from .server_cmd import server_argv, stdio_server_env

    command, *args = server_argv()
    entry: dict[str, object] = {"command": command, "args": args}
    env = stdio_server_env()
    if env:
        entry["env"] = env
    path = out_dir / "mcp.json"
    payload = {"mcpServers": {"treino": entry}}
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path
