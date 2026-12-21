"""Where live eval output is allowed to go.

Traces carry numbers from the server. They stay in ``TREINO_EVAL_OUT``, which
must sit outside every git checkout. The scorecard is the only text that may
be published, and it has no numbers.
"""

from __future__ import annotations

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


def write_private_file(path: Path, text: str) -> None:
    """Write ``text`` atomically with mode 600 (where the OS supports it).

    For the token file and ``mcp.json``, which carry the gateway token. The
    caller checks the git refusal first.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text.encode("utf-8"))
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    os.chmod(path, 0o600)
