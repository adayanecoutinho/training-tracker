"""Notas de metodologia servidas como recursos MCP, por lista de permissão.

Só entram as notas que casam com um padrão de TREINO_NOTES_ALLOW (padrão:
as notas de regras e a do ciclo atual). A lista de bloqueio é só uma segunda
camada: o padrão TREINO_NOTES_ALLOW do deploy deve ser estreito. Mesmo que um
padrão amplo as inclua, ficam fora: pastas de arquivo, inbox e logs, caminhos
com termos de saúde (pt/en), arquivos que não sejam .md, links que saiam da
pasta montada e links cujo caminho resolvido caia numa pasta bloqueada.
"""

import os
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from .env import ROOT, load_env
from .mcp_cycle import strip_cycle_block

DIR_VAR = "TREINO_NOTES_DIR"
ALLOW_VAR = "TREINO_NOTES_ALLOW"
DEFAULT_DIR = ROOT / "examples" / "notes"
DEFAULT_ALLOW = ("rules/*.md", "current-cycle.md")
DENIED_PREFIXES = ("arquivo", "archive", "inbox", "log")
# Termos normalizados (sem acento); a checagem usa _plain no caminho.
DENIED_ANYWHERE = (
    "saude", "health", "medical", "exame", "lesao", "injury", "perfil",
)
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


def _resolved_relative(path, base):
    """Caminho relativo à raiz depois de resolver symlinks; None se sair da pasta."""
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        return None
    return resolved.relative_to(base).as_posix()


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
        parsed = Path(pattern)
        # Âncora (/, \, C:\) ou "..": rejeita em todo SO; no Windows "/etc/*"
        # não é is_absolute() e o glob do 3.12+ levanta NotImplementedError.
        if parsed.anchor or parsed.is_absolute() or ".." in parsed.parts:
            continue
        for path in root.glob(pattern):
            if not path.is_file() or path.suffix.lower() != ".md":
                continue
            relative = path.relative_to(root).as_posix()
            resolved_rel = _resolved_relative(path, base)
            if resolved_rel is None:
                continue
            if denied(relative) or denied(resolved_rel) or path.stat().st_size > MAX_BYTES:
                continue
            found[relative] = Note(relative, path)
    return [found[key] for key in sorted(found)]


def _normalized_note_path(relative):
    text = unquote(str(relative))
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower()
    for separator in ("-", "_", "/", "\\"):
        text = text.replace(separator, " ")
    return " ".join(text.split())


def note_role(relative):
    """Papel da nota (restrictions/current_cycle) a partir do caminho, ou None."""
    normalized = _normalized_note_path(relative)
    if "restric" in normalized or ("teto" in normalized and "rpe" in normalized):
        return "restrictions"
    if "current cycle" in normalized or "ciclo atual" in normalized:
        return "current_cycle"
    return None


def read_raw(note, root=None):
    """Texto bruto da nota (com o bloco do ciclo); recusa caminho ou alvo de symlink bloqueados.

    Só o cálculo do estado do ciclo usa o texto bruto. Nada que vá ao cliente sai daqui.
    """
    if root is None:
        root, _ = settings()
    base = Path(root).resolve()
    resolved_rel = _resolved_relative(note.path, base)
    if resolved_rel is None or denied(note.relative) or denied(resolved_rel):
        raise PermissionError("note path is not allowed")
    # utf-8-sig: um BOM antes do `---` esconderia o bloco e os ids sairiam na nota servida.
    return note.path.read_text(encoding="utf-8-sig")


def read_note(note, root=None):
    """Texto servido: cabeçalho de atualização e a nota, sem as chaves do bloco do ciclo (ADR 0010)."""
    text = read_raw(note, root)
    if note_role(note.relative) == "current_cycle":
        text = strip_cycle_block(text)
    header = f"> Methodology note `{note.relative}`, last updated {note.updated} (file modification time, UTC).\n\n"
    return header + text
