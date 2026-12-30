"""Painel de evolução (`treino painel`, ADR 0015): uma página HTML estática.

Lê só visões, com o papel treino_painel (TREINO_PAINEL_DATABASE_URL, nunca a
DATABASE_URL de administração), e grava um único `index.html` autocontido:
stdlib, SVG e CSS embutidos, sem JavaScript e sem nenhum pedido externo, com a
CSP numa meta tag. A escrita é atômica (arquivo temporário na mesma pasta e
rename), então quem lê nunca vê meia página e uma falha deixa a de ontem.

A ordem segue as perguntas da tela: no topo, os avisos (sync velho, última sessão
há mais de 3 dias) e o calendário de consistência (12 semanas fechadas e a atual,
parcial; um quadrado por dia de força, com a letra da ficha, e um ponto por esporte
de cardio; a manchete conta as semanas do ciclo atual com A + B, emenda 2) e o
estado do ciclo (semana do mesociclo, próximo treino), ambos do mcp_cycle sobre a
nota do ciclo em TREINO_PAINEL_CYCLE_NOTE, com a proposta do próximo treino do plano
vivo em TREINO_PAINEL_LIVING_PLAN (emenda 3); logo depois, a progressão (só máquina e barra, decisão 8, com as quedas marcadas em
texto); então o volume semanal por músculo (a única visão de séries por
músculo), os últimos 7/30/90 dias e o cardio por esporte, recolhido. No celular
e no tablet é uma coluna nessa ordem; no computador, uma grade de colunas.
Cada bloco diz "dados até <data>" pela linha mais recente da sua visão. Datas
são as locais de São Paulo, como nas visões.

Com --exigir-fresco (o job usa), sai com código 3 quando o último sync do Hevy
tem mais de dois dias, depois de gravar a página. A saída só diz sucesso ou
falha e a contagem de linhas, nunca valores.
"""

import argparse
import html
import os
import re
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import mcp_data
from .env import ROOT, load_env
from . import mcp_agent_notes, mcp_cycle
from .mcp_cycle import today_sao_paulo
from .mcp_ids import hide_ids

URL_VAR = "TREINO_PAINEL_DATABASE_URL"
DEFAULT_OUT = ROOT / "data" / "painel"
WINDOWS = (7, 30, 90)
DEFAULT_WINDOW = 30
TOP_EXERCISES = 5
TOP_FREQUENT = 3
GRID_WEEKS = 12
PROGRESSION_DAYS = 182
PROGRESSION_ROWS = 8
# Calendário: semanas fechadas (segunda a domingo) antes da atual, que aparece parcial.
CALENDAR_WEEKS = 12
# Nota do ciclo atual (emenda 2 do ADR 0015): caminho de um arquivo .md, montado só
# leitura. Só o bloco do ciclo é lido (mcp_cycle); a página mostra letras, nunca ids.
# O caminho é usado inteiro, com espaços, e nunca sai em log.
CYCLE_NOTE_VAR = "TREINO_PAINEL_CYCLE_NOTE"
# Meta de séries efetivas por músculo e semana (emenda 2 do ADR 0015): chaves planas
# `meta_series_<músculo>: <inteiro>` no front matter da nota de volume semanal da
# metodologia, lida em tempo de execução. A meta é um mínimo: abaixo dela ou atingida. Mesmo molde da nota do ciclo: arquivo .md numa
# pasta montada só leitura, caminho usado inteiro e nunca em log. É referência, nunca alerta.
TARGETS_NOTE_VAR = "TREINO_PAINEL_VOLUME_NOTE"
# Plano vivo do agente de treino (emenda 3 do ADR 0015): o PLAN_FILE que o MCP lê na
# pasta TREINO_AGENT_DIR (ADR 0013), por um arquivo .md numa pasta montada só
# leitura; caminho usado inteiro e nunca em log. Só a seção sob PLAN_HEADING vai à página,
# escapada, com a data de modificação do arquivo; sem ela, PLAN_EMPTY.
PLAN_NOTE_VAR = "TREINO_PAINEL_LIVING_PLAN"
PLAN_HEADING = "## Proposta para o próximo treino"
PLAN_EMPTY = "Sem proposta registrada para o próximo treino."
PLAN_FILE = mcp_agent_notes.PLAN_NAME
PLAN_MAX_BYTES = mcp_agent_notes.MAX_BYTES  # o mesmo teto de escrita do agente
PLAN_MAX_CHARS = 1200
PLAN_MAX_LINES = 24
_HEADING = re.compile(r"^(#{1,6})[ \t]")
_SUBHEADING = re.compile(r"^#+\s*")
TARGET_PREFIX = "meta_series_"
_TARGET_LINE = re.compile(r"^meta_series_([a-z_]+)\s*:(.*)$")
MAX_SYNC_AGE = timedelta(days=2)
STALE_EXIT = 3
# Aviso de dados atrasados no topo: a sessão mais recente (força ou cardio) tem mais
# do que estes dias. Só a página avisa; o código de saída segue o sync (MAX_SYNC_AGE).
LATE_SESSION_DAYS = 3
# Decisão 8: lista de permissão. Um nome canônico só entra quando todas as linhas dele
# têm um destes equipamentos; halteres, vazio ou desconhecido ficam de fora.
ALLOWED_EQUIPMENT = frozenset({"machine", "barbell"})
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"

# Tipos de esporte do Strava em pt-BR ou sigla conhecida; um tipo novo cai no nome cru,
# separado em palavras ("NewSportType" vira "New sport type").
SPORTS = {"Run": "Corrida", "TrailRun": "Trilha", "VirtualRun": "Corrida indoor",
          "Ride": "Pedal", "VirtualRide": "Pedal indoor", "EBikeRide": "Pedal elétrico",
          "MountainBikeRide": "Mountain bike", "EMountainBikeRide": "Mountain bike elétrica",
          "GravelRide": "Pedal no cascalho", "Walk": "Caminhada", "Hike": "Caminhada na trilha",
          "Swim": "Natação", "Rowing": "Remo", "VirtualRow": "Remo indoor",
          "Elliptical": "Elíptico", "StairStepper": "Escada",
          "HighIntensityIntervalTraining": "HIIT", "WeightTraining": "Musculação",
          "Workout": "Treino", "Crossfit": "CrossFit", "Yoga": "Ioga", "Pilates": "Pilates",
          "RockClimbing": "Escalada", "Soccer": "Futebol", "Tennis": "Tênis",
          "TableTennis": "Tênis de mesa", "Badminton": "Badminton", "Squash": "Squash",
          "Pickleball": "Pickleball", "Racquetball": "Raquetebol", "Golf": "Golfe",
          "Surfing": "Surfe", "Kitesurf": "Kitesurfe", "Windsurf": "Windsurfe",
          "StandUpPaddling": "Stand-up paddle", "Kayaking": "Caiaque", "Canoeing": "Canoagem",
          "Sail": "Vela", "AlpineSki": "Esqui", "BackcountrySki": "Esqui fora de pista",
          "NordicSki": "Esqui nórdico", "Snowboard": "Snowboard",
          "Snowshoe": "Caminhada com raquetes de neve", "IceSkate": "Patinação no gelo",
          "InlineSkate": "Patins", "RollerSki": "Rollerski", "Skateboard": "Skate",
          "Wheelchair": "Cadeira de rodas", "Handcycle": "Handbike", "Velomobile": "Velomóvel"}
# Cor fixa por esporte (nunca pelo ranking do período); o que não está aqui usa "other".
SPORT_COLORS = {"Run": "run", "TrailRun": "run", "VirtualRun": "run", "Ride": "ride",
                "VirtualRide": "ride", "EBikeRide": "ride", "MountainBikeRide": "ride",
                "EMountainBikeRide": "ride", "GravelRide": "ride", "Walk": "walk", "Hike": "walk",
                "Swim": "swim"}
# Grupos musculares do Hevy em pt-BR; um grupo novo cai no nome cru, sem sublinhado.
MUSCLES = {"abdominals": "Abdômen", "abductors": "Abdutores", "adductors": "Adutores",
           "biceps": "Bíceps", "calves": "Panturrilhas", "cardio": "Cardio", "chest": "Peito",
           "forearms": "Antebraços", "full_body": "Corpo inteiro", "glutes": "Glúteos",
           "hamstrings": "Posteriores da coxa", "lats": "Dorsais", "lower_back": "Lombar",
           "neck": "Pescoço", "other": "Outros", "quadriceps": "Quadríceps",
           "shoulders": "Ombros", "traps": "Trapézio", "triceps": "Tríceps",
           "upper_back": "Costas (parte alta)"}
WEEKDAYS = (("S", "segunda"), ("T", "terça"), ("Q", "quarta"), ("Q", "quinta"),
            ("S", "sexta"), ("S", "sábado"), ("D", "domingo"))


class ConfigError(RuntimeError):
    """Configuração ausente; a mensagem nunca contém a URL."""


def connect_readonly():
    import psycopg

    load_env()
    url = os.environ.get(URL_VAR, "").strip()
    if not url:
        raise ConfigError(f"{URL_VAR} não definida (URL do papel treino_painel)")
    conn = psycopg.connect(url, connect_timeout=10)
    conn.read_only = True
    conn.execute("SET statement_timeout = '10s'")
    return conn


# ---------------------------------------------------------------- leitura

def _max_date(conn, view):
    return _as_date(conn.execute(f"SELECT max(date) FROM {view}").fetchone()[0])


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def allowed_exercises(rows):
    """Nomes canônicos em que todas as linhas têm equipamento permitido (decisão 8)."""
    seen = defaultdict(set)
    for name, equipment in rows:
        seen[name].add(equipment)
    return {name for name, kinds in seen.items() if kinds and kinds <= ALLOWED_EQUIPMENT}


def week_start(day):
    return day - timedelta(days=day.weekday())


def calendar_weeks(today):
    """Segundas das semanas do calendário: as fechadas, da mais antiga, e por último a atual."""
    current = week_start(today)
    return [current - timedelta(weeks=CALENDAR_WEEKS - i) for i in range(CALENDAR_WEEKS + 1)]


def load_cycle(path=None):
    """Bloco do ciclo da nota em `path` (ou na variável); nunca levanta.

    Devolve {"status": "ok", "block": ...} ou {"status": not_configured | invalid_block |
    unavailable}. Nenhuma mensagem cita o caminho nem o texto da nota.
    """
    if path is None:
        load_env()
        path = os.environ.get(CYCLE_NOTE_VAR, "")
    if not str(path).strip():
        return {"status": "not_configured"}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"status": "unavailable"}
    try:
        block = mcp_cycle.parse_cycle_block(text)
    except mcp_cycle.BlockError:
        return {"status": "invalid_block"}
    if block is None:
        return {"status": "not_configured"}
    return {"status": "ok", "block": block}


def parse_targets(text):
    """Metas por músculo do front matter; None sem chave de meta; BlockError se inválido.

    Falha fechada: músculo fora dos grupos do Hevy (os de v_daily_volume_by_muscle),
    valor que não é inteiro positivo, chave repetida, chave indentada, entre aspas ou com
    hífen, ou front matter sem fechamento invalidam o bloco inteiro.
    """
    def looks_like(line):
        key = re.sub(r"[\s\-\"']+", "_", line.split(":", 1)[0]).strip("_").lower()
        return key.startswith("meta_series")

    lines, _end = mcp_cycle._front_matter_lines(text)
    if lines is None:
        all_lines = text.splitlines()
        if all_lines and all_lines[0].strip() == "---" and any(looks_like(x) for x in all_lines):
            raise mcp_cycle.BlockError("front matter with target keys is not closed")
        return None
    targets = {}
    for line in lines:
        if not looks_like(line):
            continue
        match = _TARGET_LINE.match(line.rstrip("\r\n"))
        if not match:
            raise mcp_cycle.BlockError("target keys must start the line as meta_series_<muscle>: N")
        muscle, raw = match.group(1), match.group(2).strip()
        if muscle not in MUSCLES:
            raise mcp_cycle.BlockError("unknown muscle in a target key")
        if muscle in targets:
            raise mcp_cycle.BlockError("a target key appears more than once")
        if not re.fullmatch(r"\d+", raw) or int(raw) < 1:
            raise mcp_cycle.BlockError("a target must be a positive integer")
        targets[muscle] = int(raw)
    return targets or None


def load_targets(path=None):
    """Metas por músculo da nota em `path` (ou na variável); nunca levanta.

    Devolve {"status": "ok", "targets": {músculo: séries}} ou {"status": not_configured |
    unavailable | invalid_block}. Nenhuma mensagem cita o caminho nem o texto da nota.
    """
    if path is None:
        load_env()
        path = os.environ.get(TARGETS_NOTE_VAR, "")
    if not str(path).strip():
        return {"status": "not_configured"}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"status": "unavailable"}
    try:
        targets = parse_targets(text)
    except mcp_cycle.BlockError:
        return {"status": "invalid_block"}
    if targets is None:
        return {"status": "not_configured"}
    return {"status": "ok", "targets": targets}


def plan_section(text):
    """Texto sob o título fixo PLAN_HEADING até o próximo título de nível 1 ou 2; None sem ele.

    O título casa inteiro (espaços no fim à parte): "### Proposta..." ou "## Proposta ...
    (rascunho)" não contam. Dentro de um bloco de código cercado nada é título.
    """
    lines = text.splitlines()
    fence = False
    start = None
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        heading = _HEADING.match(line)
        if start is None:
            if line.rstrip() == PLAN_HEADING:
                start = index + 1
        elif heading and len(heading.group(1)) <= 2:
            return "\n".join(lines[start:index]).strip("\n")
    if start is None:
        return None
    return "\n".join(lines[start:]).strip("\n")


def clip_plan(text):
    """Corta a proposta em PLAN_MAX_LINES linhas e PLAN_MAX_CHARS caracteres, com reticências."""
    lines = [line.rstrip() for line in text.splitlines()]
    clipped = len(lines) > PLAN_MAX_LINES
    text = "\n".join(lines[:PLAN_MAX_LINES])
    if len(text) > PLAN_MAX_CHARS:
        text = text[:PLAN_MAX_CHARS].rstrip()
        clipped = True
    return (text.rstrip() + "…") if clipped else text


def load_plan(path=None):
    """Proposta do próximo treino no plano vivo em `path` (ou na variável); nunca levanta.

    Devolve {"status": "ok", "text": ..., "updated": datetime UTC} ou {"status":
    not_configured | unavailable | no_section | empty}. Nenhuma mensagem cita o caminho
    nem o texto da nota.
    """
    if path is None:
        load_env()
        path = os.environ.get(PLAN_NOTE_VAR, "")
    if not str(path).strip():
        return {"status": "not_configured"}
    try:
        note = Path(path)
        if note.is_symlink() or not note.is_file():
            return {"status": "unavailable"}
        with note.open("rb") as handle:
            data = handle.read(PLAN_MAX_BYTES + 1)
        stamp = note.stat().st_mtime
        if len(data) > PLAN_MAX_BYTES:
            return {"status": "unavailable"}
        text = hide_ids(data.decode("utf-8"))  # antes de separar a seção e de cortar
    except (OSError, UnicodeDecodeError, ValueError):
        return {"status": "unavailable"}
    section = plan_section(text.replace("\r\n", "\n").replace("\r", "\n"))
    if section is None:
        return {"status": "no_section"}
    if not section.strip():
        return {"status": "empty"}
    updated = datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0)
    return {"status": "ok", "text": clip_plan(section.strip()), "updated": updated}


def collect_cycle(conn, cycle, today):
    """Estado do ciclo pela mesma conta do MCP (compute_state); falha vira `unavailable`."""
    if cycle.get("status") != "ok":
        return {"status": cycle.get("status", "not_configured")}
    block = cycle["block"]
    try:
        sessions, through = mcp_data.cycle_sessions(conn, block.start, today)
    except Exception:  # noqa: BLE001 - sem o grant ou com o banco fora, a página sai sem ciclo
        # Uma consulta negada aborta a transação; desfaz para o commit de saída não falhar.
        try:
            getattr(conn, "rollback", lambda: None)()
        except Exception:  # noqa: BLE001 - a página ainda sai sem o ciclo
            pass
        return {"status": "unavailable"}
    labeled, unclassified = mcp_cycle.classify_sessions(block, sessions, today)
    letters = defaultdict(list)
    for day, label in labeled:
        if label not in letters[day]:
            letters[day].append(label)
    return {"status": "ok", "block": block, "state": mcp_cycle.compute_state(block, sessions, today),
            "letters": dict(letters), "unclassified_days": set(unclassified),
            "through": _as_date(through), "rows": len(sessions)}


def collect(conn, today, now, cycle=None, targets=None, plan=None):
    """Tudo o que a página mostra, lido só das visões e colunas do papel treino_painel."""
    data = {"today": today, "rows": 0, "targets": targets or {"status": "not_configured"},
            "plan": plan or {"status": "not_configured"}}

    windows = {}
    for days in WINDOWS:
        # Lista inteira (até o limite da ferramenta) e corte em Python: o top por sessões
        # não pode depender do corte por séries.
        totals = mcp_data.period_totals(conn, today - timedelta(days=days - 1), today,
                                        limit=mcp_data.MAX_TOTAL_ROWS)
        windows[days] = totals
        data["rows"] += len(totals["exercises"]) + len(totals["muscles"]) + len(totals["cardio"])
    data["windows"] = windows
    data["through_volume"] = _max_date(conn, "v_daily_exercise_volume")

    weeks = calendar_weeks(today)
    data["calendar_weeks"] = weeks
    # Dias de força: cobre o calendário e a maior janela; dois treinos no mesmo dia contam 1.
    since = min(weeks[0], today - timedelta(days=max(WINDOWS) - 1))
    strength = conn.execute(
        "SELECT DISTINCT date FROM v_daily_exercise_volume WHERE date >= %s AND date <= %s "
        "ORDER BY date", [since, today]).fetchall()
    data["strength_days"] = {_as_date(d) for (d,) in strength}
    data["rows"] += len(strength)

    first_week = week_start(today) - timedelta(weeks=GRID_WEEKS - 1)
    grid = conn.execute(
        "SELECT week_start, muscle, effective_sets FROM v_weekly_volume_by_muscle "
        "WHERE week_start >= %s ORDER BY week_start, muscle", [first_week]).fetchall()
    data["grid"] = [(_as_date(w), m, s) for w, m, s in grid]
    # Da mais antiga para a atual (parcial, última coluna), no mesmo sentido do calendário.
    data["grid_weeks"] = [first_week + timedelta(weeks=i) for i in range(GRID_WEEKS)]
    data["through_muscle"] = _max_date(conn, "v_daily_volume_by_muscle")
    data["rows"] += len(grid)

    allowed = allowed_exercises(conn.execute(
        "SELECT canonical_name, equipment FROM v_canonical_equipment").fetchall())
    progression = conn.execute(
        "SELECT date, canonical_name, best_e1rm, max_weight_kg FROM v_exercise_progression "
        "WHERE date >= %s ORDER BY date, canonical_name",
        [today - timedelta(days=PROGRESSION_DAYS)]).fetchall()
    series = defaultdict(list)
    for day, name, e1rm, heaviest in progression:
        if name in allowed:
            series[name].append((_as_date(day), e1rm, heaviest))
    ranked = sorted(series, key=lambda name: (-len(series[name]), name))[:PROGRESSION_ROWS]
    data["progression"] = [(name, series[name]) for name in ranked]
    data["through_progression"] = _max_date(conn, "v_exercise_progression")
    data["rows"] += len(progression)

    cardio = conn.execute(
        "SELECT date, sport_type, sessions, moving_minutes, km FROM v_daily_cardio_by_sport "
        "WHERE date >= %s AND date <= %s ORDER BY date, sport_type", [weeks[0], today]).fetchall()
    data["cardio"] = [(_as_date(d), sport, sessions, minutes, km)
                      for d, sport, sessions, minutes, km in cardio]
    data["through_cardio"] = _max_date(conn, "v_daily_cardio_by_sport")
    data["rows"] += len(cardio)

    last_sync = conn.execute("SELECT last_hevy_sync FROM v_hevy_sync_freshness").fetchone()[0]
    data["stale"] = is_stale(last_sync, now)
    # Por último: uma consulta negada (grant ausente) não aborta as leituras acima.
    data["cycle"] = collect_cycle(conn, cycle or {"status": "not_configured"}, today)
    data["rows"] += data["cycle"].get("rows", 0)
    return data


def is_stale(last_sync, now):
    """Sem sync registrado ou com o último há mais de dois dias."""
    if last_sync is None:
        return True
    if last_sync.tzinfo is None:
        last_sync = last_sync.replace(tzinfo=timezone.utc)
    return now - last_sync > MAX_SYNC_AGE


def last_session(data):
    """Data da sessão mais recente registrada, de força ou de cardio; None sem nenhuma."""
    days = [d for d in (data.get("through_volume"), data.get("through_cardio")) if d]
    return max(days, default=None)


def is_late(last, today):
    """A sessão mais recente tem mais de LATE_SESSION_DAYS dias (sem sessão não é atraso)."""
    return last is not None and (today - last).days > LATE_SESSION_DAYS


def week_verdict(cycle, monday, today):
    """Se a semana contou para o ciclo: True, False ou None (sem veredito).

    Primeiro as fichas: com todas as de semana_conta_com, "sim", como na manchete. Sem
    elas, fica sem veredito a semana com sessão fora do bloco (ela pode ter sido a ficha
    que falta) e a semana atual, que ainda não fechou; as demais, "não". Ciclo
    indisponível ou semana antes de ciclo_inicio também ficam sem veredito.
    """
    if cycle.get("status") != "ok":
        return None
    block = cycle["block"]
    if monday < week_start(block.start):
        return None
    days = [monday + timedelta(days=i) for i in range(7)]
    done = {label for day in days for label in cycle["letters"].get(day, [])}
    if mcp_cycle.week_counts(block, done):
        return True
    if any(day in cycle["unclassified_days"] for day in days):
        return None
    if monday == week_start(today):
        return None
    return False


def counts_label(block, sep=" + "):
    return sep.join(block.week_counts_with)


def target_position(value, target):
    """A meta é um mínimo: "abaixo da meta" quando menor, "meta atingida" quando igual ou maior."""
    return "abaixo da meta" if float(value or 0) < target else "meta atingida"


# ---------------------------------------------------------------- formatação

def esc(value):
    return html.escape(str(value), quote=True)


def num(value, digits=1):
    """Número em pt-BR: inteiro sem casa, senão uma casa com vírgula."""
    value = float(value or 0)
    if abs(value - round(value)) < 1e-9:
        return f"{round(value):d}"
    return f"{value:.{digits}f}".replace(".", ",")


def plural(value, one, many, digits=1):
    """"1 sessão", "2 sessões", "0 sessões", "1,5 séries"."""
    return f"{num(value, digits)} {one if float(value or 0) == 1 else many}"


def sets_and_sessions(row):
    return (f'{plural(row["effective_sets"], "série", "séries")} · '
            f'{plural(row["sessions"], "sessão", "sessões")}')


def day_label(value, year=True):
    if value is None:
        return "sem dados"
    return value.strftime("%d/%m/%Y" if year else "%d/%m")


def sport_label(sport):
    if sport in SPORTS:
        return SPORTS[sport]
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", str(sport))
    if not words:
        return str(sport)
    return " ".join([words[0]] + [w if w.isupper() else w.lower() for w in words[1:]])


def sport_color(sport):
    return SPORT_COLORS.get(sport, "other")


def muscle_label(muscle):
    return MUSCLES.get(muscle, str(muscle).replace("_", " ").capitalize())


def through(value):
    if value is None:
        return '<p class="through">Ainda sem dados</p>'
    return f'<p class="through">Dados até {esc(day_label(value))}</p>'


def sr(text):
    """Texto só para leitor de tela."""
    return f'<span class="sr">{esc(text)}</span>'


# ---------------------------------------------------------------- blocos

def sparkline(values, width=88, height=28):
    """Linha do tamanho de uma palavra, sem texto dentro do SVG (os números ficam em HTML)."""
    values = [float(v) for v in values]
    low, high = min(values), max(values)
    if high - low < 1e-9:
        low, high = low - 1, high + 1
    step = (width - 6) / (len(values) - 1)
    points = [(3 + i * step, height - 3 - (v - low) / (high - low) * (height - 6))
              for i, v in enumerate(values)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    last_x, last_y = points[-1]
    return (f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'aria-hidden="true" focusable="false"><polyline points="{path}"/>'
            f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="3"/></svg>')


CYCLE_UNAVAILABLE = {
    "not_configured": "A nota do ciclo atual não está configurada ou não tem o bloco do ciclo.",
    "invalid_block": "O bloco do ciclo na nota do ciclo atual é inválido.",
    "unavailable": "Não foi possível ler a nota do ciclo atual ou as sessões do ciclo.",
}


def cycle_headline(cycle, today):
    """Semanas fechadas do ciclo atual com as fichas de semana_conta_com (A + B)."""
    if cycle.get("status") != "ok":
        return ""
    block, state = cycle["block"], cycle["state"]
    closed = (week_start(today) - week_start(block.start)).days // 7
    need = esc(counts_label(block))
    extras = (f'; extras ({esc(", ".join(block.weekly_extras))}) não mudam a conta'
              if block.weekly_extras else "")
    note = (f'<p class="note">Conta as semanas fechadas, de segunda a domingo, desde o início do '
            f'ciclo em {esc(day_label(block.start))}, que tiveram {need}{extras}. A semana atual '
            f'fica fora da conta até fechar.</p>')
    if closed <= 0:
        return (f'<p class="headline"><strong>Primeira semana</strong> do ciclo: nenhuma semana '
                f'fechada ainda</p>{note}')
    hits = state["mesocycle_week"] - 1
    return (f'<p class="headline"><strong>{hits} de {closed}</strong> semanas do ciclo com '
            f'{need}</p>{note}')


def plan_html(text):
    """Proposta em HTML gerado aqui a partir do texto escapado: parágrafos, quebras de linha
    e listas simples com "- "; uma linha que começa com "#" (subtítulo dentro da seção)
    perde os sustenidos e vira parágrafo em negrito. Nenhum Markdown nem HTML da nota é
    interpretado."""
    blocks, para, items = [], [], []

    def flush():
        if para:
            blocks.append("<p>" + "<br>".join(para) + "</p>")
            para.clear()
        if items:
            blocks.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
            items.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
        elif stripped.startswith("#"):
            flush()
            title = _SUBHEADING.sub("", stripped).strip()
            if title:
                blocks.append(f'<p class="sub"><strong>{esc(title)}</strong></p>')
        elif stripped.startswith("- "):
            if para:
                flush()
            items.append(esc(stripped[2:].strip()))
        else:
            if items:
                flush()
            para.append(esc(stripped))
    flush()
    return "".join(blocks)


def screen_plan(plan):
    """Proposta do próximo treino, do plano vivo, com a data da última atualização."""
    head = '<h3>Proposta para o próximo treino</h3>'
    if not plan or plan.get("status") != "ok":
        return head + f'<p class="note">{esc(PLAN_EMPTY)}</p>'
    when = day_label(today_sao_paulo(plan["updated"]))
    return (head + f'<p class="note">Do plano vivo do agente de treino, atualizado em '
            f'{esc(when)}.</p><div class="plan">{plan_html(plan["text"])}</div>')


def screen_cycle(data):
    """Semana do mesociclo, próximo treino e última sessão, do compute_state (sem ids)."""
    cycle = data.get("cycle", {})
    head = '<section id="ciclo"><h2>Ciclo atual</h2>'
    if cycle.get("status") != "ok":
        reason = CYCLE_UNAVAILABLE.get(cycle.get("status"), CYCLE_UNAVAILABLE["unavailable"])
        return (head + f'<p class="empty">{esc(reason)} O calendário mostra só os dias.</p>'
                + screen_plan(data.get("plan")) + '</section>')
    block, state = cycle["block"], cycle["state"]
    beyond = " (além das semanas planejadas)" if state["beyond_planned_weeks"] else ""
    last = state["last_session"]
    last_text = (f'ficha {last["routine"]} em {day_label(date.fromisoformat(last["date"]))}'
                 if last else "nenhuma sessão do ciclo ainda")
    current = state["current_week"]
    done = ("feitas " + ", ".join(current["done"])) if current["done"] else "nenhuma ficha feita"
    missing = [x for x in block.week_counts_with if x not in current["done"]]
    need = counts_label(block)
    status = (f"{need} cumprida" if current["counts"] else
              f"falta {', '.join(missing)} para {need}")
    rows = (("Semana do mesociclo", f'{state["mesocycle_week"]} de {state["planned_weeks"]}{beyond}'),
            ("Próximo treino", f'ficha {state["next_routine"]}'),
            ("Última sessão", last_text),
            ("Esta semana", f'{done}; {status}'))
    items = "".join(f'<li><span>{label}</span><strong>{esc(value)}</strong></li>'
                    for label, value in rows)
    notes = []
    if state["unclassified_sessions"]:
        count = state["unclassified_sessions"]
        verb = "fica" if count == 1 else "ficam"
        notes.append(f'<p class="note">{esc(plural(count, "sessão", "sessões"))} sem ficha do '
                     f'bloco do ciclo {verb} fora da conta; uma semana com sessão assim e sem '
                     f'{esc(counts_label(block))} fica sem veredito no calendário, porque essa '
                     f'sessão pode ter sido a ficha que falta.</p>')
    return (head + through(cycle.get("through")) + f'<ul class="kv">{items}</ul>'
            + "".join(notes) + screen_plan(data.get("plan")) + '</section>')


def screen_calendar(data):
    weeks, today = data["calendar_weeks"], data["today"]
    strength = data["strength_days"]
    cardio = defaultdict(list)
    for day, sport, *_ in data["cardio"]:
        if sport not in cardio[day]:
            cardio[day].append(sport)
    dates = " · ".join(
        f"{label}: dados até {day_label(value)}" if value else f"{label}: ainda sem dados"
        for label, value in (("Força", data["through_volume"]), ("Cardio", data["through_cardio"])))
    dates = f'<p class="through">{esc(dates)}</p>'
    head = '<section id="consistencia"><h2>Consistência</h2>' + dates
    in_range = [d for d in strength if weeks[0] <= d <= today] + list(cardio)
    if not in_range:
        return head + '<p class="empty">Nenhum treino nas últimas 12 semanas.</p></section>'

    cycle = data.get("cycle", {})
    letters = cycle.get("letters", {}) if cycle.get("status") == "ok" else {}
    headline = cycle_headline(cycle, today)

    cols = "".join(f'<th scope="col"><span aria-hidden="true">{short}</span>{sr(full)}</th>'
                   for short, full in WEEKDAYS)
    rows = []
    for monday in weeks:
        current = monday == weeks[-1]
        cells, count = [], 0
        for i in range(7):
            day = monday + timedelta(days=i)
            classes, words = [], []
            if day > today:
                classes.append("fut")
                words.append("ainda não chegou")
            else:
                if day in strength or day in letters:
                    classes.append("f")
                    words.append("força")
                    count += 1
                words += [f"ficha {label}" for label in letters.get(day, [])]
                words += [sport_label(s) for s in cardio.get(day, [])]
            if day == today:
                classes.append("today")
                words.insert(0, "hoje")
            label = f'{WEEKDAYS[i][1]}, {day_label(day, False)}: {", ".join(words) or "sem treino"}'
            dots = "".join(f'<i class="dot c-{sport_color(s)}"></i>' for s in cardio.get(day, []))
            dots = f'<span class="dots" aria-hidden="true">{dots}</span>' if dots else ""
            cls = f' class="{" ".join(classes)}"' if classes else ""
            marks = "".join(letters.get(day, [])) if day <= today else ""
            marks = f'<b class="lt" aria-hidden="true">{esc(marks)}</b>' if marks else ""
            cells.append(f"<td{cls}>{sr(label)}{marks}{dots}</td>")
        week = esc(day_label(monday, False))
        if current:
            th = f'<th scope="row">{week}<small>parcial</small>{sr("semana atual")}</th>'
        else:
            th = f'<th scope="row">{week}</th>'
        cls = ' class="partial"' if current else ""
        verdict = ""
        if cycle.get("status") == "ok":
            counted = week_verdict(cycle, monday, today)
            if counted is None:
                verdict = f'<td class="v">{sr("sem conta do ciclo")}</td>'
            else:
                word = "sim" if counted else "não"
                verdict = (f'<td class="v"><span aria-hidden="true">{word}</span>'
                           f'{sr(("contou" if counted else "não contou") + " para o ciclo")}</td>')
        rows.append(f'<tr{cls}>{th}{"".join(cells)}<td class="n">{count}</td>{verdict}</tr>')

    sports = defaultdict(list)
    for day in sorted(cardio):
        for sport in cardio[day]:
            label = sport_label(sport)
            if label not in sports[sport_color(sport)]:
                sports[sport_color(sport)].append(label)
    legend = ('<ul class="legend"><li><span class="sw f" aria-hidden="true"></span>Força</li>'
              + "".join(f'<li><span class="sw dot c-{color}" aria-hidden="true"></span>'
                        f'{esc(", ".join(labels))}</li>' for color, labels in sports.items())
              + '<li><span class="sw today" aria-hidden="true"></span>Hoje</li></ul>')
    verdict_head = ""
    if cycle.get("status") == "ok":
        label = counts_label(cycle["block"], "+")
        verdict_head = (f'<th scope="col" class="vh"><span aria-hidden="true">{esc(label)}</span>'
                        f'{sr("a semana contou com " + counts_label(cycle["block"]))}</th>')
    return (head + headline
            + '<table class="cal"><caption class="sr">Calendário: uma linha por semana, de '
            'segunda a domingo, da mais antiga para a atual</caption>'
            f'<thead><tr><th scope="col">{sr("Semana de")}</th>{cols}'
            f'<th scope="col" class="dh"><span aria-hidden="true">Dias</span>{sr("dias de força")}</th>'
            f'{verdict_head}</tr></thead><tbody>{"".join(rows)}</tbody></table>{legend}</section>')


def window_panel(data, days):
    totals = data["windows"][days]
    exercises, muscles, cardio = totals["exercises"], totals["muscles"], totals["cardio"]
    first = data["today"] - timedelta(days=days - 1)
    strength_days = sum(1 for d in data["strength_days"] if first <= d <= data["today"])
    if not (exercises or muscles or cardio or strength_days):
        return '<p class="empty">Nada registrado nesta janela.</p>'
    sets = sum(float(r["effective_sets"] or 0) for r in exercises)
    minutes = sum(float(r["moving_minutes"] or 0) for r in cardio)
    km = sum(float(r["km"] or 0) for r in cardio)
    sessions = sum(float(r["sessions"] or 0) for r in cardio)
    cardio_text = (f'{num(minutes, 0)} min · {num(km)} km · '
                   f'{plural(sessions, "sessão", "sessões")}' if cardio else "nenhum")
    kv = (f'<ul class="kv"><li><span>Dias de força</span><strong>{strength_days}</strong></li>'
          f'<li><span>Séries efetivas</span><strong>{num(sets)}</strong></li>'
          f'<li><span>Cardio</span><strong>{esc(cardio_text)}</strong></li></ul>')
    top = exercises[:TOP_EXERCISES]
    ranked = "".join(f'<li><span>{esc(r["canonical_name"])}</span>'
                     f'<strong>{esc(sets_and_sessions(r))}</strong></li>' for r in top)
    parts = [kv, '<h3>O que mais fiz, por séries efetivas</h3>']
    parts.append(f'<ol class="kv">{ranked}</ol>' if top else
                 '<p class="empty">Nenhum exercício nesta janela.</p>')
    # O top por sessões não depende do corte por séries: um exercício frequente com poucas
    # séries continua visível aqui.
    shown = {r["canonical_name"] for r in top}
    frequent = [r for r in sorted(exercises, key=lambda r: (-float(r["sessions"] or 0),
                                                            r["canonical_name"]))
                if r["canonical_name"] not in shown][:TOP_FREQUENT]
    if frequent:
        parts.append('<h3>Mais frequentes, por sessões</h3><ul class="kv small">' + "".join(
            f'<li><span>{esc(r["canonical_name"])}</span>'
            f'<strong>{esc(sets_and_sessions(r))}</strong></li>' for r in frequent) + "</ul>")
    # Séries por músculo ficam só na grade semanal (#semanas): uma visão só.
    return "".join(parts)


def screen_window(data):
    radios = "".join(f'<input class="tab" type="radio" name="janela" id="j{days}"'
                     f'{" checked" if days == DEFAULT_WINDOW else ""}>' for days in WINDOWS)
    labels = "".join(f'<label for="j{days}">{days} dias</label>' for days in WINDOWS)
    panels = "".join(f'<div class="panel p{days}">{window_panel(data, days)}</div>'
                     for days in WINDOWS)
    return (f'<section id="janela"><h2>Últimos dias</h2>{through(data["through_volume"])}'
            f'{radios}<div class="seg">{labels}</div>{panels}</section>')


def heat_class(value, top):
    if not value:
        return "q0"
    return f"q{min(5, 1 + int(float(value) / top * 5 - 1e-9))}"


TARGET_MARKS = {"abaixo da meta": "", "meta atingida": " at"}


def muscle_grid(rows, weeks, targets=None):
    if not rows:
        return '<p class="empty">Nenhuma série nas últimas 12 semanas.</p>'
    cells = {(w, m): v for w, m, v in rows}
    totals = defaultdict(float)
    for (_, muscle), value in cells.items():
        totals[muscle] += float(value)
    muscles = sorted(totals, key=lambda m: (-totals[m], m))
    top = max(float(v) for v in cells.values()) or 1.0
    current = weeks[-1]
    head = "".join(
        f'<th scope="col" class="partial">{esc(day_label(w, year=False))}<small>parcial</small></th>'
        if w == current else f'<th scope="col">{esc(day_label(w, year=False))}</th>'
        for w in weeks)
    body = []
    for muscle in muscles:
        tds = []
        for w in weeks:
            value = cells.get((w, muscle))
            partial = " partial" if w == current else ""
            text = (esc(num(value)) if value else
                    '<span aria-hidden="true">–</span><span class="sr">0</span>')
            # Meta só nas semanas fechadas e só para músculo com chave: marca e texto, sem cor.
            mark = ""
            target = (targets or {}).get(muscle)
            if w != current and target is not None:
                where = target_position(value, target)
                mark = TARGET_MARKS[where]
                text += sr(f"{where} de {target}")
            tds.append(f'<td class="{heat_class(value, top)}{partial}{mark}">{text}</td>')
        body.append(f'<tr><th scope="row">{esc(muscle_label(muscle))}</th>{"".join(tds)}</tr>')
    ramp = "".join(f'<span class="sw q{i}"></span>' for i in range(1, 6))
    legend = ""
    if targets:
        legend = (' · <span class="sw at" aria-hidden="true"></span>traço embaixo: meta do '
                  'músculo atingida')
    return (target_summary(cells, muscles, weeks, targets)
            + '<p class="note">Deslize a tabela para ver as semanas anteriores.</p>'
            '<div class="scroll" tabindex="0" role="region" '
            'aria-label="Séries efetivas por músculo e semana">'
            '<table class="grid"><thead><tr><th scope="col">Músculo</th>'
            f'{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
            f'<p class="ramp">Menos <span aria-hidden="true">{ramp}</span> mais séries · a cor '
            f'é relativa ao maior valor da grade ({esc(plural(top, "série", "séries"))} numa '
            f'semana){legend}</p>')


def target_summary(cells, muscles, weeks, targets):
    """Última semana fechada contra a meta de cada músculo com chave, em texto."""
    if not targets or len(weeks) < 2:
        return ""
    closed = weeks[-2]
    groups = {"abaixo da meta": [], "meta atingida": []}
    for muscle in muscles:
        if muscle in targets:
            value = cells.get((closed, muscle))
            groups[target_position(value, targets[muscle])].append(
                f"{muscle_label(muscle)} ({num(value or 0)} de {targets[muscle]})")
    if not any(groups.values()):
        return ""
    items = "".join(f'<li><span>{name.capitalize()}</span>'
                    f'<strong>{esc(", ".join(names) or "nenhum")}</strong></li>'
                    for name, names in groups.items())
    return (f'<h3>Semana de {esc(day_label(closed, year=False))}, a última fechada, contra a '
            f'meta de cada músculo</h3><ul class="kv small band">{items}</ul>')


def screen_grid(data):
    return (f'<section id="semanas"><h2>Volume semanal por músculo</h2>'
            f'{through(data["through_muscle"])}'
            f'<p class="note">Séries efetivas por semana (segunda a domingo), últimas 12 semanas, '
            f'da mais antiga para a atual: principal conta 1, cada secundário 0,5, sem '
            f'aquecimento. A última coluna, tracejada, é a semana em curso e ainda está parcial. '
            f'{targets_note(data["targets"])}</p>'
            f'{muscle_grid(data["grid"], data["grid_weeks"], data["targets"].get("targets"))}'
            f'</section>')


TARGETS_UNAVAILABLE = {
    "not_configured": "Sem metas por músculo configuradas: a grade mostra só as séries.",
    "invalid_block": "O bloco de metas da nota de volume semanal é inválido: a grade mostra só "
                     "as séries.",
    "unavailable": "Não foi possível ler a nota de volume semanal: a grade mostra só as séries.",
}


def targets_note(targets):
    if targets.get("status") == "ok":
        return ("A meta de cada músculo vem da nota de volume semanal da metodologia e é "
                "referência; músculo sem meta mostra só as séries.")
    return TARGETS_UNAVAILABLE.get(targets.get("status"), TARGETS_UNAVAILABLE["unavailable"])


def progression_change(first, last):
    """Variação em % da primeira à última sessão e se ela é uma queda (mesmo limiar da seta)."""
    pct = (last - first) / first * 100 if first else 0.0
    return pct, pct < -0.05


def progression_row(name, points):
    """Linha do exercício e se ela é uma queda; a queda é dita em texto, não só por cor."""
    e1rm = [(day, float(v)) for day, v, _ in points if v is not None]
    if not e1rm:
        return "", False
    heaviest = max((float(h) for _, _, h in points if h is not None), default=None)
    (first_day, first), (last_day, last) = e1rm[0], e1rm[-1]
    count = plural(len(points), "sessão", "sessões")
    sub = count + (f" · carga máx. {num(heaviest)} kg" if heaviest is not None else "")
    if len(e1rm) == 1:
        return (f'<li><span class="name">{esc(name)}</span><small>{esc(sub)}</small>'
                f'<span class="val">{esc(num(last))} kg<small>e1RM</small></span></li>'), False
    pct, dropped = progression_change(first, last)
    arrow, sign = ("▲", "+") if pct > 0.05 else (("▼", "−") if dropped else ("■", "±"))
    story = (f"de {num(first)} kg em {day_label(first_day)} a {num(last)} kg em "
             f"{day_label(last_day)}")
    tag = '<span class="tag">queda</span>' if dropped else ""
    cls = ' class="drop"' if dropped else ""
    return (f'<li{cls}><span class="name">{esc(name)}{tag}</span>'
            f'<small>{esc(sub)}{sr(story)}</small>'
            f'{sparkline([v for _, v in e1rm])}'
            f'<span class="val">{esc(num(last))} kg<small><span aria-hidden="true">{arrow}</span> '
            f'{sign}{int(abs(pct) + 0.5)}%</small></span></li>'), dropped


def screen_progression(data):
    rows, drops = [], []
    for name, points in data["progression"]:
        row, dropped = progression_row(name, points)
        rows.append(row)
        if dropped:
            drops.append(name)
    shown = sum(1 for row in rows if row)
    rows = "".join(rows)
    body = (f'<ul class="prog">{rows}</ul>' if rows else
            '<p class="empty">Nenhum exercício de máquina ou barra nos últimos 6 meses.</p>')
    summary = ""
    if rows:
        # Descritivo: a variação, nunca um julgamento (sem cor de alarme).
        summary = (f'<p class="drops"><strong>{len(drops)} de {shown}</strong> '
                   f'com queda da primeira à última sessão'
                   + (f': {esc(", ".join(drops))}.' if drops else '.') + '</p>')
    return (f'<section id="progressao"><h2>Progressão por exercício</h2>'
            f'{through(data["through_progression"])}'
            f'<p class="note">Melhor e1RM (Epley) por sessão nos últimos 6 meses, em kg, e a '
            f'variação da primeira à última sessão. Só máquina e barra; halteres voltam depois '
            f'da normalização da carga por haltere.</p>{summary}{body}</section>')


def screen_cardio(data):
    month = data["windows"][30]["cardio"]
    if month:
        summary = '<ul class="kv">' + "".join(
            f'<li><span><i class="key c-{sport_color(r["sport_type"])}" aria-hidden="true"></i>'
            f'{esc(sport_label(r["sport_type"]))}</span><strong>'
            f'{esc(num(r["moving_minutes"], 0))} min · {esc(num(r["km"]))} km · '
            f'{esc(plural(r["sessions"], "sessão", "sessões"))}</strong></li>' for r in month) + "</ul>"
    else:
        summary = '<p class="empty">Sem cardio nos últimos 30 dias.</p>'
    # Recolhido por padrão (details sem JavaScript): os dias de cardio já estão no calendário.
    return (f'<section id="cardio"><h2>Cardio</h2>{through(data["through_cardio"])}'
            f'<p class="note">Os dias de cardio de cada semana são os pontos do '
            f'<a href="#consistencia">calendário</a>, com a cor do esporte.</p>'
            f'<details><summary>Cardio por esporte, últimos 30 dias</summary>'
            f'<p class="note">Minutos em movimento, km e sessões por esporte.</p>{summary}'
            f'</details></section>')


STYLE = """
:root{color-scheme:light dark;--bg:#f4f4f2;--surface:#fff;--ink:#191919;--ink2:#595959;
--line:#dcdcd8;--acc:#1d63c4;--on-acc:#fff;--forca:#4a4a46;--rest:#ebebe8;
--run:#1d63c4;--ride:#b4410f;--walk:#0b7a55;--swim:#6d3fd1;--other:#a3266b;
--q1:#dce9fb;--q2:#b3d0f5;--q3:#7fadea;--q4:#2f6fcf;--q5:#163f80;--qd:#191919;--ql:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#0b0b0b;--surface:#191919;--ink:#efefef;
--ink2:#a8a8a8;--line:#3a3a3a;--acc:#7fb0f5;--on-acc:#0b0b0b;--forca:#bdbdb8;--rest:#2a2a2a;
--run:#6ea4f2;--ride:#f08a52;--walk:#3cc596;--swim:#b39af5;--other:#f07fb4;
--q1:#16273f;--q2:#1d3f6e;--q3:#2a5ea8;--q4:#6ea4f2;--q5:#bcd5fa;--qd:#fff;--ql:#0b0b0b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-text-size-adjust:100%}
main{max-width:40rem;margin:0 auto;padding:12px 16px 32px}
header h1{font-size:1.3rem;margin:8px 0 0}
a{color:var(--acc)}
:focus-visible{outline:3px solid var(--acc);outline-offset:2px;border-radius:6px}
nav{display:flex;flex-wrap:wrap;gap:0 4px;margin:4px -8px 0}
nav a{display:inline-flex;align-items:center;min-height:44px;padding:0 8px;font-size:.95rem}
section{background:var(--surface);border-radius:12px;padding:16px;margin:14px 0}
h2{font-size:1.15rem;margin:0}h3{font-size:.95rem;margin:18px 0 6px}
.through{color:var(--ink2);font-size:.85rem;margin:2px 0 8px}
.note,.empty{color:var(--ink2);font-size:.85rem;margin:4px 0 8px}
.stale{background:#fbb315;color:#0b0b0b;border-radius:8px;padding:8px 12px;font-weight:600}
.sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;
clip:rect(0 0 0 0);white-space:nowrap;border:0}
small{display:block;font-size:.8rem;font-weight:400;color:var(--ink2)}
.headline{font-size:1.05rem;margin:8px 0 0}.headline strong{font-size:1.5rem}
.cal{width:100%;border-collapse:separate;border-spacing:3px;table-layout:fixed;margin-top:8px}
.cal th{font-size:.8rem;color:var(--ink2);font-weight:600;padding:0}
.cal thead th:first-child{width:3.3rem}.cal thead th.dh{width:2.2rem}.cal thead th.vh{width:2.6rem}
.cal th[scope=row]{text-align:left;white-space:nowrap;font-variant-numeric:tabular-nums}
.cal th[scope=row] small{font-size:.7rem;line-height:1}
.cal td{height:32px;border-radius:6px;background:var(--rest);text-align:center;
vertical-align:middle;padding:0}
.cal td.f{background:var(--forca)}
.cal td.fut{background:transparent;border:1px dashed var(--line)}
.cal td.today{box-shadow:inset 0 0 0 2px var(--acc)}
.cal td.n{background:transparent;font-size:.85rem;font-variant-numeric:tabular-nums}
.cal tr.partial th{color:var(--ink)}
.cal tr.partial td.n{color:var(--ink2)}
.dots{display:inline-flex;gap:2px;flex-wrap:wrap;justify-content:center}
.dot{display:inline-block;width:12px;height:12px;border-radius:50%;
box-shadow:0 0 0 2px var(--surface)}
.c-run{background:var(--run)}.c-ride{background:var(--ride)}.c-walk{background:var(--walk)}
.c-swim{background:var(--swim)}.c-other{background:var(--other)}
.legend{list-style:none;padding:0;margin:10px 0 0;display:flex;flex-wrap:wrap;gap:6px 16px;
font-size:.85rem}
.sw{display:inline-block;width:14px;height:14px;border-radius:4px;vertical-align:-2px;
margin-right:6px}
.sw.f{background:var(--forca)}.sw.dot{border-radius:50%;box-shadow:none}
.sw.today{background:var(--rest);box-shadow:inset 0 0 0 2px var(--acc)}
input.tab{position:absolute;opacity:0;width:1px;height:1px;margin:0}
.seg{display:flex;gap:3px;margin:10px 0 4px;padding:3px;border:1px solid var(--line);
border-radius:12px;background:var(--bg)}
.seg label{flex:1;min-height:44px;display:flex;align-items:center;justify-content:center;
border-radius:9px;font-weight:600;font-size:.95rem;cursor:pointer;color:var(--ink)}
.panel{display:none}
#j7:checked~.p7,#j30:checked~.p30,#j90:checked~.p90{display:block}
#j7:checked~.seg label[for=j7],#j30:checked~.seg label[for=j30],#j90:checked~.seg label[for=j90]{
background:var(--acc);color:var(--on-acc)}
#j7:focus-visible~.seg label[for=j7],#j30:focus-visible~.seg label[for=j30],
#j90:focus-visible~.seg label[for=j90]{outline:3px solid var(--acc);outline-offset:2px}
.kv{list-style:none;padding:0;margin:0}
.kv li{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;
gap:2px 12px;padding:8px 0;
border-top:1px solid var(--line)}
.kv li:first-child{border-top:0}
.kv span{overflow-wrap:anywhere}
.kv strong{margin-left:auto;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.kv.small li{font-size:.9rem}
.key{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:8px;
vertical-align:-1px}
.scroll{overflow-x:auto;direction:rtl}
.scroll>table{direction:ltr}
.grid{border-collapse:separate;border-spacing:2px;font-size:.85rem}
.grid th{font-weight:600;color:var(--ink2);white-space:nowrap;text-align:left;padding:2px 6px 2px 0}
.grid th[scope=row]{position:sticky;left:0;z-index:1;background:var(--surface)}
.grid thead th:first-child{position:sticky;left:0;z-index:2;background:var(--surface)}
.grid thead th small{font-size:.7rem}
.grid thead th:not(:first-child){text-align:center;padding:2px}
.grid td,.grid thead th:not(:first-child){min-width:2.8rem;height:32px;text-align:center;padding:2px;border-radius:4px;
font-variant-numeric:tabular-nums}
.grid td.partial,.grid th.partial{outline:2px dashed var(--ink2);outline-offset:-2px}
.q0{color:var(--ink2)}
.q1{background:var(--q1);color:var(--qd)}.q2{background:var(--q2);color:var(--qd)}
.q3{background:var(--q3);color:var(--qd)}.q4{background:var(--q4);color:var(--ql)}
.q5{background:var(--q5);color:var(--ql)}
@media (prefers-color-scheme:dark){.q3{color:#fff}.q4,.q5{color:#0b0b0b}}
.ramp{color:var(--ink2);font-size:.85rem;margin:8px 0 0}
.ramp .sw{width:16px;height:12px;margin:0 1px;border-radius:2px}
.prog{list-style:none;padding:0;margin:0}
.prog li{display:grid;grid-template-columns:1fr auto 5rem;align-items:center;gap:2px 10px;
padding:10px 0;border-top:1px solid var(--line)}
.prog .name{grid-column:1/-1}
.prog li>small{grid-column:1}.prog .spark{grid-column:2}
.prog li:first-child{border-top:0}
.prog .name{font-weight:600;overflow-wrap:anywhere}
.prog .val small{color:var(--ink2)}
.prog .val{grid-column:3;text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
.spark{display:block}
.spark polyline{fill:none;stroke:var(--acc);stroke-width:2;stroke-linejoin:round}
.spark circle{fill:var(--acc)}
.stale strong{font-weight:800}
.cal td .lt{display:block;font-size:.75rem;line-height:1;color:var(--surface)}
.cal td.v{background:transparent;font-size:.8rem;color:var(--ink)}
.grid td.at{box-shadow:inset 0 -3px 0 currentColor}
.band strong,#ciclo .kv strong{white-space:normal;overflow-wrap:anywhere}
.plan{overflow-wrap:anywhere;font-size:.95rem}.plan p{margin:0 0 8px}
.plan ul{margin:0 0 8px;padding-left:1.25rem}.plan li{margin:2px 0}
.sw.at{width:16px;height:12px;border-radius:2px;background:var(--rest);margin:0 4px 0 0;
box-shadow:inset 0 -3px 0 var(--ink)}
.drops{font-size:.9rem;margin:4px 0 8px}
.prog li.drop{box-shadow:inset 4px 0 0 var(--ink2);padding-left:12px}
.tag{display:inline-block;margin-left:8px;padding:0 8px;border:1px solid var(--ink2);
border-radius:999px;font-size:.75rem;font-weight:600;line-height:1.5;color:var(--ink);
vertical-align:1px}
details{margin-top:4px}
summary{display:flex;align-items:center;gap:8px;min-height:44px;cursor:pointer;
font-weight:600;color:var(--acc)}
summary::-webkit-details-marker{display:none}
summary{list-style:none}
summary::before{content:"▸";color:var(--ink2)}
details[open]>summary::before{content:"▾"}
@media (min-width:48rem){main{padding:24px}}
@media (min-width:64rem){
main{max-width:92rem;display:grid;gap:0 16px;align-items:start;
grid-template-columns:minmax(0,5fr) minmax(0,7fr);
grid-template-areas:"head head" "cons ciclo" "cons prog" "sem sem" "jan card";
grid-template-rows:auto auto 1fr}
header{grid-area:head;display:flex;flex-wrap:wrap;align-items:baseline;gap:0 16px}
header h1{margin:0}header .through{margin:0}header nav{margin:0 0 0 auto}
header .stale{flex-basis:100%;margin:8px 0 0}
#consistencia{grid-area:cons}#ciclo{grid-area:ciclo}#progressao{grid-area:prog}#semanas{grid-area:sem}
#janela{grid-area:jan}#cardio{grid-area:card}
.scroll{direction:ltr}.grid{width:100%}}
"""


def alerts(data):
    """Avisos do topo: sync velho e última sessão registrada há mais de 3 dias, com a data."""
    notes = []
    last = last_session(data)
    if is_late(last, data["today"]):
        days = (data["today"] - last).days
        notes.append(f'<p class="stale"><strong>Dados atrasados:</strong> a última sessão '
                     f'registrada é de {esc(day_label(last))}, há {days} dias. Os números '
                     f'não mostram o que veio depois.</p>')
    if data["stale"]:
        notes.append('<p class="stale">O último sync do Hevy tem mais de dois dias: os números '
                     'podem estar atrasados.</p>')
    return "".join(notes)


def render(data):
    # A ordem do HTML é a ordem das perguntas da tela (a do celular); no computador, a
    # grade só reposiciona as seções.
    return (
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        '<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">'
        f'<title>Evolução</title><style>{STYLE}</style></head><body><main>'
        f'<header><h1>Evolução</h1><p class="through">Gerado em '
        f'{esc(day_label(data["today"]))}</p>'
        '<nav aria-label="Seções"><a href="#consistencia">Consistência</a><a href="#ciclo">Ciclo</a>'
        '<a href="#progressao">Progressão</a><a href="#semanas">Semanas</a>'
        '<a href="#janela">Últimos dias</a><a href="#cardio">Cardio</a></nav>'
        f'{alerts(data)}</header>'
        f'{screen_calendar(data)}{screen_cycle(data)}{screen_progression(data)}{screen_grid(data)}'
        f'{screen_window(data)}{screen_cardio(data)}</main></body></html>\n')


# ---------------------------------------------------------------- escrita

def write_atomic(folder, text):
    """Grava index.html por um temporário na mesma pasta e rename; nunca meia página."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, folder / "index.html")
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return folder / "index.html"


def build(out=DEFAULT_OUT, connect=None, today=None, now=None, cycle_note=None,
          volume_note=None, living_plan=None):
    connect = connect or connect_readonly
    now = now or datetime.now(timezone.utc)
    # Um relógio só: o "hoje" é a data de São Paulo do mesmo instante (as visões usam essa data).
    today = today or today_sao_paulo(now)
    cycle = load_cycle(cycle_note)
    targets = load_targets(volume_note)
    plan = load_plan(living_plan)
    with connect() as conn:
        data = collect(conn, today, now, cycle, targets, plan)
    write_atomic(out, render(data))
    return data


def add_arguments(parser):
    parser.add_argument("--saida", type=Path, default=DEFAULT_OUT,
                        help="pasta do index.html (padrão: data/painel/)")
    parser.add_argument("--exigir-fresco", action="store_true",
                        help="sai com código 3 se o último sync do Hevy tiver mais de dois dias")
    parser.add_argument("--hoje", type=date.fromisoformat, default=None,
                        help="data de referência AAAA-MM-DD (padrão: hoje em São Paulo)")


def run(args, connect=None, today=None, now=None, cycle_note=None, volume_note=None,
        living_plan=None):
    data = build(args.saida, connect=connect, today=today or getattr(args, "hoje", None), now=now,
                 cycle_note=cycle_note, volume_note=volume_note, living_plan=living_plan)
    # Só contagem e estado: nenhum valor, data ou nome sai no log.
    print(f"Painel gerado: {data['rows']} linhas lidas.")
    # Só o estado, nunca o caminho da nota nem o texto dela.
    if data["cycle"]["status"] not in ("ok", "not_configured"):
        print(f"aviso: estado do ciclo {data['cycle']['status']}; a página sai sem a conta do "
              "ciclo.", file=sys.stderr)
    if data["targets"]["status"] != "ok":
        print(f"aviso: metas por músculo {data['targets']['status']}; a grade sai só com as "
              "séries.", file=sys.stderr)
    if data["plan"]["status"] != "ok":
        print(f"aviso: proposta do plano vivo {data['plan']['status']}; a página diz que não há "
              "proposta registrada.", file=sys.stderr)
    if data["stale"]:
        print("aviso: o último sync do Hevy tem mais de dois dias (ou não existe).",
              file=sys.stderr)
        if args.exigir_fresco:
            return STALE_EXIT
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_arguments(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
