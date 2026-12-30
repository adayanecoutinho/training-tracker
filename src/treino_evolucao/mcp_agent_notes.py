"""Notas do agente na pasta própria do cofre (ADR 0013).

O agente escreve só dentro de `Agente/` (nome em TREINO_AGENT_DIR), uma pasta com
origem no servidor, montada dentro da raiz das notas e puxada só de ida para a
máquina da dona. Só dois alvos: o plano vivo (`Agente/Plano do ciclo.md`) e uma
nota por registro em `Agente/Registros/`. Os limites são só estruturais: `.md`,
sem `..` nem parte oculta, no máximo dois níveis abaixo da pasta, 256 KiB, escrita
atômica sob trava. Antes de substituir uma nota, a versão anterior vai para a pasta
oculta de histórico, que não é servida.

A escrita só existe no Linux, com um processo servidor (SUPPORTED): a raiz do agente
é aberta uma vez e cada parte do caminho é aberta relativa ao diretório anterior com
`O_NOFOLLOW | O_DIRECTORY`; temporários nascem com `O_CREAT | O_EXCL | O_NOFOLLOW` e
nome aleatório; rename, unlink e fsync usam o mesmo descritor de diretório. A trava e o
histórico passam pela mesma descida contida e precisam ser arquivos regulares. Em
outra plataforma as ferramentas de escrita não são registradas.

Erros são códigos fixos. O log de cada escrita tem hora UTC, ferramenta,
categoria, código, tamanho em bytes, `sub` e `jti`; nunca o conteúdo nem o caminho.
"""

import contextlib
import errno
import hashlib
import logging
import os
import re
import secrets
import stat
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import mcp_cycle
from .mcp_ids import HIDDEN_ID

try:  # Linux no servidor; sem fcntl a escrita fica desligada.
    import fcntl
except ImportError:  # pragma: no cover - depende da plataforma
    fcntl = None

# A escrita exige descida por descritores sem seguir links e trava entre processos.
SUPPORTED = (
    sys.platform.startswith("linux")
    and fcntl is not None
    and all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC"))
    and {os.open, os.mkdir, os.unlink, os.rename} <= os.supports_dir_fd
)
UNSUPPORTED_CODE = "agent_notes_unsupported_platform"
# Resultado (não erro): a nota foi gravada, mas o fsync da pasta falhou depois do rename.
NOT_DURABLE = "written_not_durable"

DIR_VAR = "TREINO_AGENT_DIR"
DEFAULT_DIR_NAME = "Agente"
PLAN_NAME = "Plano do ciclo.md"
RECORDS_DIR = "Registros"
HISTORY_DIR = ".historico"
LOCK_NAME = ".lock"
MAX_BYTES = 256 * 1024
MAX_DEPTH = 2  # níveis abaixo da pasta do agente: `Plano do ciclo.md`, `Registros/x.md`
VERSION_CHARS = 12

WRITE_SCOPE = "training:write"
WRITE_TOOL = "write_agent_note"
APPEND_TOOL = "append_agent_note"
WRITE_TOOLS = frozenset({WRITE_TOOL, APPEND_TOOL})
# Chave do escopo ASGI onde o middleware guarda a asserção já verificada.
ASSERTION_SCOPE_KEY = "treino.gateway_assertion"

# Código -> texto devolvido ao cliente. Nunca leva caminho, conteúdo nem versão.
MESSAGES = {
    "insufficient_scope": "insufficient_scope: this call needs the training:write scope",
    "not_configured": "not_configured: the agent folder is not mounted on the server",
    "invalid_path": (f"invalid_path: write only `<agent folder>/{PLAN_NAME}` or "
                     f"`<agent folder>/{RECORDS_DIR}/<name>.md`, as served"),
    "append_not_allowed": f"append_not_allowed: append only to notes under `{RECORDS_DIR}/`",
    "too_large": f"too_large: a note may have at most {MAX_BYTES} bytes",
    "cycle_block_refused": ("cycle_block_refused: the cycle block lives only in the owner's "
                            "current-cycle note; remove the cycle keys from the front matter"),
    "front_matter_refused": ("front_matter_refused: the front matter must be a plain block "
                             "mapping of `key: value` lines and `- item` lists, closed by `---`"),
    "hidden_id_refused": (f"hidden_id_refused: the text has `{HIDDEN_ID}`, the mark that replaces a "
                          "routine id when a note is served; saving it would lose the id. Put the "
                          "id back, read from the Hevy routines, or, to remove the mark, first "
                          "tell the owner that the id will leave the note"),
    "unsafe_folder": ("unsafe_folder: the agent folder has a link or special file where a "
                      "folder or note belongs; ask the server owner to check it"),
    "unsupported_platform": "unsupported_platform: writing is off on this server",
    "stale_version": ("stale_version: the note changed since that version; read it again, "
                      "show the owner the new text and ask again"),
    "io_error": "io_error: the note could not be written",
}

log = logging.getLogger("treino_evolucao.agent_notes")
_process_lock = threading.Lock()


class AgentNoteError(Exception):
    """Falha com código fixo; a mensagem é o texto fixo do código."""

    def __init__(self, code):
        super().__init__(MESSAGES[code])
        self.code = code


def folder_name(environ=None):
    """Nome da pasta do agente na raiz do cofre: uma parte só, sem ponto no início."""
    environ = os.environ if environ is None else environ
    name = (environ.get(DIR_VAR) or DEFAULT_DIR_NAME).strip()
    if not name or name.startswith(".") or "/" in name or "\\" in name or "\0" in name:
        raise SystemExit(f"{DIR_VAR} must be one folder name at the notes root")
    return name


def is_agent_note(relative, name=None):
    """True quando o caminho relativo à raiz do cofre está na pasta do agente (casamento exato)."""
    name = name or folder_name()
    parts = PurePosixPath(str(relative).replace("\\", "/")).parts
    return len(parts) > 1 and parts[0] == name


def version_of(data):
    """Versão curta de uma nota: sha256 dos bytes brutos, 12 caracteres hex."""
    return hashlib.sha256(data).hexdigest()[:VERSION_CHARS]


def setup_log():
    """Handler próprio em stderr: o uvicorn roda com nível warning e o INFO sumiria.

    Sem propagar: o SDK do MCP põe um handler no root, e cada linha sairia duas vezes.
    """
    if not any(getattr(handler, "_treino_agent_notes", False) for handler in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._treino_agent_notes = True
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def log_event(code):
    """Evento operacional com código fixo, sem caminho nem conteúdo."""
    log.warning("agent_note_event code=%s", code)


def log_write(tool, category, code, size, assertion):
    """Uma linha por escrita, sem conteúdo nem caminho (ADR 0013 §7).

    `size` é o tamanho em bytes do texto recebido (conteúdo ou trecho acrescentado).
    """
    assertion = assertion or {}
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    sub = str(assertion.get("sub", "-"))[:128]
    jti = str(assertion.get("jti", "-"))[:128]
    log.info("agent_note_write time=%s tool=%s category=%s result=%s bytes=%d sub=%r jti=%r",
             stamp, tool, category or "-", code, size, sub, jti)


class AgentFolder:
    """A pasta do agente dentro da raiz das notas. Nunca cria a pasta raiz."""

    def __init__(self, notes_root, name=None):
        self.name = name or folder_name()
        self.notes_root = Path(notes_root)
        self.root = self.notes_root / self.name

    # ---- caminhos (só regras léxicas; o disco é visto pela descida contida) -------

    def parse(self, path, append=False):
        """(categoria, partes abaixo da pasta) de um caminho como servido (`Agente/...`).

        Recusa: absoluto, `\\`, `:`, NUL, parte vazia, `.` ou `..`, parte oculta ou com
        espaço na borda, fora da pasta, mais de dois níveis, não `.md` e alvo fora da
        lista (plano ou registro).
        """
        if not isinstance(path, str) or not path or "\\" in path or "\0" in path \
                or path.startswith("/") or ":" in path:
            raise AgentNoteError("invalid_path")
        raw_parts = path.split("/")
        if any(part in ("", ".", "..") or part.startswith(".") or part != part.strip()
               for part in raw_parts):
            raise AgentNoteError("invalid_path")
        if raw_parts[0] != self.name:
            raise AgentNoteError("invalid_path")
        parts = raw_parts[1:]
        if not parts or len(parts) > MAX_DEPTH or not parts[-1].lower().endswith(".md") \
                or parts[-1].lower() == ".md":
            raise AgentNoteError("invalid_path")
        if len(parts) == 1 and parts[0] == PLAN_NAME:
            category = "plan"
        elif len(parts) == 2 and parts[0] == RECORDS_DIR:
            category = "records"
        else:
            raise AgentNoteError("invalid_path")
        if append and category != "records":
            raise AgentNoteError("append_not_allowed")
        return category, parts

    def category(self, path):
        """Categoria de um caminho válido, ou None; só para o log."""
        try:
            return self.parse(path)[0]
        except AgentNoteError:
            return None

    def target(self, path, append=False):
        """(categoria, caminho absoluto) pela regra léxica; serve para o catálogo de recursos."""
        category, parts = self.parse(path, append)
        return category, self.root.joinpath(*parts)

    def plan_path(self):
        return self.root / PLAN_NAME

    def relative(self, target):
        return target.relative_to(self.notes_root).as_posix()

    # ---- escrita ---------------------------------------------------------

    def write(self, path, content, base_version):
        """Cria ou substitui a nota inteira. Devolve (categoria, código, versão, bytes)."""
        category, parts = self.parse(path)
        data = _encode(content)
        check_content(data)
        _refuse_hidden_id(content)
        with _Contained(self) as box:
            directory = box.directory(parts[:-1], create=False)
            old = box.read(directory, parts[-1]) if directory is not None else None
            if old is not None:
                if not base_version or base_version.strip() != version_of(old):
                    raise AgentNoteError("stale_version")
                if old == data:
                    return category, "unchanged", version_of(data), len(data)
                box.save_history(parts, old)
                code = "replaced"
            else:
                if base_version:
                    raise AgentNoteError("stale_version")
                code = "created"
            if directory is None:
                directory = box.directory(parts[:-1], create=True)
            if not box.atomic_write(directory, parts[-1], data):
                code = NOT_DURABLE
        return category, code, version_of(data), len(data)

    def append(self, path, text):
        """Acrescenta ao fim de um registro, ou cria. Devolve (categoria, código, versão, bytes).

        Sem recibo: repetir um append depois de um erro indeterminado pode duplicar o texto.
        """
        category, parts = self.parse(path, append=True)
        addition = _encode(text)
        _refuse_hidden_id(text)  # só o texto novo: um registro antigo pode já ter a marca
        with _Contained(self) as box:
            directory = box.directory(parts[:-1], create=True)
            old = box.read(directory, parts[-1]) or b""
            separator = b"" if not old or old.endswith(b"\n") else b"\n"
            data = old + separator + addition
            if not data.endswith(b"\n"):
                data += b"\n"
            check_content(data)
            durable = box.atomic_write(directory, parts[-1], data)
        code = ("appended" if old else "created") if durable else NOT_DURABLE
        return category, code, version_of(data), len(data)


_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
              | getattr(os, "O_CLOEXEC", 0))
_LINK_ERRORS = (errno.ELOOP, errno.ENOTDIR, errno.EMLINK)


class _Contained:
    """Descida contida na pasta do agente, por descritores, sob trava.

    Abre a raiz das notas, a pasta do agente sem seguir link e a trava em
    `.historico/.lock`; todos os descritores fecham na saída.
    """

    def __init__(self, folder):
        self.folder = folder
        self.stack = contextlib.ExitStack()

    def __enter__(self):
        if not SUPPORTED:
            raise AgentNoteError("unsupported_platform")
        self.stack.enter_context(_process_lock)
        try:
            notes = self._keep(os.open(self.folder.notes_root, os.O_RDONLY | os.O_DIRECTORY
                                       | os.O_CLOEXEC))
        except OSError:
            self.stack.close()
            raise AgentNoteError("not_configured") from None
        try:
            self.root = self._keep(os.open(self.folder.name, _DIR_FLAGS, dir_fd=notes))
        except OSError:
            self.stack.close()
            raise AgentNoteError("not_configured") from None
        try:
            self.history = self._open_dir(self.root, HISTORY_DIR, create=True,
                                          code="unsafe_folder")
            lock = self._keep(os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                                      | os.O_CLOEXEC | os.O_NONBLOCK, 0o600,
                                      dir_fd=self.history))
            if not stat.S_ISREG(os.fstat(lock).st_mode):
                raise AgentNoteError("unsafe_folder")
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.stack.callback(fcntl.flock, lock, fcntl.LOCK_UN)
        except AgentNoteError:
            self.stack.close()
            raise
        except OSError as error:
            self.stack.close()
            if error.errno in _LINK_ERRORS:
                raise AgentNoteError("unsafe_folder") from None
            raise
        return self

    def __exit__(self, *exc):
        self.stack.close()
        return False

    def _keep(self, fd):
        self.stack.callback(os.close, fd)
        return fd

    def _open_dir(self, parent, name, create, code="invalid_path"):
        """Abre `name` em `parent` sem seguir link; cria se pedido e sincroniza o pai."""
        if create:
            try:
                os.mkdir(name, 0o755, dir_fd=parent)
                os.fsync(parent)
            except FileExistsError:
                pass
        try:
            return self._keep(os.open(name, _DIR_FLAGS, dir_fd=parent))
        except OSError as error:
            if error.errno in _LINK_ERRORS:
                raise AgentNoteError(code) from None
            raise

    def directory(self, parts, create):
        """Descritor da pasta das partes, ou None se faltar uma pasta e `create` for falso."""
        current = self.root
        for part in parts:
            try:
                current = self._open_dir(current, part, create)
            except FileNotFoundError:
                if create:
                    raise
                return None
        return current

    def read(self, directory, name):
        """Bytes da nota, None se não existir; recusa link e o que não for arquivo regular."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                         dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as error:
            if error.errno in _LINK_ERRORS:
                raise AgentNoteError("invalid_path") from None
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise AgentNoteError("invalid_path")
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)
        finally:
            os.close(fd)

    def atomic_write(self, directory, name, data):
        """Temporário exclusivo e aleatório, fsync, rename e fsync da pasta, tudo pelo descritor.

        Devolve True quando a pasta foi sincronizada. Depois do rename a nota está gravada:
        uma falha no fsync da pasta devolve False (o chamador responde `written_not_durable`)
        e vira um evento no log, nunca um erro.
        """
        temporary = f".{secrets.token_hex(8)}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                     | os.O_CLOEXEC, 0o644, dir_fd=directory)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary, dir_fd=directory)
            raise
        try:
            os.fsync(directory)
        except OSError:
            log_event("dir_sync_failed")
            return False
        return True

    def save_history(self, parts, old):
        """Versão anterior em `.historico/<nota sem .md>/<hora UTC>-<versão>.md`."""
        current = self.history
        for part in parts[:-1] + [parts[-1][:-3]]:
            current = self._open_dir(current, part, create=True, code="unsafe_folder")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.atomic_write(current, f"{stamp}-{version_of(old)}.md", old)


def _encode(text):
    if not isinstance(text, str):
        raise AgentNoteError("invalid_path")
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise AgentNoteError("too_large")
    return data


def _refuse_hidden_id(text):
    """A marca de um id escondido não pode virar conteúdo: o id sumiria da nota (ADR 0013)."""
    if HIDDEN_ID in text:
        raise AgentNoteError("hidden_id_refused")


_FM_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ -]*:(?:[ \t]|$)")
_FM_BAD_START = tuple("{}[]&*!|>%@`?,#")
_FM_BAD_INNER = re.compile(r"[{}\[\]&*!]")
# Um item de lista só pode ser escalar: `chave: valor` ou `chave:` dentro dele é mapa.
_MAPPING_IN_ITEM = re.compile(r":(?:\s|$)")


def _plain_scalar(value):
    """Escalar simples (com ou sem aspas) ou lista em fluxo de escalares simples `[a, b]`."""
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1]
        return not _FM_BAD_INNER.search(inner)
    if value[:1] in ("'", '"'):
        return True
    return not value.startswith(_FM_BAD_START)


def check_content(data):
    """Tamanho final, chave do bloco do ciclo e forma do front matter (ADR 0013 §3).

    O front matter só pode ser um mapa em bloco que o parser do ciclo entende: linhas
    `chave: valor` na coluna zero e itens `- valor` logo abaixo de uma chave vazia.
    Mapa em fluxo, âncora, alias, tag, bloco literal, chave entre aspas, diretiva,
    segundo documento ou front matter sem fim são recusados.
    """
    if len(data) > MAX_BYTES:
        raise AgentNoteError("too_large")
    text = data.decode("utf-8").lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return
    end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"),
               None)
    block = lines[1:] if end is None else lines[1:end]
    if any(mcp_cycle._looks_like_cycle_key(line) for line in block):
        raise AgentNoteError("cycle_block_refused")
    if end is None or lines[0] != lines[0].rstrip() or lines[0] != "---":
        raise AgentNoteError("front_matter_refused")
    list_open = False
    for line in block:
        stripped = line.strip()
        if not stripped or (stripped.startswith("#") and line[:1] == "#"):
            continue
        if stripped.startswith("- ") or stripped == "-":
            item = stripped[1:].strip()
            if not list_open or "\t" in line or (item and not _plain_scalar(item)) \
                    or (item[:1] not in ("'", '"') and _MAPPING_IN_ITEM.search(item)):
                raise AgentNoteError("front_matter_refused")
            continue
        if not _FM_KEY.match(line):
            raise AgentNoteError("front_matter_refused")
        value = line.split(":", 1)[1].strip()
        if value and not _plain_scalar(value):
            raise AgentNoteError("front_matter_refused")
        list_open = not value
    following = next((line.strip() for line in lines[end + 1:] if line.strip()), "")
    if following in ("---", "..."):
        raise AgentNoteError("front_matter_refused")
