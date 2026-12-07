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
    """
    from .server_cmd import server_argv

    command, *args = server_argv()
    path = out_dir / "mcp.json"
    payload = {"mcpServers": {"treino": {"command": command, "args": args}}}
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path
