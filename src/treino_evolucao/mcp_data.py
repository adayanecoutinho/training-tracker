"""Consultas só leitura sobre as cinco visões, para o servidor MCP.

Cada ferramenta lê uma visão com uma lista fixa de colunas: números, datas,
nomes de exercício, estados e o id opaco da rotina do Hevy (só para o cálculo
do estado do ciclo, ADR 0010; o id nunca vai ao cliente). Título do treino, notas de sessão e qualquer
outro texto livre nunca são selecionados. A conexão usa um papel Postgres
com SELECT só nessas colunas das visões (migrations 20261205090000 e
20261208120000) e a URL
vem de TREINO_MCP_DATABASE_URL, nunca do código.
"""

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from .env import load_env
from .mcp_cycle import today_sao_paulo

URL_VAR = "TREINO_MCP_DATABASE_URL"
MAX_ROWS = 1000
MAX_WEEKS = 520


@dataclass(frozen=True)
class View:
    name: str
    columns: tuple[str, ...]
    date_column: str
    order: tuple[str, ...]
    units: dict
    source: str

    def order_by(self, descending=False):
        """Colunas do ORDER BY; no decrescente, o DESC vale para cada coluna."""
        return ", ".join(f"{column} DESC" if descending else column for column in self.order)


VIEWS = {
    "session_summary": View(
        name="v_session_summary",
        columns=("date", "source", "duration_minutes", "effective_sets", "tonnage_kg", "avg_rpe"),
        date_column="date",
        order=("date",),
        units={"date": "local date (America/Sao_Paulo)", "duration_minutes": "minutes",
               "effective_sets": "sets, warm-ups excluded", "tonnage_kg": "kg (weight x reps, all sets)",
               "avg_rpe": "RPE 1-10, warm-ups excluded", "source": "hevy | obsidian"},
        source="Hevy workouts (sync) and old Obsidian logs; soft-deleted workouts excluded",
    ),
    "weekly_volume_by_muscle": View(
        name="v_weekly_volume_by_muscle",
        columns=("week_start", "iso_week", "muscle", "effective_sets"),
        date_column="week_start",
        order=("week_start", "muscle"),
        units={"week_start": "Monday of the ISO week", "effective_sets":
               "sets: primary muscle 1, each distinct secondary muscle 0.5, warm-ups excluded"},
        source="Hevy and Obsidian sets joined with the exercise catalogue muscles",
    ),
    "exercise_progression": View(
        name="v_exercise_progression",
        columns=("date", "canonical_name", "best_weight_kg", "best_reps", "best_e1rm",
                 "max_weight_kg", "reps_at_max_weight"),
        date_column="date",
        order=("date", "canonical_name"),
        units={"best_weight_kg": "kg of the set with the best e1RM", "best_e1rm":
               "kg, Epley estimate weight x (1 + reps / 30)", "max_weight_kg": "kg, heaviest set",
               "canonical_name": "canonical exercise name (reviewed alias file)"},
        source="best set per exercise and workout, warm-ups excluded",
    ),
    "weekly_cardio": View(
        name="v_weekly_cardio",
        columns=("week_start", "sessions", "sessions_20min", "minutes", "km"),
        date_column="week_start",
        order=("week_start",),
        units={"week_start": "Monday of the week", "sessions_20min": "sessions with >= 20 min moving",
               "minutes": "moving time, minutes", "km": "distance, km"},
        source="Strava activities (summary fields only); Hevy copies in Strava are skipped",
    ),
    # Só para o cálculo interno de cycle_state: o routine_id nunca sai na resposta.
    "session_routine": View(
        name="v_session_routine",
        columns=("date", "seq", "source", "routine_id"),
        date_column="date",
        order=("date", "seq"),
        units={"date": "local date (America/Sao_Paulo)", "seq": "order of the workout within the day",
               "routine_id": "opaque Hevy routine id, mapped to a routine letter by the cycle note"},
        source="Hevy workouts via routine_id; soft-deleted workouts excluded",
    ),
}

FORBIDDEN_COLUMNS = {"title", "notes", "note", "description", "name", "comment"}


class ConfigError(RuntimeError):
    """Configuração ausente; a mensagem nunca contém a URL."""


def connect_readonly():
    import psycopg

    load_env()
    url = os.environ.get(URL_VAR, "").strip()
    if not url:
        raise ConfigError(f"{URL_VAR} não definida (URL do papel só leitura)")
    conn = psycopg.connect(url, connect_timeout=10)
    conn.read_only = True
    conn.execute("SET statement_timeout = '10s'")
    return conn


def _jsonable(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _day(value, label):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        # Sem ecoar o valor recebido: mensagens de erro podem ir para logs.
        raise ValueError(f"{label} must be a YYYY-MM-DD date") from None


def period(weeks=None, since=None, until=None, today=None):
    """Recorte de datas: `since`/`until` explícitos ou as últimas `weeks` semanas (padrão 8)."""
    today = today or today_sao_paulo()
    until_date = _day(until, "until") if until else None
    if since:
        since_date = _day(since, "since")
    else:
        weeks = 8 if weeks is None else int(weeks)
        if not 1 <= weeks <= MAX_WEEKS:
            raise ValueError(f"weeks must be between 1 and {MAX_WEEKS}")
        since_date = (until_date or today) - timedelta(weeks=weeks)
    if until_date and until_date < since_date:
        raise ValueError("until is before since")
    return since_date, until_date


def query_view(conn, key, since_date, until_date=None, exercise=None, limit=MAX_ROWS):
    """Linhas do período em ordem crescente; com corte, ficam as mais recentes (ADR 0006)."""
    view = VIEWS[key]
    limit = max(1, min(int(limit), MAX_ROWS))
    where, params = [f"{view.date_column} >= %s"], [since_date]
    if until_date:
        where.append(f"{view.date_column} <= %s")
        params.append(until_date)
    if exercise:
        where.append("lower(canonical_name) = lower(%s)")
        params.append(exercise)
    sql = (f"SELECT {', '.join(view.columns)} FROM {view.name} WHERE {' AND '.join(where)} "
           f"ORDER BY {view.order_by(descending=True)} LIMIT %s")
    rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    through = conn.execute(f"SELECT max({view.date_column}) FROM {view.name}").fetchone()[0]
    truncated = len(rows) > limit
    rows = rows[:limit][::-1]
    return {
        "view": view.name,
        "source": view.source,
        "units": view.units,
        "period": {"from": since_date.isoformat(), "to": until_date.isoformat() if until_date else None},
        "data_through": _jsonable(through),
        "data_through_meaning": "date of the most recent record in the whole view (last sync that brought data)",
        "row_count": len(rows),
        "truncated": truncated,
        "rows": [dict(zip(view.columns, map(_jsonable, row))) for row in rows],
    }


def list_exercises(conn, limit=MAX_ROWS):
    limit = max(1, min(int(limit), MAX_ROWS))
    rows = conn.execute(
        "SELECT canonical_name, count(*), min(date), max(date) FROM v_exercise_progression "
        "GROUP BY canonical_name ORDER BY count(*) DESC, canonical_name LIMIT %s",
        [limit + 1],
    ).fetchall()
    truncated = len(rows) > limit
    rows = rows[:limit]
    return {
        "view": "v_exercise_progression",
        "source": VIEWS["exercise_progression"].source,
        "row_count": len(rows),
        "truncated": truncated,
        "rows": [{"canonical_name": name, "sessions": count, "first_date": _jsonable(first),
                  "last_date": _jsonable(last)} for name, count, first, last in rows],
    }


def cycle_sessions(conn, since_date, until_date):
    """Treinos do ciclo, em ordem, para o cálculo interno do estado (ADR 0010)."""
    view = VIEWS["session_routine"]
    rows = conn.execute(
        f"SELECT date, seq, routine_id FROM {view.name} WHERE date >= %s AND date <= %s "
        f"ORDER BY {view.order_by()} LIMIT %s",
        [since_date, until_date, MAX_ROWS + 1],
    ).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("too many workouts in the cycle window")
    through = conn.execute(f"SELECT max(date) FROM {view.name}").fetchone()[0]
    return [(_as_date(day), seq, routine_id) for day, seq, routine_id in rows], _jsonable(through)


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


TEMPLATE_VIEW = "v_exercise_hevy_template"
MAX_TEMPLATES = 5000


def exercise_templates(conn, limit=MAX_TEMPLATES):
    """(nome canônico, template do Hevy) já usados no histórico (ADR 0014, decisão I).

    Só para `hevy_find_exercise_templates`, que só existe no transporte HTTP com a chave
    do Hevy. A visão tem só essas duas colunas (migration 20261213120000).
    """
    rows = conn.execute(
        f"SELECT canonical_name, template_id FROM {TEMPLATE_VIEW} "
        "ORDER BY canonical_name, template_id LIMIT %s",
        [max(1, min(int(limit), MAX_TEMPLATES))],
    ).fetchall()
    return [(name, template) for name, template in rows]


# Totais de uma janela sobre as visões diárias (ADR 0015, decisão 7). A mesma função
# monta a tela 1 do painel e a ferramenta `period_totals`, então "o que mais fiz" tem a
# mesma resposta no chat e na página. Só as colunas concedidas aos dois papéis.
DAILY_VIEWS = {
    "exercises": "v_daily_exercise_volume",
    "muscles": "v_daily_volume_by_muscle",
    "cardio": "v_daily_cardio_by_sport",
}
TOTALS_SOURCE = ("Hevy and Obsidian sets (warm-ups and soft-deleted workouts excluded) and "
                 "Strava activities (summary fields only)")
TOTALS_UNITS = {
    "effective_sets": "sets, warm-ups excluded; per muscle: primary 1, each distinct "
                      "secondary 0.5",
    "sessions": "workouts (or cardio activities) in the period",
    "effective_tonnage_kg": ("kg (weight x reps, warm-ups excluded; dumbbell loads are mixed, "
                             "total of both hands or per dumbbell, so treat their tonnage as "
                             "approximate)"),
    "moving_minutes": "moving time, minutes",
    "km": "distance, km",
    "date": "local date (America/Sao_Paulo)",
}
MAX_TOTAL_ROWS = 200

_TOTALS_SQL = {
    "exercises": (
        ("SELECT canonical_name, SUM(effective_sets), SUM(sessions), SUM(effective_tonnage_kg) "
        "FROM v_daily_exercise_volume WHERE {where} GROUP BY canonical_name "
        "ORDER BY 2 DESC, 3 DESC, canonical_name LIMIT %s"),
        ("canonical_name", "effective_sets", "sessions", "effective_tonnage_kg"),
    ),
    "muscles": (
        ("SELECT muscle, SUM(effective_sets) FROM v_daily_volume_by_muscle WHERE {where} "
        "GROUP BY muscle ORDER BY 2 DESC, muscle LIMIT %s"),
        ("muscle", "effective_sets"),
    ),
    "cardio": (
        ("SELECT sport_type, SUM(sessions), SUM(moving_minutes), SUM(km) "
        "FROM v_daily_cardio_by_sport WHERE {where} GROUP BY sport_type "
        "ORDER BY 3 DESC, sport_type LIMIT %s"),
        ("sport_type", "sessions", "moving_minutes", "km"),
    ),
}


def period_totals(conn, since_date, until_date=None, limit=MAX_TOTAL_ROWS):
    """Exercícios, músculos e cardio somados na janela, do maior para o menor."""
    limit = max(1, min(int(limit), MAX_TOTAL_ROWS))
    where, params = ["date >= %s"], [since_date]
    if until_date:
        where.append("date <= %s")
        params.append(until_date)
    result = {
        "views": list(DAILY_VIEWS.values()),
        "source": TOTALS_SOURCE,
        "units": TOTALS_UNITS,
        "period": {"from": since_date.isoformat(),
                   "to": until_date.isoformat() if until_date else None},
        "data_through": {},
        "data_through_meaning": "date of the most recent record in each whole view",
        "truncated": {},
    }
    for key, view in DAILY_VIEWS.items():
        sql, columns = _TOTALS_SQL[key]
        rows = conn.execute(sql.format(where=" AND ".join(where)), [*params, limit + 1]).fetchall()
        result["truncated"][key] = len(rows) > limit
        result[key] = [dict(zip(columns, map(_jsonable, row))) for row in rows[:limit]]
        through = conn.execute(f"SELECT max(date) FROM {view}").fetchone()[0]
        result["data_through"][view] = _jsonable(through)
    return result
