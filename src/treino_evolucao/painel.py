"""Painel de evolução (`treino painel`, ADR 0015): uma página HTML estática.

Lê só visões, com o papel treino_painel (TREINO_PAINEL_DATABASE_URL, nunca a
DATABASE_URL de administração), e grava um único `index.html` autocontido:
stdlib, SVG e CSS embutidos, sem JavaScript e sem nenhum pedido externo, com a
CSP numa meta tag. A escrita é atômica (arquivo temporário na mesma pasta e
rename), então quem lê nunca vê meia página e uma falha deixa a de ontem.

Quatro telas numa coluna, pensadas para o celular: últimos 7/30/90 dias, volume
semanal por músculo, progressão (só máquina e barra, decisão 8) e cardio. Cada
tela diz "dados até <data>" pela linha mais recente da sua visão.

Com --exigir-fresco (o job usa), sai com código 3 quando o último sync do Hevy
tem mais de dois dias, depois de gravar a página. A saída só diz sucesso ou
falha e a contagem de linhas, nunca valores.
"""

import argparse
import html
import os
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import mcp_data
from .env import ROOT, load_env
from .mcp_cycle import today_sao_paulo

URL_VAR = "TREINO_PAINEL_DATABASE_URL"
DEFAULT_OUT = ROOT / "data" / "painel"
WINDOWS = (7, 30, 90)
DEFAULT_WINDOW = 30
TOP_ROWS = 10
GRID_WEEKS = 12
PROGRESSION_DAYS = 182
PROGRESSION_CHARTS = 8
CARDIO_WEEKS = 12
MAX_SPORTS = 6
MAX_SYNC_AGE = timedelta(days=2)
STALE_EXIT = 3
# Decisão 8: lista de permissão. Um nome canônico só entra quando todas as linhas dele
# têm um destes equipamentos; halteres, vazio ou desconhecido ficam de fora.
ALLOWED_EQUIPMENT = frozenset({"machine", "barbell"})
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"

SPORTS = {"Run": "Corrida", "TrailRun": "Trilha", "Ride": "Pedal", "VirtualRide": "Pedal indoor",
          "Walk": "Caminhada", "Hike": "Caminhada na trilha", "Swim": "Natação",
          "Rowing": "Remo", "Elliptical": "Elíptico", "StairStepper": "Escada"}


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


def collect(conn, today, now):
    """Tudo o que a página mostra, lido só das visões e colunas do papel treino_painel."""
    data = {"today": today, "rows": 0}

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

    first_week = week_start(today) - timedelta(weeks=GRID_WEEKS - 1)
    grid = conn.execute(
        "SELECT week_start, muscle, effective_sets FROM v_weekly_volume_by_muscle "
        "WHERE week_start >= %s ORDER BY week_start, muscle", [first_week]).fetchall()
    data["grid"] = [(_as_date(w), m, s) for w, m, s in grid]
    # Mais recente à esquerda: no celular a tabela rola, e a semana atual fica visível.
    data["grid_weeks"] = [first_week + timedelta(weeks=i) for i in reversed(range(GRID_WEEKS))]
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
    ranked = sorted(series, key=lambda name: (-len(series[name]), name))[:PROGRESSION_CHARTS]
    data["progression"] = [(name, series[name]) for name in ranked]
    data["through_progression"] = _max_date(conn, "v_exercise_progression")
    data["rows"] += len(progression)

    first_cardio = week_start(today) - timedelta(weeks=CARDIO_WEEKS - 1)
    cardio = conn.execute(
        "SELECT date, sport_type, sessions, moving_minutes, km FROM v_daily_cardio_by_sport "
        "WHERE date >= %s ORDER BY date, sport_type", [first_cardio]).fetchall()
    data["cardio"] = [(_as_date(d), sport, sessions, minutes, km)
                      for d, sport, sessions, minutes, km in cardio]
    data["cardio_weeks"] = [first_cardio + timedelta(weeks=i) for i in range(CARDIO_WEEKS)]
    data["through_cardio"] = _max_date(conn, "v_daily_cardio_by_sport")
    data["rows"] += len(cardio)

    last_sync = conn.execute("SELECT last_hevy_sync FROM v_hevy_sync_freshness").fetchone()[0]
    data["stale"] = is_stale(last_sync, now)
    return data


def is_stale(last_sync, now):
    """Sem sync registrado ou com o último há mais de dois dias."""
    if last_sync is None:
        return True
    if last_sync.tzinfo is None:
        last_sync = last_sync.replace(tzinfo=timezone.utc)
    return now - last_sync > MAX_SYNC_AGE


# ---------------------------------------------------------------- formatação

def esc(value):
    return html.escape(str(value), quote=True)


def num(value, digits=1):
    """Número em pt-BR: inteiro sem casa, senão uma casa com vírgula."""
    value = float(value or 0)
    if abs(value - round(value)) < 1e-9:
        return f"{round(value):d}"
    return f"{value:.{digits}f}".replace(".", ",")


def day_label(value, year=True):
    if value is None:
        return "sem dados"
    return value.strftime("%d/%m/%Y" if year else "%d/%m")


def sport_label(sport):
    return SPORTS.get(sport, sport)


def through(value):
    if value is None:
        return '<p class="through">Ainda sem dados</p>'
    return f'<p class="through">Dados até {esc(day_label(value))}</p>'


# ---------------------------------------------------------------- gráficos

def hbars(items, empty="Nada registrado nesta janela."):
    """Barras horizontais, uma série: (rótulo, valor, legenda da linha)."""
    if not items:
        return f'<p class="empty">{esc(empty)}</p>'
    top = max(float(value) for _, value, _ in items) or 1.0
    row, width = 34, 316
    parts = [(f'<svg class="chart" viewBox="0 0 320 {row * len(items)}" role="img" '
              f'aria-label="{esc(items[0][0])} e outros">')]
    for i, (label, value, caption) in enumerate(items):
        y = i * row
        length = max(4.0, float(value) / top * width)
        parts.append(f'<text x="0" y="{y + 12}">{esc(caption)}</text>'
                     f'<rect class="s1" x="0" y="{y + 17}" width="{length:.1f}" height="10" rx="2">'
                     f'<title>{esc(caption)}</title></rect>')
    parts.append("</svg>")
    return "".join(parts)


def heat_class(value, top):
    if not value:
        return "q0"
    return f"q{min(5, 1 + int(float(value) / top * 5 - 1e-9))}"


def muscle_grid(rows, weeks):
    if not rows:
        return '<p class="empty">Nenhuma série nas últimas 12 semanas.</p>'
    cells = {(w, m): v for w, m, v in rows}
    totals = defaultdict(float)
    for (_, muscle), value in cells.items():
        totals[muscle] += float(value)
    muscles = sorted(totals, key=lambda m: (-totals[m], m))
    top = max(float(v) for v in cells.values()) or 1.0
    head = "".join(f'<th scope="col">{esc(day_label(w, year=False))}</th>' for w in weeks)
    body = []
    for muscle in muscles:
        tds = []
        for w in weeks:
            value = cells.get((w, muscle))
            text = num(value) if value else "·"
            tds.append(f'<td class="{heat_class(value, top)}">{esc(text)}</td>')
        body.append(f'<tr><th scope="row">{esc(muscle)}</th>{"".join(tds)}</tr>')
    return (f'<div class="scroll"><table class="grid"><thead><tr><th scope="col">Músculo</th>'
            f'{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')


def line_chart(name, points):
    """Pequeno múltiplo: melhor e1RM (linha cheia) e carga máxima (tracejada) por sessão."""
    values = [float(v) for _, e1rm, heavy in points for v in (e1rm, heavy) if v is not None]
    if not values:
        return ""
    low, high = min(values), max(values)
    if high - low < 1:
        low, high = low - 1, high + 1
    first, last = points[0][0], points[-1][0]
    span = max(1, (last - first).days)
    left, right, top, bottom = 40, 312, 8, 96

    def x(day):
        return left + (day - first).days / span * (right - left)

    def y(value):
        return bottom - (float(value) - low) / (high - low) * (bottom - top)

    parts = [(f'<figure class="multiple"><figcaption>{esc(name)}</figcaption>'
              f'<svg class="chart" viewBox="0 0 320 116" role="img" '
              f'aria-label="Progressão de {esc(name)}">'),
             f'<line class="axis" x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}"/>',
             f'<text class="tick" x="{left - 4}" y="{top + 4}" text-anchor="end">{esc(num(high))}</text>',
             f'<text class="tick" x="{left - 4}" y="{bottom}" text-anchor="end">{esc(num(low))}</text>',
             f'<text class="tick" x="{left}" y="{bottom + 16}">{esc(day_label(first, False))}</text>',
             (f'<text class="tick" x="{right}" y="{bottom + 16}" text-anchor="end">'
              f'{esc(day_label(last, False))}</text>')]
    for index, (css, label) in ((1, ("s1", "melhor e1RM")), (2, ("s2 dashed", "carga máxima"))):
        coords = [(x(point[0]), y(point[index]), point[index], point[0])
                  for point in points if point[index] is not None]
        if not coords:
            continue
        path = " ".join(f"{cx:.1f},{cy:.1f}" for cx, cy, _, _ in coords)
        parts.append(f'<polyline class="line {css}" points="{path}"/>')
        for cx, cy, value, day in coords:
            parts.append(f'<circle class="dot {css.split()[0]}" cx="{cx:.1f}" cy="{cy:.1f}" r="4">'
                         f'<title>{esc(day_label(day))}: {esc(label)} {esc(num(value))} kg</title>'
                         f'</circle>')
    parts.append("</svg></figure>")
    return "".join(parts)


def stacked_weeks(weeks, by_week, sports, unit):
    """Barras empilhadas por semana e esporte (uma medida por gráfico, sem eixo duplo)."""
    totals = [sum(by_week.get((w, s), 0.0) for s in sports) for w in weeks]
    top = max(totals) if totals and max(totals) > 0 else 1.0
    left, bottom, height = 36, 132, 120
    slot = (316 - left) / len(weeks)
    parts = [f'<svg class="chart" viewBox="0 0 320 150" role="img" aria-label="{esc(unit)} por semana">',
             f'<line class="axis" x1="{left}" y1="{bottom}" x2="316" y2="{bottom}"/>',
             (f'<text class="tick" x="{left - 4}" y="{bottom - height + 4}" text-anchor="end">'
              f'{esc(num(top))}</text>'),
             f'<text class="tick" x="{left - 4}" y="{bottom}" text-anchor="end">0</text>']
    for i, week in enumerate(weeks):
        base = bottom
        for slot_index, sport in enumerate(sports):
            value = by_week.get((week, sport), 0.0)
            if value <= 0:
                continue
            h = value / top * height
            parts.append(f'<rect class="s{slot_index + 1} seg" x="{left + i * slot + 2:.1f}" '
                         f'y="{base - h:.1f}" width="{slot - 4:.1f}" height="{h:.1f}">'
                         f'<title>{esc(sport_label(sport))}, semana de {esc(day_label(week, False))}: '
                         f'{esc(num(value))} {esc(unit)}</title></rect>')
            base -= h
        if i % 3 == 0:
            parts.append(f'<text class="tick" x="{left + i * slot + 2:.1f}" y="{bottom + 14}">'
                         f'{esc(day_label(week, False))}</text>')
    parts.append("</svg>")
    return "".join(parts)


def legend(entries):
    return '<ul class="legend">' + "".join(
        f'<li><span class="key {css}"></span>{esc(label)}</li>' for css, label in entries) + "</ul>"


# ---------------------------------------------------------------- telas

def screen_window(data):
    tabs, panels = [], []
    for days in WINDOWS:
        checked = " checked" if days == DEFAULT_WINDOW else ""
        tabs.append(f'<input type="radio" name="janela" id="j{days}"{checked}>')
    labels = "".join(f'<label for="j{days}">{days} dias</label>' for days in WINDOWS)
    for days in WINDOWS:
        totals = data["windows"][days]
        exercises = [(row["canonical_name"], row["effective_sets"],
                      (f'{row["canonical_name"]}: {num(row["effective_sets"])} séries em '
                       f'{num(row["sessions"])} sessões'))
                     for row in totals["exercises"][:TOP_ROWS]]
        by_sessions = sorted(totals["exercises"],
                             key=lambda r: (-float(r["sessions"]), r["canonical_name"]))
        sessions = [(row["canonical_name"], row["sessions"],
                     f'{row["canonical_name"]}: {num(row["sessions"])} sessões')
                    for row in by_sessions[:TOP_ROWS]]
        muscles = [(row["muscle"], row["effective_sets"],
                    f'{row["muscle"]}: {num(row["effective_sets"])} séries')
                   for row in totals["muscles"][:TOP_ROWS]]
        panels.append(
            f'<div class="panel p{days}">'
            f'<h3>Exercícios por séries efetivas</h3>{hbars(exercises)}'
            f'<h3>Exercícios por sessões</h3>{hbars(sessions)}'
            f'<h3>Séries efetivas por músculo</h3>'
            f'<p class="note">Principal conta 1, cada secundário 0,5; sem aquecimento.</p>'
            f'{hbars(muscles)}</div>')
    return (f'<section id="janela"><h2>Últimos dias</h2>{through(data["through_volume"])}'
            f'{"".join(tabs)}<div class="tabs">{labels}</div>{"".join(panels)}</section>')


def screen_grid(data):
    return (f'<section id="semanas"><h2>Volume semanal por músculo</h2>'
            f'{through(data["through_muscle"])}'
            f'<p class="note">Séries efetivas por semana (segunda a domingo), últimas 12 semanas, '
            f'a mais recente à esquerda. Sem faixas-alvo.</p>{muscle_grid(data["grid"], data["grid_weeks"])}</section>')


def screen_progression(data):
    charts = "".join(line_chart(name, points) for name, points in data["progression"])
    if not charts:
        charts = '<p class="empty">Nenhum exercício de máquina ou barra nos últimos 6 meses.</p>'
    return (f'<section id="progressao"><h2>Progressão por exercício</h2>'
            f'{through(data["through_progression"])}'
            f'<p class="note">Últimos 6 meses, só máquina e barra; halteres voltam depois da '
            f'normalização da carga por haltere. Valores em kg.</p>'
            f'{legend([("s1", "Melhor e1RM (Epley)"), ("s2 dashed", "Carga máxima")])}'
            f'{charts}</section>')


def screen_cardio(data):
    rows = data["cardio"]
    totals = defaultdict(float)
    for _, sport, _, minutes, _ in rows:
        totals[sport] += float(minutes or 0)
    # A cor segue o esporte, em ordem fixa pelo volume do período; o resto vira "Outros".
    sports = sorted(totals, key=lambda s: (-totals[s], s))
    keep, other = sports[:MAX_SPORTS - 1], sports[MAX_SPORTS - 1:]
    if len(other) == 1:
        keep, other = keep + other, []
    minutes, km = defaultdict(float), defaultdict(float)
    for day, sport, _, mins, dist in rows:
        key = (week_start(day), sport if sport in keep else "Outros")
        minutes[key] += float(mins or 0)
        km[key] += float(dist or 0)
    shown = keep + (["Outros"] if other else [])
    month = data["windows"][30]["cardio"]
    summary = "".join(
        f'<li>{esc(sport_label(r["sport_type"]))}: {esc(num(r["moving_minutes"], 0))} min, '
        f'{esc(num(r["km"]))} km, {esc(num(r["sessions"]))} sessões</li>' for r in month)
    summary = f'<ul class="totals">{summary}</ul>' if summary else (
        '<p class="empty">Sem cardio nos últimos 30 dias.</p>')
    charts = ""
    if shown:
        charts = (legend([(f"s{i + 1}", sport_label(s)) for i, s in enumerate(shown)])
                  + "<h3>Minutos em movimento por semana</h3>"
                  + stacked_weeks(data["cardio_weeks"], minutes, shown, "min")
                  + "<h3>Quilômetros por semana</h3>"
                  + stacked_weeks(data["cardio_weeks"], km, shown, "km"))
    return (f'<section id="cardio"><h2>Cardio</h2>{through(data["through_cardio"])}'
            f'<h3>Últimos 30 dias</h3>{summary}{charts}</section>')


STYLE = """
:root{--bg:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#6a4ce2;
--q1:#cce3fd;--q2:#9dc8f7;--q3:#6aabf1;--q4:#338ced;--q5:#1757ac}
@media (prefers-color-scheme:dark){:root{--bg:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;
--s6:#9887ef;--q1:#0e3d7e;--q2:#1757ac;--q3:#2370cd;--q4:#519ced;--q5:#9dc8f7}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,sans-serif}
main{max-width:40rem;margin:0 auto;padding:12px}
header h1{font-size:1.3rem;margin:8px 0}
nav{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:.9rem}
nav a{color:var(--s1)}
section{background:var(--surface);border-radius:8px;padding:12px;margin:12px 0}
h2{font-size:1.15rem;margin:0}h3{font-size:.95rem;margin:16px 0 6px}
.through{color:var(--ink2);font-size:.85rem;margin:2px 0 8px}
.note,.empty{color:var(--ink2);font-size:.85rem}
.stale{background:#fbb315;color:#0b0b0b;border-radius:8px;padding:8px 12px;font-weight:600}
.chart{width:100%;height:auto;display:block}
.chart text{fill:var(--ink);font-size:12px}
.chart .tick{fill:var(--ink2);font-size:10px}
.axis{stroke:var(--axis);stroke-width:1}
.s1{fill:var(--s1);stroke:var(--s1)}.s2{fill:var(--s2);stroke:var(--s2)}.s3{fill:var(--s3);stroke:var(--s3)}
.s4{fill:var(--s4);stroke:var(--s4)}.s5{fill:var(--s5);stroke:var(--s5)}.s6{fill:var(--s6);stroke:var(--s6)}
rect.s1,rect.s2,rect.s3,rect.s4,rect.s5,rect.s6{stroke:none}
rect.seg{stroke:var(--surface);stroke-width:2px}
.line{fill:none;stroke-width:2px}.dashed{stroke-dasharray:5 3}
.dot{stroke:var(--surface);stroke-width:2px}
.legend{list-style:none;padding:0;margin:8px 0;display:flex;flex-wrap:wrap;gap:4px 14px;font-size:.85rem}
.key{display:inline-block;width:14px;height:4px;margin-right:6px;vertical-align:middle;border-radius:2px;
background:var(--s1)}
.key.s2{background:var(--s2)}.key.s3{background:var(--s3)}.key.s4{background:var(--s4)}
.key.s5{background:var(--s5)}.key.s6{background:var(--s6)}
.key.dashed{background:repeating-linear-gradient(90deg,var(--s2) 0 5px,transparent 5px 8px)}
.multiple{margin:12px 0}.multiple figcaption{font-weight:600;font-size:.9rem}
.scroll{overflow-x:auto}
.grid{border-collapse:separate;border-spacing:2px;font-size:.8rem}
.grid th{font-weight:500;color:var(--ink2);white-space:nowrap;text-align:left;padding:2px 4px}
.grid td{min-width:2.1rem;text-align:center;padding:4px 2px;border-radius:2px}
.q0{color:var(--ink2)}.q1{background:var(--q1)}.q2{background:var(--q2)}.q3{background:var(--q3)}
.q4{background:var(--q4);color:#fff}.q5{background:var(--q5);color:#fff}
@media (prefers-color-scheme:dark){.q1,.q2,.q3{color:#fff}.q4,.q5{color:#0b0b0b}}
.totals{padding-left:18px}
input[name=janela]{position:absolute;opacity:0;pointer-events:none}
.tabs{display:flex;gap:6px;margin:8px 0}
.tabs label{border:1px solid var(--axis);border-radius:16px;padding:4px 12px;cursor:pointer;font-size:.9rem}
.panel{display:none}
#j7:checked~.p7,#j30:checked~.p30,#j90:checked~.p90{display:block}
#j7:checked~.tabs label[for=j7],#j30:checked~.tabs label[for=j30],#j90:checked~.tabs label[for=j90]{
background:var(--s1);border-color:var(--s1);color:#fff}
@media (min-width:48rem){main{padding:24px}}
"""


def render(data):
    stale = ('<p class="stale">O último sync do Hevy tem mais de dois dias: os números '
             'podem estar atrasados.</p>' if data["stale"] else "")
    return (
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">'
        f'<title>Evolução</title><style>{STYLE}</style></head><body><main>'
        f'<header><h1>Evolução</h1><p class="through">Gerado em '
        f'{esc(day_label(data["today"]))}</p>'
        '<nav><a href="#janela">Últimos dias</a><a href="#semanas">Semanas</a>'
        '<a href="#progressao">Progressão</a><a href="#cardio">Cardio</a></nav></header>'
        f'{stale}{screen_window(data)}{screen_grid(data)}{screen_progression(data)}'
        f'{screen_cardio(data)}</main></body></html>\n')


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


def build(out=DEFAULT_OUT, connect=None, today=None, now=None):
    connect = connect or connect_readonly
    today = today or today_sao_paulo()
    now = now or datetime.now(timezone.utc)
    with connect() as conn:
        data = collect(conn, today, now)
    write_atomic(out, render(data))
    return data


def add_arguments(parser):
    parser.add_argument("--saida", type=Path, default=DEFAULT_OUT,
                        help="pasta do index.html (padrão: data/painel/)")
    parser.add_argument("--exigir-fresco", action="store_true",
                        help="sai com código 3 se o último sync do Hevy tiver mais de dois dias")
    parser.add_argument("--hoje", type=date.fromisoformat, default=None,
                        help="data de referência AAAA-MM-DD (padrão: hoje em São Paulo)")


def run(args, connect=None, today=None, now=None):
    data = build(args.saida, connect=connect, today=today or getattr(args, "hoje", None), now=now)
    # Só contagem e estado: nenhum valor, data ou nome sai no log.
    print(f"Painel gerado: {data['rows']} linhas lidas.")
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
