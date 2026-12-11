"""Notas do cofre de treino servidas como recursos MCP (ADR 0011).

Entra todo arquivo `.md` sob a raiz `TREINO_NOTES_DIR`, inclusive arquivo,
base científica, logs e inboxes. Ficam fora: pastas e arquivos ocultos (`.obsidian`,
`.claude`, `.git`, qualquer `.*`), arquivos que não sejam Markdown, links que
saiam da raiz e arquivos acima de MAX_BYTES. `read_raw` revalida o caminho
resolvido antes de ler.
"""

import os
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from .env import ROOT, load_env
from .mcp_agent_notes import folder_name as agent_folder_name
from .mcp_agent_notes import version_of
from .mcp_cycle import strip_cycle_block

DIR_VAR = "TREINO_NOTES_DIR"
DEFAULT_DIR = ROOT / "examples" / "notes"
MAX_BYTES = 1024 * 1024
URI_PREFIX = "notes://methodology/"
# Pastas de histórico, rascunho e a pasta do agente (ADR 0013): servidas, mas nunca dão
# papel de restrição ou ciclo.
NO_ROLE_AREAS = ("archive", "inbox", "agent")
# Em logs, só o papel de ciclo atual: a nota vigente do ciclo pode morar numa pasta de logs.
CYCLE_ONLY_AREAS = ("logs",)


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


def hidden(relative):
    """True quando alguma parte do caminho começa com ponto (`.obsidian`, `.claude`...)."""
    return any(part.startswith(".") for part in Path(relative).parts)


def settings():
    load_env()
    return Path(os.environ.get(DIR_VAR) or DEFAULT_DIR)


def _resolved_relative(path, base):
    """Caminho relativo à raiz depois de resolver symlinks; None se sair da pasta."""
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        return None
    return resolved.relative_to(base).as_posix()


def _servable(path, root, base):
    """Caminho relativo da nota servível, ou None."""
    if path.suffix.lower() != ".md" or not path.is_file():
        return None
    relative = path.relative_to(root).as_posix()
    resolved_rel = _resolved_relative(path, base)
    if resolved_rel is None or hidden(relative) or hidden(resolved_rel):
        return None
    if path.stat().st_size > MAX_BYTES:
        return None
    return relative


def allowed_notes(root=None):
    """Todas as notas .md da raiz, em ordem, sem pastas ocultas nem links para fora."""
    root = Path(settings() if root is None else root)
    if not root.is_dir():
        return []
    base = root.resolve()
    found = {}
    # followlinks=False: um link de pasta não é percorrido; links de arquivo passam
    # pela checagem do caminho resolvido.
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in files:
            relative = _servable(Path(current) / name, root, base)
            if relative is not None:
                found[relative] = Note(relative, Path(current) / name)
    return [found[key] for key in sorted(found)]


def _relative_from(value):
    text = unquote(str(value))
    if text.startswith(URI_PREFIX):
        text = text[len(URI_PREFIX):]
    return text.replace("\\", "/")


def _literal_parts(value):
    """Partes do caminho literal; só um URI `notes://` é decodificado (o URI codifica o caminho)."""
    text = str(value)
    if text.startswith(URI_PREFIX):
        text = unquote(text[len(URI_PREFIX):])
    return text.replace("\\", "/").split("/")


def note_area(relative):
    """Área da nota pela primeira pasta que casa: agent, archive, inbox, logs, science, methodology ou None.

    A pasta do agente casa só pelo nome exato na raiz (TREINO_AGENT_DIR, padrão `Agente`),
    comparado com o caminho literal, nunca com um caminho decodificado: um casamento frouxo
    tiraria o papel de uma nota da dona. A origem física é conferida em `note_role_of`.
    """
    literal = _literal_parts(relative)
    if len(literal) > 1 and literal[0] == agent_folder_name():
        return "agent"
    parts = _relative_from(relative).split("/")
    for part in parts[:-1]:
        plain = _plain(part)
        if plain.startswith(("arquivo", "archive")):
            return "archive"
        if "inbox" in plain:
            return "inbox"
        if plain.startswith("log"):
            return "logs"
        if "cienti" in plain or "science" in plain or "evidenc" in plain:
            return "science"
        if "metodolog" in plain or "methodolog" in plain or "ficha" in plain \
                or "regra" in plain or plain == "rules":
            return "methodology"
    return None


def _normalized_note_path(relative):
    text = unquote(str(relative))
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower()
    for separator in ("-", "_", "/", "\\"):
        text = text.replace(separator, " ")
    return " ".join(text.split())


def note_role(relative):
    """Papel da nota (restrictions/current_cycle) a partir do caminho, ou None.

    Notas em arquivo, inbox e na pasta do agente nunca têm papel: uma cópia antiga das
    restrições ou do ciclo não vira regra vigente, e o agente não cria regra nem ciclo.
    Em logs, só a nota do ciclo atual tem papel; um log
    com "restric" no nome não vira restrição. A área vem da primeira pasta que casa,
    então "98-Arquivo/Logs/..." é arquivo.
    """
    area = note_area(relative)
    if area in NO_ROLE_AREAS:
        return None
    normalized = _normalized_note_path(relative)
    if area not in CYCLE_ONLY_AREAS and (
            "restric" in normalized or ("teto" in normalized and "rpe" in normalized)):
        return "restrictions"
    if "current cycle" in normalized or "ciclo atual" in normalized:
        return "current_cycle"
    return None


def in_agent_folder(path, root=None):
    """True quando o arquivo, depois de resolver links, mora fisicamente na pasta do agente.

    Compara identidade de diretório (dispositivo e inode), não nomes: pega link do lado da
    dona, grafia com outra capitalização e junção. Sem a pasta do agente, False.
    """
    root = Path(settings() if root is None else root)
    try:
        agent = os.stat(root / agent_folder_name())
    except OSError:
        return False
    try:
        resolved = Path(path).resolve()
    except OSError:
        return True  # sem resolver, falha fechado: nenhum papel
    for parent in resolved.parents:
        try:
            if os.path.samestat(os.stat(parent), agent):
                return True
        except OSError:
            continue
    return False


def note_role_of(note, root=None):
    """Papel pela origem física: nota cujo arquivo mora na pasta do agente nunca tem papel."""
    role = note_role(note.relative)
    if role is None or in_agent_folder(note.path, root):
        return None
    return role


def read_bytes(note, root=None):
    """Bytes brutos da nota; recusa caminho oculto ou link para fora."""
    if root is None:
        root = settings()
    base = Path(root).resolve()
    resolved_rel = _resolved_relative(note.path, base)
    if resolved_rel is None or hidden(note.relative) or hidden(resolved_rel):
        raise PermissionError("note path is not allowed")
    return note.path.read_bytes()


def _decode(data):
    # utf-8-sig: um BOM antes do `---` esconderia o bloco e os ids sairiam na nota servida.
    return data.decode("utf-8-sig")


def read_raw(note, root=None):
    """Texto bruto da nota (com o bloco do ciclo); recusa caminho oculto ou link para fora.

    Só o cálculo do estado do ciclo usa o texto bruto. Nada que vá ao cliente sai daqui.
    """
    return _decode(read_bytes(note, root))


def read_note(note, root=None):
    """Texto servido: cabeçalho de atualização e versão, e a nota sem as chaves do bloco do ciclo.

    Vale para toda nota, não só a do ciclo atual: um ciclo arquivado com o bloco
    também não pode levar os ids das rotinas ao cliente (ADR 0010). A versão é o hash
    curto dos bytes brutos, o `base_version` de `write_agent_note` (ADR 0013).
    """
    data = read_bytes(note, root)
    text = strip_cycle_block(_decode(data))
    header = (f"> Note `{note.relative}`, last updated {note.updated} (file modification time, "
              f"UTC), version `{version_of(data)}`.\n\n")
    return header + text
