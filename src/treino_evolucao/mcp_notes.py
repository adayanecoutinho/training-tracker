"""Notas de metodologia servidas como recursos MCP, por lista de permissão.

Só entram as notas que casam com um padrão de TREINO_NOTES_ALLOW (padrão:
as notas de regras e a do ciclo atual). Mesmo que um padrão amplo as inclua,
ficam fora: pastas de arquivo, inbox e logs, qualquer caminho com "saude" ou
"health", arquivos que não sejam .md e links que saiam da pasta montada.
"""

import os
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .env import ROOT, load_env

DIR_VAR = "TREINO_NOTES_DIR"
ALLOW_VAR = "TREINO_NOTES_ALLOW"
DEFAULT_DIR = ROOT / "examples" / "notes"
DEFAULT_ALLOW = ("rules/*.md", "current-cycle.md")
DENIED_PREFIXES = ("arquivo", "archive", "inbox", "log")
DENIED_ANYWHERE = ("saude", "health")
MAX_BYTES = 256 * 1024


@dataclass(frozen=True)
class Note:
    relative: str
    path: Path

    @property
    def updated(self):
        stamp = self.path.stat().st_mtime
        return datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0).isoformat()


def _plain(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return text.lower().lstrip("0123456789-_ .")


def denied(relative):
    for part in Path(relative).parts:
        plain = _plain(part)
        if plain.startswith(DENIED_PREFIXES) or any(word in plain for word in DENIED_ANYWHERE):
            return True
    return False


def settings():
    load_env()
    root = Path(os.environ.get(DIR_VAR) or DEFAULT_DIR)
    raw = os.environ.get(ALLOW_VAR, "").strip()
    patterns = tuple(p.strip() for p in raw.split(",") if p.strip()) if raw else DEFAULT_ALLOW
    return root, patterns


def allowed_notes(root=None, patterns=None):
    if root is None or patterns is None:
        default_root, default_patterns = settings()
        root = default_root if root is None else root
        patterns = default_patterns if patterns is None else patterns
    root = Path(root)
    if not root.is_dir():
        return []
    base = root.resolve()
    found = {}
    for pattern in patterns:
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            continue
        for path in root.glob(pattern):
            resolved = path.resolve()
            if not resolved.is_relative_to(base) or not path.is_file() or path.suffix.lower() != ".md":
                continue
            relative = path.relative_to(root).as_posix()
            if denied(relative) or path.stat().st_size > MAX_BYTES:
                continue
            found[relative] = Note(relative, path)
    return [found[key] for key in sorted(found)]


def read_note(note):
    text = note.path.read_text(encoding="utf-8")
    header = f"> Methodology note `{note.relative}`, last updated {note.updated} (file modification time, UTC).\n\n"
    return header + text
