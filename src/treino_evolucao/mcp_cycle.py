"""Estado do ciclo calculado a partir do routine_id e do bloco da nota do ciclo (ADR 0010).

O bloco é front matter plano no topo da nota do ciclo atual: linhas
`chave: valor` e listas `[A, B]` (ou linhas `- A` logo abaixo da chave, como o
Obsidian regrava). Cada `rotina_<letra>` aceita um id ou uma lista de ids: versões
alternativas da mesma ficha contam como ela. Só as chaves do ciclo são validadas;
as outras propriedades da nota são ignoradas. As regras da fila (quais fichas
alternam, quais são extras da semana e o que faz a semana contar) vêm do bloco,
nunca do código.

O mapa de rotinas (ids opacos do Hevy) não sai do servidor: `withhold_cycle_block`
tira o bloco antes de a nota ser servida, e o estado devolve só a letra da ficha.
Mensagens de erro citam o nome da chave, nunca o valor.
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

SAO_PAULO = "America/Sao_Paulo"
ROUTINE_PREFIX = "rotina_"
LIST_KEYS = ("fila_alternada", "extras_na_semana", "semana_conta_com")
SCALAR_KEYS = ("ciclo_inicio", "ciclo_semanas")
REQUIRED_KEYS = ("ciclo_inicio", "ciclo_semanas", "fila_alternada", "semana_conta_com")
_LABEL = re.compile(r"^[A-Za-z0-9]{1,8}$")
_KEY_LINE = re.compile(r"^([A-Za-z0-9_]+)\s*:(.*)$")

LEFT_OUT = ("> [Part of this note was left out: its front matter is cut or malformed, and it may "
            "hold routine ids.]\n")
_NOT_A_PROPERTY = ">*#[]{}!|`+-~=&%@"  # começo de texto Markdown ou de valor em fluxo
KEY_NAMES = (ROUTINE_PREFIX, *LIST_KEYS, *SCALAR_KEYS)
_SHOWN_KEY = re.compile(r"rotinas?|rotina_[a-z0-9]{1,8}|" + "|".join((*LIST_KEYS, *SCALAR_KEYS)))


def is_cycle_key(key: str) -> bool:
    return key in LIST_KEYS or key in SCALAR_KEYS or key.startswith(ROUTINE_PREFIX)


def _loose_key(line: str) -> str:
    """Chave em forma frouxa: sem indentação, `- ` ou aspas; hífen e espaço viram `_`."""
    text = line.strip()
    if text.startswith("- "):
        text = text[2:].strip()
    text = text.split(":", 1)[0].strip().strip("\"'").strip().lower()
    return re.sub(r"[\s-]+", "_", text)


def _looks_like_cycle_key(line: str) -> bool:
    """Linha que parece chave do ciclo, escrita certa ou não (falha fechado para os ids)."""
    if ":" not in line:
        return False
    key = _loose_key(line)
    return key.startswith("rotina") or is_cycle_key(key)


def _suspicious(line: str, restriction: bool = False) -> bool:
    """Linha que pode ter uma chave do ciclo, e portanto um id.

    Vale um nome do bloco com `_` (ou `\\_`, o escape do Markdown) em qualquer posição, ou uma
    chave frouxa atrás de símbolos.
    Numa nota de restrição, a chave frouxa não pode ter espaço: "Rotina A: sem stiff" é regra.
    """
    lowered = line.lower().replace("\\", "")
    if any(name in lowered for name in KEY_NAMES):
        return True
    start = next((index for index, char in enumerate(lowered) if char.isalnum()), len(lowered))
    if restriction:
        return lowered[start:].partition(":")[0].replace("-", "_").startswith(KEY_NAMES)
    return _looks_like_cycle_key(lowered[start:])


def _shown_key(line: str) -> str:
    """Nome da chave para a mensagem de erro; nunca um texto que possa conter um id.

    O rótulo aparece se tem o tamanho do de uma ficha (até 8 letras ou números).
    """
    key, written = _loose_key(line), line.partition(":")[0]
    if not _SHOWN_KEY.fullmatch(key):
        return "rotina"
    return written if written.lower() == key else key


def _strict_cycle_line(line: str) -> bool:
    match = _KEY_LINE.match(line.rstrip("\r\n"))
    return bool(match) and is_cycle_key(match.group(1))


def sao_paulo_tz():
    """Fuso de São Paulo; sem base tz (Windows sem tzdata), UTC-3 fixo (sem horário de verão desde 2019)."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(SAO_PAULO)
    except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError ou módulo ausente
        return timezone(timedelta(hours=-3), SAO_PAULO)


def local_date(moment: datetime) -> date:
    """Data local de São Paulo de um instante (sem fuso, lido como UTC), como nas visões."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(sao_paulo_tz()).date()


def today_sao_paulo(now: datetime | None = None) -> date:
    return local_date(now or datetime.now(timezone.utc))


def split_lines(text: str):
    """Linhas com o seu fim. Só `\\n` acaba uma linha; U+2028, U+0085 e `\\x0c` são texto."""
    return io.StringIO(text, newline="\n").readlines()


def _is_delimiter(line: str) -> bool:
    return line.removesuffix("\n").removesuffix("\r").rstrip(" \t") == "---"


def front_matter_end(lines):
    """Índice da primeira linha depois do front matter; 0 se ele nunca fecha; None sem ele.

    Abre na primeira linha do arquivo, depois de um BOM, se houver, e fecha na seguinte que
    também é `---` no começo da linha, com só espaços ou tabulações depois.
    """
    if not lines or not _is_delimiter(lines[0].removeprefix("\ufeff")):
        return None
    return next((index + 1 for index in range(1, len(lines)) if _is_delimiter(lines[index])), 0)


def starts_with_hyphens(text: str) -> bool:
    """True se a primeira linha é `---`, também recuado ou com outro espaço Unicode."""
    return (text.removeprefix("\ufeff").splitlines() or [""])[0].strip() == "---"


def may_open_block(text: str) -> bool:
    """True se a primeira linha só tem traços, fora espaços e caracteres invisíveis.

    Só `---` abre front matter, mas depois de `----` ou `—` também pode vir o bloco do ciclo.
    Um separador como `\\x0c` ou U+2028, antes ou depois dos traços, não os esconde.
    """
    for part in "".join(split_lines(text)[:1]).splitlines():
        kinds = {unicodedata.category(char) for char in part if not char.isspace()}
        if kinds - {"Cf"}:
            return kinds <= {"Pd", "Cf"}
    return False


def _front_matter_lines(text: str):
    """Linhas do front matter (sem os delimitadores) e o índice de fim, ou (None, 0)."""
    lines = split_lines(text)
    end = front_matter_end(lines)
    return (lines[1:end - 1], end) if end else (None, 0)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1].strip()
    return value


def _cycle_entries(lines):
    """[(chave, valor_bruto, itens_de_bloco, (início, fim))] só das chaves do ciclo."""
    entries = []
    index = 0
    while index < len(lines):
        match = _KEY_LINE.match(lines[index].rstrip("\r\n"))
        end = index + 1
        while end < len(lines) and (lines[end][:1] in (" ", "\t") or lines[end].lstrip().startswith("- ")):
            end += 1
        if match and is_cycle_key(match.group(1)):
            items = [line.strip()[2:] for line in lines[index + 1:end] if line.strip().startswith("- ")]
            entries.append((match.group(1), match.group(2).strip(), items, (index, end)))
        index = end
    return entries


def _is_simple(header) -> bool:
    """Só linhas em branco, comentários, propriedades, itens `- ` e linhas recuadas.

    Um `---` recuado, ou qualquer outra linha solta, pode ser texto da nota.
    """
    for line in header:
        text = line.strip()
        if text == "---":
            return False
        if (not text or text[0] == "#" or line[0] in " \t" or text in ("-", "]", "}")
                or text.startswith("- ")):
            continue
        if text[0] in _NOT_A_PROPERTY or not (": " in f"{text} " or ":\t" in text):
            return False
    return True


def _has_block(header, restriction: bool = False) -> bool:
    """True se o front matter fechado pode ter o bloco, e não só chaves em comentário."""
    found = [line for line in header if _suspicious(line, restriction)]
    return bool(found) and not (
        all(line.lstrip().startswith("#") for line in found) and _is_simple(header))


def withhold_cycle_block(text: str, restriction: bool = False):
    """(texto que pode ser servido, None | "cut" | "malformed"); a marca LEFT_OUT diz o que saiu.

    - Front matter fechado que pode ter o bloco: sai inteiro. Só fica sem a marca se é simples
      e o cálculo lê o bloco como válido.
    - Front matter que nunca fecha: não dá para saber onde o bloco acabaria, então tudo sai,
      da primeira linha suspeita em diante, com a marca.
    """
    lines = split_lines(text)
    end = front_matter_end(lines)
    if not end:
        first = next((index for index, line in enumerate(lines) if _suspicious(line, restriction)),
                     None) if may_open_block(text) else None
        if first is None:
            return text, None
        return "".join(lines[:first]) + "\n" + LEFT_OUT, "cut"
    header = lines[1:end - 1]
    if not _has_block(header, restriction):
        return text, None
    body = "".join(lines[end:]).lstrip("\r\n")
    try:
        if _is_simple(header) and parse_cycle_block(text):
            return body, None
    except BlockError:
        pass
    return LEFT_OUT + "\n" + body, "malformed"


def strip_cycle_block(text: str) -> str:
    """Só o texto de `withhold_cycle_block`."""
    return withhold_cycle_block(text)[0]


class BlockError(ValueError):
    """Bloco inválido; a mensagem cita só nomes de chave."""


@dataclass(frozen=True)
class CycleBlock:
    start: date
    planned_weeks: int
    alternating: tuple[str, ...]
    weekly_extras: tuple[str, ...]
    week_counts_with: tuple[str, ...]
    routines: dict  # routine_id -> letra (vários ids podem dar a mesma letra)


def _as_list(key, raw, items):
    if raw.startswith("[") and raw.endswith("]"):
        values = [_unquote(part) for part in raw[1:-1].split(",")]
    elif not raw and items:
        values = [_unquote(item) for item in items]
    elif not raw and not items:
        values = []
    else:
        raise BlockError(f"{key} must be a list like [A, B]")
    values = [value for value in values if value]
    for value in values:
        if not _LABEL.match(value):
            raise BlockError(f"{key} has an invalid routine label")
    if len(set(values)) != len(values):
        raise BlockError(f"{key} repeats a routine label")
    return tuple(values)


def _routine_ids(key, raw, items):
    """Ids de uma ficha: um id só, `[id1, id2]` ou linhas `- id` (versões da mesma ficha)."""
    if raw.startswith("["):
        if not raw.endswith("]"):
            raise BlockError(f"{key} must be an id or a list like [id1, id2]")
        values = [_unquote(part) for part in raw[1:-1].split(",")]
    elif raw:
        values = [_unquote(raw)]
    else:
        values = [_unquote(item) for item in items]
    values = [value for value in values if value]
    if not values:
        raise BlockError(f"{key} is empty")
    return values


def parse_cycle_block(text: str) -> CycleBlock | None:
    """Bloco do ciclo da nota bruta; None se não houver chave do ciclo; BlockError se inválido."""
    lines = split_lines(text)
    end = front_matter_end(lines)
    if not end:
        if may_open_block(text) and any(map(_suspicious, lines)):
            raise BlockError("front matter with cycle keys is not opened and closed with ---")
        return None
    lines = lines[1:end - 1]
    loose = [line for line in lines if _looks_like_cycle_key(line)]
    if not loose:
        if _has_block(lines):
            raise BlockError("cycle key names outside a key_name: value line")
        return None
    bad = sorted({_shown_key(line) for line in loose if not _strict_cycle_line(line)})
    if bad:
        raise BlockError("cycle keys must start the line, unquoted, as key_name: value: "
                         + ", ".join(bad))
    entries = _cycle_entries(lines)
    fields = {}
    for key, raw, items, _span in entries:
        if key in fields:
            raise BlockError(f"{_shown_key(key)} appears more than once")
        fields[key] = (raw, items)
    missing = [key for key in REQUIRED_KEYS if key not in fields]
    if missing:
        raise BlockError("missing keys: " + ", ".join(missing))
    try:
        start = date.fromisoformat(_unquote(fields["ciclo_inicio"][0]))
    except ValueError:
        raise BlockError("ciclo_inicio must be a YYYY-MM-DD date") from None
    try:
        planned = int(_unquote(fields["ciclo_semanas"][0]))
    except ValueError:
        raise BlockError("ciclo_semanas must be an integer") from None
    if planned < 1:
        raise BlockError("ciclo_semanas must be 1 or more")
    alternating = _as_list("fila_alternada", *fields["fila_alternada"])
    extras = _as_list("extras_na_semana", *fields.get("extras_na_semana", ("[]", [])))
    counts_with = _as_list("semana_conta_com", *fields["semana_conta_com"])
    if not alternating:
        raise BlockError("fila_alternada must list at least one routine")
    if set(alternating) & set(extras):
        raise BlockError("a routine is in both fila_alternada and extras_na_semana")
    labels = set(alternating) | set(extras)
    if not counts_with or not set(counts_with) <= labels:
        raise BlockError("semana_conta_com must list routines from fila_alternada or extras_na_semana")
    routines = {}
    for label in (*alternating, *extras):
        key = ROUTINE_PREFIX + label
        if key not in fields:
            raise BlockError(f"missing keys: {key}")
        for routine_id in _routine_ids(key, *fields[key]):
            owner = routines.get(routine_id)
            if owner is not None and owner != label:
                keys = sorted((ROUTINE_PREFIX + owner, key))
                raise BlockError(f"{keys[0]} and {keys[1]} share the same routine id")
            routines[routine_id] = label
    extra_keys = {_shown_key(key) for key in fields if key.startswith(ROUTINE_PREFIX)
                  and key[len(ROUTINE_PREFIX):] not in labels}
    if extra_keys:
        raise BlockError("routine keys without a queue entry: " + ", ".join(sorted(extra_keys)))
    return CycleBlock(start, planned, alternating, extras, counts_with, routines)


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def classify_sessions(block: CycleBlock, sessions, today: date):
    """Sessões do ciclo com a letra da ficha, em ordem, e quantas ficaram fora do bloco.

    `sessions`: [(date, seq, routine_id)]. Só entram as de ciclo_inicio até hoje; o id
    nunca sai daqui, só a letra. Devolve ([(date, letra)], [datas das sessões sem letra]).
    """
    # TODO(metodologia): a fila começa em ciclo_inicio; confirmar se deve vir do ciclo anterior.
    ordered = sorted(
        (row for row in sessions if row[0] is not None and block.start <= row[0] <= today),
        key=lambda row: (row[0], row[1] if row[1] is not None else 0),
    )
    labeled, unclassified = [], []
    for day, _seq, routine_id in ordered:
        label = block.routines.get(routine_id) if routine_id is not None else None
        if label is None:
            unclassified.append(day)
            continue
        labeled.append((day, label))
    return labeled, unclassified


def week_counts(block: CycleBlock, done) -> bool:
    """A semana conta quando tem todas as fichas de semana_conta_com."""
    return set(block.week_counts_with) <= set(done)


def compute_state(block: CycleBlock, sessions, today: date) -> dict:
    """Estado do ciclo. `sessions`: [(date, seq, routine_id)] na ordem em que foram feitos.

    Regras (todas vindas do bloco):
    - a fila alternada nunca zera: uma ficha da fila só avança a fila quando é a devida;
      repetição fora da vez e extras não mexem nela. Antes da primeira ficha da fila
      no ciclo, a devida é a primeira da lista;
    - a semana (segunda a domingo) conta quando tem todas as fichas de semana_conta_com;
    - na semana atual, com semana_conta_com cumprida, a próxima é o primeiro extra
      ainda não feito; sem isso, é a ficha devida da fila. Extras não passam de semana.
    """
    first_monday = _monday(block.start)
    current_monday = _monday(today)
    labeled, unclassified = classify_sessions(block, sessions, today)
    due = None
    weeks: dict = {}
    last = None
    for day, label in labeled:
        last = (day, label)
        weeks.setdefault(_monday(day), set()).add(label)
        if label in block.alternating:
            if due is None or label == due:
                position = block.alternating.index(label)
                due = block.alternating[(position + 1) % len(block.alternating)]
    if due is None:
        due = block.alternating[0]
    past_counted = sum(1 for monday, done in weeks.items()
                       if first_monday <= monday < current_monday and week_counts(block, done))
    done_now = weeks.get(current_monday, set())
    current_counts = week_counts(block, done_now)
    week_complete = False
    if current_counts:
        pending = [label for label in block.weekly_extras if label not in done_now]
        if pending:
            next_routine, next_rule = pending[0], "weekly_extra"
        else:
            # TODO(metodologia): semana com todas as fichas feitas; a próxima é a devida da fila.
            next_routine, next_rule, week_complete = due, "queue", True
    else:
        next_routine, next_rule = due, "queue"
    mesocycle_week = past_counted + 1
    order = {label: index for index, label in enumerate((*block.alternating, *block.weekly_extras))}
    return {
        "status": "ok",
        "last_session": {"date": last[0].isoformat(), "routine": last[1]} if last else None,
        "next_routine": next_routine,
        "next_routine_rule": next_rule,
        "queue_due": due,
        "mesocycle_week": mesocycle_week,
        "planned_weeks": block.planned_weeks,
        "beyond_planned_weeks": mesocycle_week > block.planned_weeks,
        "counted_weeks": past_counted + (1 if current_counts else 0),
        "current_week": {
            "start": current_monday.isoformat(),
            "done": sorted(done_now, key=lambda label: order[label]),
            "counts": current_counts,
            "complete": week_complete,
        },
        "unclassified_sessions": len(unclassified),
        "cycle_start": block.start.isoformat(),
        "computed_on": today.isoformat(),
    }


def rules_summary(block: CycleBlock) -> dict:
    """Regras do bloco sem os ids das rotinas."""
    return {
        "alternating": list(block.alternating),
        "weekly_extras": list(block.weekly_extras),
        "week_counts_with": list(block.week_counts_with),
    }
