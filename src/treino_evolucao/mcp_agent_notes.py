"""Notas do agente na pasta própria do cofre (ADR 0013).

O agente escreve só dentro de `Agente/` (nome em TREINO_AGENT_DIR), uma pasta com
origem no servidor, montada dentro da raiz das notas e puxada só de ida para a
máquina da dona. Só dois alvos: o plano vivo (`Agente/Plano do ciclo.md`) e uma
nota por registro em `Agente/Registros/`. Os limites são só estruturais: `.md`,
sem `..` nem parte oculta, no máximo dois níveis abaixo da pasta, 256 KiB, escrita
atômica sob trava. Antes de substituir uma nota, a versão anterior vai para a pasta
oculta de histórico, que não é servida.

Erros são códigos fixos. O log de cada escrita tem hora UTC, ferramenta,
categoria, código, tamanho em bytes, `sub` e `jti`; nunca o conteúdo nem o caminho.
"""

import hashlib
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import mcp_cycle

try:  # Linux no servidor; no Windows fica só a trava do processo.
    import fcntl
except ImportError:  # pragma: no cover - depende da plataforma
    fcntl = None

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
    """Handler próprio em stderr: o uvicorn roda com nível warning e o INFO sumiria."""
    if not any(getattr(handler, "_treino_agent_notes", False) for handler in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._treino_agent_notes = True
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def log_write(tool, category, code, size, assertion):
    """Uma linha por escrita, sem conteúdo nem caminho (ADR 0013 §7)."""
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

    # ---- caminhos -------------------------------------------------------

    def target(self, path, append=False):
        """(categoria, caminho absoluto) de um caminho como servido (`Agente/...`).

        Levanta AgentNoteError com código fixo. Recusa: absoluto, `\\`, NUL, parte vazia,
        `.` ou `..`, parte oculta, fora da pasta, mais de dois níveis, não `.md`, alvo
        fora da lista (plano ou registro), link simbólico e caminho que resolve fora.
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
        if not self.root.is_dir():
            raise AgentNoteError("not_configured")
        target = self.root.joinpath(*parts)
        self._check_inside(target)
        return category, target

    def _check_inside(self, target):
        # A pasta é montada (bind mount), nunca link: um link não seria servido.
        if self.root.is_symlink():
            raise AgentNoteError("not_configured")
        base = self.root.resolve()
        current = target
        # Nenhuma parte existente pode ser link simbólico, e o ancestral existente mais
        # próximo precisa resolver dentro da pasta do agente.
        while True:
            if current.is_symlink():
                raise AgentNoteError("invalid_path")
            if current == self.root:
                break
            current = current.parent
        ancestor = target
        while not ancestor.exists():
            ancestor = ancestor.parent
        if not ancestor.resolve().is_relative_to(base):
            raise AgentNoteError("invalid_path")
        if target.exists() and not target.is_file():
            raise AgentNoteError("invalid_path")

    # ---- leitura ---------------------------------------------------------

    def plan_path(self):
        return self.root / PLAN_NAME

    def relative(self, target):
        return target.relative_to(self.notes_root).as_posix()

    # ---- escrita ---------------------------------------------------------

    def _locked(self):
        return _FolderLock(self.root / HISTORY_DIR / LOCK_NAME)

    def write(self, path, content, base_version):
        """Cria ou substitui a nota inteira. Devolve (categoria, código, versão, bytes)."""
        category, target = self.target(path)
        data = _encode(content)
        _check_content(data)
        with self._locked():
            if target.exists():
                old = target.read_bytes()
                if not base_version or base_version.strip() != version_of(old):
                    raise AgentNoteError("stale_version")
                if old == data:
                    return category, "unchanged", version_of(data), len(data)
                self._save_history(target, old)
                code = "replaced"
            else:
                if base_version:
                    raise AgentNoteError("stale_version")
                code = "created"
            target.parent.mkdir(exist_ok=True)
            _atomic_write(target, data)
        return category, code, version_of(data), len(data)

    def append(self, path, text):
        """Acrescenta ao fim de um registro, ou cria. Devolve (categoria, código, versão, bytes)."""
        category, target = self.target(path, append=True)
        addition = _encode(text)
        with self._locked():
            old = target.read_bytes() if target.exists() else b""
            separator = b"" if not old or old.endswith(b"\n") else b"\n"
            data = old + separator + addition
            if not data.endswith(b"\n"):
                data += b"\n"
            _check_content(data)
            target.parent.mkdir(exist_ok=True)
            _atomic_write(target, data)
        return category, ("appended" if old else "created"), version_of(data), len(data)

    def _save_history(self, target, old):
        """Cópia da versão anterior em `.historico/`, com hora UTC e versão no nome."""
        history = self.root / HISTORY_DIR / self.relative(target).split("/", 1)[1][:-3]
        history.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        _atomic_write(history / f"{stamp}-{version_of(old)}.md", old)


def _encode(text):
    if not isinstance(text, str):
        raise AgentNoteError("invalid_path")
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise AgentNoteError("too_large")
    return data


def _check_content(data):
    """Tamanho final e nenhuma chave do bloco do ciclo no front matter (ADR 0013 §3)."""
    if len(data) > MAX_BYTES:
        raise AgentNoteError("too_large")
    text = data.decode("utf-8").lstrip("﻿")
    lines, _ = mcp_cycle._front_matter_lines(text)
    if lines is None and text.splitlines() and text.splitlines()[0].strip() == "---":
        lines = text.splitlines()[1:]  # front matter sem fim: falha fechado
    if lines and any(mcp_cycle._looks_like_cycle_key(line) for line in lines):
        raise AgentNoteError("cycle_block_refused")


def _atomic_write(target, data):
    """Arquivo temporário oculto na mesma pasta, fsync, rename e fsync da pasta."""
    temporary = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    if hasattr(os, "O_DIRECTORY"):
        descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class _FolderLock:
    """Trava do processo e, no Linux, `flock` num arquivo dentro da pasta oculta."""

    def __init__(self, path):
        self.path = path
        self.handle = None

    def __enter__(self):
        _process_lock.acquire()
        try:
            if fcntl is not None:
                self.path.parent.mkdir(exist_ok=True)
                self.handle = open(self.path, "a+b")
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        except BaseException:
            _process_lock.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self.handle is not None:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
                self.handle.close()
        finally:
            _process_lock.release()
        return False
