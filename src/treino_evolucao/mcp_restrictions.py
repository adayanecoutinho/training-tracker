"""Leitura das notas de restrição e de ciclo a cada chamada, e a vigia da contagem (ADR 0009).

`read_constraints` relê o cofre e separa o que foi lido do que faltou, com o motivo.
`RestrictionWatch` compara a quantidade de restrições lidas com uma referência em memória,
para avisar quando há menos do que antes. As notas chegam arquivo por arquivo, e uma
renomeação pode mostrar as duas versões, ou nenhuma, por instantes: por isso uma quantidade
maior só vira referência depois de uma releitura agendada pelo próprio processo.
O log leva só contagens e códigos, nunca nome nem caminho de nota.
"""

import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from . import mcp_notes

RECHECK_SECONDS = 120
REASONS = {
    "unreadable": "unreadable: the server has no access to it",
    "too_large": "too_large: larger than the size limit for a note",
    "not_utf8": "not_utf8: the text is not UTF-8",
    "empty": "empty: no text besides front matter and headings",
    "incomplete": "incomplete: the front matter never closes, so the file may be cut; the text "
                  "that was read is served, except a part that the note marks as left out",
    "malformed": "malformed: the front matter with the cycle block is malformed and was left out, "
                 "as the note marks; the text after it is served",
    "withheld": "withheld: the front matter is cut or malformed and may hold routine ids, and no "
                "other text is left to serve",
    "not_found": "not_found: it was listed but was gone when it was read",
    "outside_vault": "outside_vault: a link to a place that is not served",
    "bad_name": "bad_name: the file name is not UTF-8, so the note cannot be served",
}

log = logging.getLogger("treino_evolucao.restrictions")


def setup_log():
    """Handler próprio em stderr, como em `mcp_agent_notes.setup_log`."""
    if not any(getattr(handler, "_treino_restrictions", False) for handler in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._treino_restrictions = True
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def note_uri(relative):
    """URI da nota. Num nome fora de UTF-8, os bytes do nome vão codificados com `%`."""
    name = relative if mcp_notes.servable_name(relative) else os.fsencode(relative)
    return f"{mcp_notes.URI_PREFIX}{quote(name)}"


@dataclass(frozen=True)
class Unavailable:
    relative: str  # com "/" no fim quando é uma pasta que não abriu
    code: str
    role: str | None  # None: uma pasta onde pode morar uma restrição

    def entry(self):
        return {"uri": note_uri(self.relative), "reason": REASONS[self.code]}


@dataclass
class Constraints:
    notes: list = field(default_factory=list)  # tudo que foi listado, para o estado do ciclo
    restrictions: list = field(default_factory=list)  # [(nota, entrada da resposta)]
    current_cycle: list = field(default_factory=list)
    unavailable: list = field(default_factory=list)

    @property
    def count(self):
        return len(self.restrictions)

    @property
    def complete(self):
        """False quando pode haver uma restrição que não foi lida, ou não inteira.

        Nota vazia é nota ausente. A incompleta e a malformada contam em `count`, mas não valem
        como abertas: um arquivo cortado sugere envio em andamento.
        """
        return all(item.role == "current_cycle" or item.code == "empty"
                   for item in self.unavailable)


def missed_with_role(missed, root):
    """Do que a listagem não pôde servir, só o que é, ou pode conter, restrição ou ciclo."""
    found = []
    for relative, code in missed:
        is_folder = not relative or relative.endswith("/")
        # "x": a origem física vale para o que está dentro da pasta.
        path = Path(root) / relative / "x" if is_folder else Path(root) / relative
        names = mcp_notes.name_guesses(relative)
        area = mcp_notes.note_area(names[0])
        role = None if is_folder else next(filter(None, map(mcp_notes.note_role, names)), None)
        if area in mcp_notes.NO_ROLE_AREAS or (role is None and not is_folder):
            continue
        try:
            if mcp_notes.in_agent_folder(path, root):
                continue
        except RuntimeError:  # laço de links: não dá para saber de onde é, então avisa
            pass
        if is_folder and area in mcp_notes.CYCLE_ONLY_AREAS:
            role = "current_cycle"
        found.append(Unavailable(relative, code, role))
    return found


def cycle_missing(unavailable):
    """True quando uma nota do ciclo, ou uma pasta onde ela pode morar, não pôde ser lida."""
    return any(item.role != "restrictions" and item.code not in ("empty", "incomplete")
               for item in unavailable)


def read_constraints(root):
    """Relê o cofre. Uma nota que falha entra em `unavailable` e não derruba as outras.

    A incompleta e a de bloco malformado são servidas e também entram em `unavailable`.
    """
    missed = []
    result = Constraints(notes=mcp_notes.allowed_notes(root, missed))
    result.unavailable = missed_with_role(missed, root)
    for note in result.notes:
        role = mcp_notes.note_role_of(note, root)
        if role is None:
            continue
        doubts = []
        try:
            text = mcp_notes.read_note(note, root, doubts=doubts)
            entry = {"uri": note_uri(note.relative), "updated": note.updated, "text": text}
        except FileNotFoundError:
            code = "not_found"
        except UnicodeDecodeError:
            code = "not_utf8"
        except mcp_notes.WithheldNoteError:
            code = "withheld"
        except mcp_notes.EmptyNoteError:
            code = "empty"
        except OSError:
            code = "unreadable"
        else:
            getattr(result, role).append((note, entry))
            result.unavailable += [Unavailable(note.relative, doubt, role) for doubt in doubts]
            continue
        result.unavailable.append(Unavailable(note.relative, code, role))
    return result


def start_timer(delay, action):
    """Agenda numa thread daemon: não impede o processo de encerrar."""
    timer = threading.Timer(delay, action)
    timer.daemon = True
    timer.start()


class RestrictionWatch:
    """Referência de quantas restrições já foram lidas neste processo.

    - A quantidade da partida só pode baixar uma vez: na releitura agendada por `start`, se
      ela abriu tudo. Aí agenda mais uma, que vê uma quantidade maior sem depender de chamada.
      Se essa releitura não abriu tudo, ou falhou, a referência não desce mais: na dúvida, o
      servidor avisa em vez de esconder uma perda.
    - Uma quantidade maior fica pendente e só vira referência se a releitura agendada para
      ela, RECHECK_SECONDS depois, ainda a encontrar sem leitura menor no intervalo.
    - Depois de confirmada, a referência não desce. Só a releitura agendada confirma: uma
      chamada comum compara e avisa, para uma perda nunca virar a referência sem aviso.

    Uma trava cobre leitura e comparação, para uma leitura lenta não passar na frente de
    outra mais nova. `clock` e `schedule` existem para os testes.
    """

    def __init__(self, read, clock=None, schedule=None):
        self._read = read
        self._clock = clock or time.monotonic
        self._schedule = schedule or start_timer
        self._lock = threading.Lock()
        self._pending = {}  # quantidade maior que a referência -> quando confirmar
        self._retrying = False
        self._logged = None  # último `recheck_incomplete`, para não repetir a mesma linha
        self.reference = 0
        try:
            self.reference = read().count
        except Exception as error:  # noqa: BLE001 - a partida não pode cair
            log.warning("restrictions_event code=start_read_failed error=%s",
                        type(error).__name__)

    def start(self):
        """Agenda a releitura da partida. Os pontos de entrada do servidor chamam uma vez."""
        with self._lock:
            self._arm(start=self.reference)

    def read(self):
        """(leitura, referência se há menos restrições do que ela, senão None)."""
        with self._lock:
            result = self._read()
            self._observe(result.count)
            return result, self.reference if result.count < self.reference else None

    def _arm(self, start=None):
        due = self._clock() + RECHECK_SECONDS
        self._schedule(RECHECK_SECONDS, lambda: self._recheck(due, start))
        return due

    def _retry(self):
        if not self._retrying:  # uma fila só de novas tentativas
            self._retrying = True
            self._schedule(RECHECK_SECONDS, self._recheck)

    def _observe(self, count):
        self._pending = {level: due for level, due in self._pending.items()
                         if self.reference < level <= count}
        if count > self.reference and count not in self._pending:
            self._pending[count] = self._arm()

    def _recheck(self, due=None, start=None):
        """Releitura agendada. `due` é o prazo que ela confere; None é uma nova tentativa.

        `start` é a quantidade da partida, só na primeira releitura: se uma quantidade maior
        já foi confirmada, a referência é outra e não desce.
        """
        with self._lock:
            if due is None:
                self._retrying = False
                due = self._clock()
            try:
                result = self._read()
            except Exception as error:  # noqa: BLE001 - registra e tenta de novo
                log.warning("restrictions_event code=recheck_failed error=%s",
                            type(error).__name__)
                self._retry()
                return
            ripe = [level for level, when in self._pending.items() if when <= due]
            confirmed = [level for level in ripe if level <= result.count]
            lost = len(confirmed) < len(ripe)
            fewer = start == self.reference and result.count < start
            if result.complete:
                self._logged = None
            elif (lost or fewer) and self._logged != (result.count, self.reference):
                self._logged = (result.count, self.reference)
                log.warning("restrictions_event code=recheck_incomplete read=%d reference=%d",
                            *self._logged)
            if lost and not result.complete:
                self._retry()
            if fewer and result.complete:
                log.warning("restrictions_event code=fewer_since_start read=%d start=%d",
                            result.count, start)
                self.reference = result.count
                self._arm()
            if confirmed:
                self.reference = max(self.reference, *confirmed)
            self._observe(result.count)
