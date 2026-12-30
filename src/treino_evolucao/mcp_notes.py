"""Notas do cofre de treino servidas como recursos MCP (ADR 0011).

Entra todo arquivo `.md` sob a raiz `TREINO_NOTES_DIR`, inclusive arquivo,
base científica, logs e inboxes. Ficam fora: pastas e arquivos ocultos (`.obsidian`,
`.claude`, `.git`, qualquer `.*`), arquivos que não sejam Markdown, links que
saiam da raiz e arquivos acima de MAX_BYTES. `read_raw` revalida o caminho
resolvido antes de ler.
"""

import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from .env import ROOT, load_env
from .mcp_agent_notes import folder_name as agent_folder_name
from .mcp_agent_notes import version_of
from .mcp_ids import hide_ids

DIR_VAR = "TREINO_NOTES_DIR"
DEFAULT_DIR = ROOT / "examples" / "notes"
MAX_BYTES = 1024 * 1024
URI_PREFIX = "notes://methodology/"
# Pastas de histórico, rascunho e a pasta do agente (ADR 0013): servidas, mas nunca dão
# papel de restrição ou ciclo.
NO_ROLE_AREAS = ("archive", "inbox", "agent")
# Em logs, só o papel de ciclo atual: a nota vigente do ciclo pode morar numa pasta de logs.
CYCLE_ONLY_AREAS = ("logs",)
_HEADING = re.compile(r"\s{0,3}#{1,6}(\s|$)")
# Título sublinhado: uma linha de texto, que não seja item de lista nem citação, sobre `===` ou `---`.
_UNDERLINE = re.compile(r"\s{0,3}(=+|-{2,})\s*$")  # um `-` sozinho é item de lista vazio
# No front matter: item de lista na coluna zero, e nome de propriedade, com ou sem aspas.
_ITEM = re.compile(r"-(\s|$)")
_PROPERTY_NAME = re.compile(r"""(["']?)\w[\w ./-]*\1""")
_UNDERLINED = re.compile(r"\s{0,3}(?!([-*+]|\d{1,9}[.)])(\s|$)|>)\S")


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


def servable_name(relative):
    """False para nome fora de UTF-8: ele não cabe num URI nem no JSON da resposta."""
    try:
        relative.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def name_guesses(relative):
    """O nome, ou como ele seria nas codificações antigas em que os acentos costumam chegar.

    Só para reconhecer o papel: em Latin-1 ou CP850, o "ç" de "restrição" não é UTF-8.
    """
    if servable_name(relative):
        return [relative]
    return [re.sub("[\udc80-\udcff]",
                   lambda match: bytes([ord(match[0]) - 0xDC00]).decode(encoding), relative)
            for encoding in ("latin-1", "cp850")]


def _resolved_relative(path, base):
    """Caminho relativo à raiz depois de resolver symlinks; None se sair da pasta."""
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        return None
    return resolved.relative_to(base).as_posix()


def _refusal(path, root, base):
    """None quando a nota pode ser servida; senão, o código do motivo."""
    try:
        info = path.stat()
        resolved_rel = _resolved_relative(path, base)
    except FileNotFoundError:
        return "not_found"
    except (OSError, RuntimeError):  # sem permissão, laço de links
        return "unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "unreadable"
    if resolved_rel is None or hidden(path.relative_to(root)) or hidden(resolved_rel):
        return "outside_vault"
    if info.st_size > MAX_BYTES:
        return "too_large"
    return None


def allowed_notes(root=None, missed=None):
    """Todas as notas .md da raiz, em ordem, sem pastas ocultas nem links para fora.

    `missed`, uma lista opcional, recebe `(caminho relativo, código)` do que existe e não
    pôde ser servido: nota ilegível, grande demais, que sumiu, com link para fora ou com nome
    fora de UTF-8, e pasta que não abriu (com `/` no fim; a raiz é o caminho vazio). Nada
    disso para a listagem.
    """
    root = Path(settings() if root is None else root)
    missed = [] if missed is None else missed
    try:
        base = root.resolve()
        found_root = root.is_dir()
    except (OSError, RuntimeError):
        found_root = False
    if not found_root:
        missed.append(("", "not_found"))
        return []
    found = {}

    def unopened(error):
        relative = Path(error.filename).relative_to(root).as_posix()
        code = "not_found" if isinstance(error, FileNotFoundError) else "unreadable"
        missed.append(("" if relative == "." else relative + "/", code))

    # followlinks=False: um link de pasta não é percorrido; links de arquivo passam
    # pela checagem do caminho resolvido.
    for current, dirs, files in os.walk(root, onerror=unopened, followlinks=False):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in files:
            path = Path(current) / name
            if name.startswith(".") or path.suffix.lower() != ".md":
                continue
            relative = path.relative_to(root).as_posix()
            code = _refusal(path, root, base) if servable_name(relative) else "bad_name"
            if code is None:
                found[relative] = Note(relative, path)
            else:
                missed.append((relative, code))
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
    # utf-8-sig: um BOM antes do `---` esconderia o bloco do cálculo do ciclo.
    return data.decode("utf-8-sig")


def read_raw(note, root=None):
    """Texto bruto da nota (com o bloco do ciclo); recusa caminho oculto ou link para fora.

    Só o cálculo do estado do ciclo usa o texto bruto. Nada que vá ao cliente sai daqui.
    """
    return _decode(read_bytes(note, root))


class EmptyNoteError(ValueError):
    """Nota vazia, ou só com front matter e títulos."""


def _is_title(lines, index):
    line, below = lines[index], "".join(lines[index + 1:index + 2])
    return bool(_HEADING.match(line) or (_UNDERLINED.match(line) and _UNDERLINE.match(below)))


def _body_start(lines):
    """(índice da primeira linha depois do front matter, True se ele abre e nunca fecha).

    Um `---` recuado é parte de um valor de várias linhas e não fecha o bloco.
    """
    if not lines or lines[0].strip() != "---":
        return 0, False
    end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
    return (1, True) if end is None else (end + 1, False)


def _header_has_text(lines):
    """True quando o front matter tem uma linha que não é dele: talvez falte o `---` final.

    Conta a linha com letra ou número que não é propriedade, comentário nem linha recuada, e o
    item de lista que não vem logo abaixo da sua chave vazia ou de outro item. A última linha
    antes do `---` também conta, embora em Markdown ela fosse um título.
    """
    list_open = False
    for line in lines:
        if line[:1] in (" ", "\t") and line.strip():
            continue  # continua a chave ou o item de cima
        name, colon, value = line.partition(":")
        is_property = (colon and value[:1].strip() == ""
                       and _PROPERTY_NAME.fullmatch(name.rstrip()))
        is_item = list_open and _ITEM.match(line)
        if not (is_property or is_item or line.startswith("#")) and any(
                char.isalnum() for char in line):
            return True
        list_open = is_item or (is_property and value.strip()[:1] in ("", "#"))
    return False


def check_text(text):
    """True quando o texto pode estar incompleto; EmptyNoteError quando não há texto.

    Vazia é a nota sem nada ou só com front matter e títulos; `#tag` é texto. Com um front
    matter que nunca fecha, o arquivo pode ter sido cortado. Não dá para saber onde o bloco
    acabaria: tudo depois do `---` conta como texto, e quem lê recebe o aviso (ADR 0009).
    O mesmo vale para a nota sem corpo com texto no meio do front matter: um `---` do corpo
    pode ter fechado o bloco no lugar do que falta.
    """
    lines = text.splitlines()
    start, never_closes = _body_start(lines)
    if not any(char.isalnum() for index in range(start, len(lines))
               if not _is_title(lines, index) for char in lines[index]):
        if not never_closes and start and _header_has_text(lines[1:start - 1]):
            return True
        raise EmptyNoteError
    return never_closes


def read_note(note, root=None, doubts=None):
    """Texto servido: a linha de atualização e versão, e a nota inteira com os ids escondidos.

    Vale para toda nota, não só a do ciclo atual: um ciclo arquivado com o bloco
    também não pode levar os ids das rotinas ao cliente (ADR 0010). Só o corpo passa por
    `hide_ids`: o endereço e a versão da primeira linha ficam como são. A versão é o hash
    curto dos bytes brutos, o `base_version` de `write_agent_note` (ADR 0013). Com
    a lista `doubts`, uma nota sem texto levanta EmptyNoteError, e a que pode estar cortada
    põe `incomplete` na lista; o texto servido é o mesmo.
    """
    data = read_bytes(note, root)
    raw = _decode(data)
    if doubts is not None and check_text(raw):
        doubts.append("incomplete")
    header = (f"> Note `{note.relative}`, last updated {note.updated} (file modification time, "
              f"UTC), version `{version_of(data)}`.\n\n")
    return header + hide_ids(raw)
