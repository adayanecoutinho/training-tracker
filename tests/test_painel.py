"""Painel de evolução (ADR 0015) sem banco: consultas, filtro de equipamento, HTML e escrita."""

import contextlib
import io
import os
import re
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from treino_evolucao import job, mcp_data, painel

TODAY = date(2026, 3, 30)
NOW = datetime(2026, 3, 30, 12, tzinfo=timezone.utc)


class FakeConn:
    """Responde pela visão citada no SQL, com dados inventados."""

    def __init__(self, last_sync=NOW - timedelta(hours=20), empty=False, exercises=None,
                 strength=None, cardio=None, progression=None, routines=None, deny_routine=False):
        self.sql, self.last_sync, self.empty = [], last_sync, empty
        self.exercises, self.strength, self.cardio = exercises, strength, cardio
        self.progression, self.routines, self.deny_routine = progression, routines, deny_routine

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rows(self, sql):
        if "v_session_routine" in sql:
            if self.deny_routine:
                raise PermissionError("permission denied")
            return list(self.routines or [])
        if self.empty and "max(" not in sql and "v_hevy_sync" not in sql:
            return []
        if "SELECT DISTINCT date FROM v_daily_exercise_volume" in sql:
            if self.strength is not None:
                return [(day,) for day in self.strength]
            return [(date(2026, 3, 2),), (date(2026, 3, 3),), (date(2026, 3, 24),),
                    (date(2026, 3, 24),), (date(2026, 3, 26),)]
        if "FROM v_daily_exercise_volume" in sql and self.exercises:
            return self.exercises
        if "FROM v_daily_exercise_volume" in sql:
            return [("Exercicio <A>", Decimal(18), 6, Decimal(1200)),
                    ("Exercicio B", Decimal(9), 7, Decimal(800))]
        if "FROM v_daily_volume_by_muscle" in sql:
            return [("quadriceps", Decimal(22)), ("upper_back", Decimal("4.5"))]
        if "GROUP BY sport_type" in sql:
            return [("Run", 4, Decimal(95), Decimal("12.5")), ("Ride", 1, Decimal(60), Decimal(20))]
        if "FROM v_daily_cardio_by_sport" in sql and self.cardio is not None:
            return self.cardio
        if "FROM v_daily_cardio_by_sport" in sql:
            return [(date(2026, 3, 2), "Run", 1, Decimal(30), Decimal(5)),
                    (date(2026, 3, 3), "Ride", 1, Decimal(60), Decimal(20)),
                    (date(2026, 3, 24), "Swim", 1, Decimal(20), Decimal(1))]
        if "FROM v_weekly_volume_by_muscle" in sql:
            return [(date(2026, 3, 16), "quadriceps", Decimal(10)),
                    (date(2026, 3, 23), "quadriceps", Decimal("12.5")),
                    (date(2026, 3, 30), "upper_back", Decimal(3))]
        if "FROM v_canonical_equipment" in sql:
            return [("Maquina A", "machine"), ("Barra B", "barbell"), ("Halter C", "dumbbell"),
                    ("Misto D", "barbell"), ("Misto D", "dumbbell"), ("Log E", None)]
        if "FROM v_exercise_progression" in sql and self.progression is not None:
            return self.progression
        if "FROM v_exercise_progression" in sql:
            rows = []
            for name in ("Maquina A", "Barra B", "Halter C", "Misto D", "Log E"):
                for week, weight in enumerate((40, 42.5, 45)):
                    day = date(2026, 3, 2) + timedelta(weeks=week)
                    rows.append((day, name, Decimal(weight) * Decimal("1.2"), Decimal(weight)))
            return rows
        raise AssertionError(f"consulta inesperada: {sql}")

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        conn = self

        class Result:
            def fetchall(self):
                return conn.rows(sql)

            def fetchone(self):
                if "v_session_routine" in sql and conn.deny_routine:
                    raise PermissionError("permission denied")
                if "v_hevy_sync_freshness" in sql:
                    return (conn.last_sync,)
                return (TODAY - timedelta(days=1),)

        return Result()


def build_html(conn=None, today=TODAY, cycle=None):
    data = painel.collect(conn or FakeConn(), today, NOW, cycle)
    return data, painel.render(data)


# Bloco do ciclo e ids de rotina inventados.
CYCLE_NOTE = """---
ciclo_inicio: 2026-03-02
ciclo_semanas: 6
fila_alternada: [A, B]
extras_na_semana: [C, D]
semana_conta_com: [A, B]
rotina_A: f1c71c1a-0000-4000-8000-00000000000a
rotina_B: [f1c71c1a-0000-4000-8000-0000000000b1, f1c71c1a-0000-4000-8000-0000000000b2]
rotina_C: f1c71c1a-0000-4000-8000-00000000000c
rotina_D: f1c71c1a-0000-4000-8000-00000000000d
---
# Ciclo fictício
"""
CYCLE_SESSIONS = [
    (date(2026, 3, 2), 1, "f1c71c1a-0000-4000-8000-00000000000a"), (date(2026, 3, 3), 1, "f1c71c1a-0000-4000-8000-0000000000b1"),
    (date(2026, 3, 10), 1, "f1c71c1a-0000-4000-8000-00000000000a"),
    (date(2026, 3, 16), 1, "f1c71c1a-0000-4000-8000-0000000000b2"), (date(2026, 3, 18), 1, "f1c71c1a-0000-4000-8000-00000000000a"),
    (date(2026, 3, 19), 1, "f1c71c1a-0000-4000-8000-00000000000c"),
    (date(2026, 3, 24), 1, "f1c71c1a-0000-4000-8000-0000000000ff"), (date(2026, 3, 26), 1, "f1c71c1a-0000-4000-8000-00000000000a"),
]


def cycle_ok():
    return {"status": "ok", "block": painel.mcp_cycle.parse_cycle_block(CYCLE_NOTE)}


class QueryTests(unittest.TestCase):
    def test_sql_reads_only_views_and_never_a_forbidden_column(self):
        conn = FakeConn(routines=CYCLE_SESSIONS)
        build_html(conn, cycle=cycle_ok())
        self.assertTrue(any("v_session_routine" in sql for sql, _ in conn.sql))
        for sql, _params in conn.sql:
            self.assertRegex(sql, r"FROM v_[a-z_]+")
            self.assertNotRegex(sql.lower(), r"\bfrom (workouts|sets|exercises|sync_state|"
                                             r"cardio_sessions)\b")
            forbidden = mcp_data.FORBIDDEN_COLUMNS | {"workout_id", "primary_muscle", "iso_week"}
            # O routine_id só sai de v_session_routine, para o cruzamento com o bloco do ciclo.
            if "v_session_routine" not in sql:
                forbidden = forbidden | {"routine_id"}
            for column in forbidden:
                self.assertNotRegex(sql.lower(), rf"\b{column}\b", sql)

    def test_windows_use_the_same_totals_as_the_mcp_tool(self):
        with patch.object(mcp_data, "period_totals", wraps=mcp_data.period_totals) as totals:
            build_html()
        self.assertEqual([call.args[1:3] for call in totals.call_args_list],
                         [(TODAY - timedelta(days=days - 1), TODAY) for days in painel.WINDOWS])


class EquipmentTests(unittest.TestCase):
    def test_only_names_with_every_row_machine_or_barbell(self):
        rows = [("Maquina A", "machine"), ("Barra B", "barbell"), ("Halter C", "dumbbell"),
                ("Misto D", "barbell"), ("Misto D", "dumbbell"), ("Log E", None),
                ("Unido F", "machine"), ("Unido F", None), ("Cabo G", "cable")]
        self.assertEqual(painel.allowed_exercises(rows), {"Maquina A", "Barra B"})

    def test_progression_screen_drops_dumbbells_and_mixed_names(self):
        data, page = build_html()
        self.assertEqual([name for name, _ in data["progression"]], ["Barra B", "Maquina A"])
        for name in ("Halter C", "Misto D", "Log E"):
            self.assertNotIn(name, page)


class HtmlTests(unittest.TestCase):
    def test_no_external_url_no_script_and_the_csp_meta(self):
        _, page = build_html()
        for pattern in (r"https?:", r"//", r"url\(", r"\bsrc=", r"<script", r"<link", r"@import",
                        r"<iframe", r"<img", r"\bon[a-z]+="):
            self.assertNotRegex(page, pattern)
        self.assertIn('<meta http-equiv="Content-Security-Policy" content="default-src '
                      "'none'; style-src 'unsafe-inline'; img-src data:\">", page)

    def test_text_is_escaped_and_no_secret_leaks(self):
        _, page = build_html()
        self.assertIn("Exercicio &lt;A&gt;</span><strong>18 séries · 6 sessões", page)
        self.assertNotIn("<A>", page)

    def test_every_screen_says_data_through(self):
        _, page = build_html()
        self.assertEqual(page.count("Dados até 29/03/2026"), 4)
        self.assertIn("Força: dados até 29/03/2026 · Cardio: dados até 29/03/2026", page)
        for anchor in ("consistencia", "janela", "semanas", "progressao", "cardio"):
            self.assertIn(f'<section id="{anchor}">', page)
            self.assertIn(f'<a href="#{anchor}">', page)

    def test_static_tabs_default_to_30_days(self):
        _, page = build_html()
        self.assertIn('<input class="tab" type="radio" name="janela" id="j30" checked>', page)
        self.assertEqual(len(re.findall(r'type="radio" name="janela"', page)), 3)
        self.assertIn("min-height:44px", painel.STYLE)
        self.assertIn("#j30:focus-visible~.seg label[for=j30]", painel.STYLE)

    def test_window_totals_count_distinct_strength_days(self):
        data, page = build_html()
        # 24/03 aparece duas vezes na visão e conta um dia; 02/03 e 03/03 ficam fora de 7 dias.
        self.assertIn('<div class="panel p7"><ul class="kv"><li><span>Dias de força</span>'
                      '<strong>2</strong>', page)
        self.assertIn('<div class="panel p30"><ul class="kv"><li><span>Dias de força</span>'
                      '<strong>4</strong>', page)
        self.assertEqual(len(data["strength_days"]), 4)

    def test_frequent_exercise_keeps_its_sets_and_sessions_outside_the_top_by_sets(self):
        # 11 exercícios com mais séries e um frequente com poucas: o texto "N séries · M sessões"
        # do frequente não depende do corte do top por séries.
        rows = [(f"Exercicio {i:02d}", Decimal(30 - i), 3, Decimal(100)) for i in range(11)]
        rows.append(("Exercicio frequente", Decimal(16), 8, Decimal(100)))
        _, page = build_html(FakeConn(exercises=rows))
        panel = page.split('<div class="panel p30">')[1].split("</div>")[0]
        top, frequent = panel.split("<h3>Mais frequentes, por sessões</h3>")
        frequent = frequent.split("<h3>")[0]
        self.assertNotIn("Exercicio frequente", top)
        self.assertIn("Exercicio frequente</span><strong>16 séries · 8 sessões</strong>", frequent)
        self.assertEqual(top.count("<li><span>Exercicio "), painel.TOP_EXERCISES)
        self.assertNotIn("Exercicio 05", top)
        self.assertEqual(frequent.count("<li>"), painel.TOP_FREQUENT)

    def test_plural_and_muscles_in_portuguese(self):
        _, page = build_html()
        self.assertIn("20 km · 1 sessão</strong>", page)
        self.assertIn("95 min · 12,5 km · 4 sessões</strong>", page)
        self.assertNotIn("1 sessões", page)
        self.assertIn('<th scope="row">Quadríceps</th>', page)
        self.assertIn("Costas (parte alta)", page)
        self.assertNotIn("upper_back", page)
        self.assertEqual(painel.plural(Decimal("4.5"), "série", "séries"), "4,5 séries")
        self.assertEqual(painel.muscle_label("new_group"), "New group")

    def test_cardio_lists_30_day_totals_with_a_fixed_color_per_sport(self):
        _, page = build_html()
        cardio = page.split('<section id="cardio">')[1]
        self.assertIn('<i class="key c-run" aria-hidden="true"></i>Corrida', cardio)
        self.assertIn('<i class="key c-ride" aria-hidden="true"></i>Pedal', cardio)
        self.assertNotIn("<svg", cardio)
        self.assertEqual(painel.sport_color("Run"), painel.sport_color("TrailRun"))
        self.assertEqual(painel.sport_color("Kitesurf"), "other")

    def test_sections_follow_the_order_of_the_questions(self):
        _, page = build_html()
        order = ["consistencia", "progressao", "semanas", "janela", "cardio"]
        sections = [page.index(f'<section id="{anchor}">') for anchor in order]
        links = [page.index(f'<a href="#{anchor}">') for anchor in order]
        self.assertEqual(sections, sorted(sections))
        self.assertEqual(links, sorted(links))
        self.assertIn("@media (min-width:64rem)", painel.STYLE)
        self.assertIn('"cons prog"', painel.STYLE)

    def test_sets_by_muscle_appear_only_in_the_weekly_grid(self):
        _, page = build_html()
        window = page.split('<section id="janela">')[1].split("</section>")[0]
        self.assertNotIn("Quadríceps", window)
        self.assertNotIn("por músculo", window)
        self.assertIn("Quadríceps", page.split('<section id="semanas">')[1])

    def test_cardio_by_sport_is_collapsed_and_the_calendar_keeps_cardio(self):
        _, page = build_html()
        cardio = page.split('<section id="cardio">')[1].split("</section>")[0]
        self.assertIn("<details><summary>Cardio por esporte, últimos 30 dias</summary>", cardio)
        self.assertNotIn("<details open", cardio)
        self.assertLess(cardio.index("<details>"), cardio.index("Corrida"))
        self.assertIn('<i class="dot c-run"></i>', calendar(page))
        self.assertIn("min-height:44px;cursor:pointer", painel.STYLE)

    def test_technical_sport_names_are_translated(self):
        self.assertEqual(painel.sport_label("HighIntensityIntervalTraining"), "HIIT")
        self.assertEqual(painel.sport_label("WeightTraining"), "Musculação")
        self.assertEqual(painel.sport_label("VirtualRun"), "Corrida indoor")
        self.assertEqual(painel.sport_label("BrandNewSport"), "Brand new sport")
        self.assertEqual(painel.sport_label("Kitesurf"), "Kitesurfe")
        cardio = [(date(2026, 3, 25), "HighIntensityIntervalTraining", 1, Decimal(25), Decimal(0))]
        _, page = build_html(FakeConn(cardio=cardio))
        self.assertIn("quarta, 25/03: HIIT", calendar(page))
        self.assertNotIn("HighIntensityIntervalTraining", page)

    def test_no_text_inside_svg(self):
        _, page = build_html()
        self.assertNotIn("<text", page)
        self.assertNotIn('role="img"', page)

    def test_grid_reads_old_to_current_with_the_current_week_partial(self):
        _, page = build_html()
        grid = page.split('<section id="semanas">')[1].split("</section>")[0]
        heads = re.findall(r'<th scope="col"[^>]*>(\d\d/\d\d)', grid)
        self.assertEqual(heads[0], "12/01")
        self.assertEqual(heads[-1], "30/03")
        self.assertIn('<th scope="col" class="partial">30/03<small>parcial</small></th>', grid)
        self.assertIn('<span aria-hidden="true">–</span><span class="sr">0</span>', grid)
        self.assertNotIn("·</td>", grid)
        self.assertIn('tabindex="0" role="region"', grid)
        self.assertIn('class="ramp"', grid)
        self.assertIn("<th scope=\"row\">Quadríceps</th>", grid)

    def test_progression_rows_with_sparkline_and_a_single_session(self):
        rows = [(date(2026, 3, 2), "Maquina A", Decimal(48), Decimal(40)),
                (date(2026, 3, 16), "Maquina A", Decimal(54), Decimal(45)),
                (date(2026, 3, 23), "Barra B", Decimal(60), Decimal(50))]
        _, page = build_html(FakeConn(progression=rows))
        prog = page.split('<section id="progressao">')[1].split("</section>")[0]
        machine, barbell = prog.split("Maquina A")[1], prog.split("Barra B")[1].split("</li>")[0]
        self.assertIn("2 sessões · carga máx. 45 kg", machine)
        self.assertIn('class="spark"', machine)
        self.assertIn("54 kg", machine)
        self.assertIn("+13%", machine)
        self.assertIn("1 sessão · carga máx. 50 kg", barbell)
        self.assertNotIn("<svg", barbell)
        self.assertIn("60 kg", barbell)

    def test_empty_database_still_renders(self):
        data, page = build_html(FakeConn(empty=True))
        self.assertEqual(data["progression"], [])
        self.assertIn("Nenhuma série nas últimas 12 semanas.", page)
        self.assertIn("Nenhum treino nas últimas 12 semanas.", page)
        self.assertNotIn('class="headline"', page)
        self.assertNotIn('class="cal"', page)
        self.assertEqual(page.count("Nada registrado nesta janela."), 3)

    def test_drop_is_marked_in_text_not_only_by_color(self):
        rows = [(date(2026, 3, 2), "Maquina A", Decimal(60), Decimal(50)),
                (date(2026, 3, 23), "Maquina A", Decimal(54), Decimal(45)),
                (date(2026, 3, 2), "Barra B", Decimal(48), Decimal(40)),
                (date(2026, 3, 23), "Barra B", Decimal(54), Decimal(45))]
        _, page = build_html(FakeConn(progression=rows))
        prog = page.split('<section id="progressao">')[1].split("</section>")[0]
        self.assertIn('<p class="drops"><strong>1 de 2</strong> com queda da primeira à última '
                      'sessão: Maquina A.</p>', prog)
        machine = prog.split('<li class="drop"><span class="name">Maquina A')[1].split("</li>")[0]
        self.assertIn('<span class="tag">queda</span>', machine)
        self.assertIn("−10%", machine)
        barbell = prog.split('<span class="name">Barra B')[1].split("</li>")[0]
        self.assertNotIn("queda", barbell)
        self.assertNotIn('class="drop"', prog.split("Barra B")[0].split("</li>")[-1])
        # Descritivo, sem cor de alarme: o destaque usa as cores de texto do tema.
        self.assertIn(".prog li.drop{box-shadow:inset 4px 0 0 var(--ink2)", painel.STYLE)
        self.assertEqual(painel.progression_change(50.0, 50.0), (0.0, False))

    def test_late_data_warning_after_three_days_with_the_date(self):
        def page_with(last):
            data, _ = build_html()
            data["through_volume"], data["through_cardio"] = last, None
            return painel.render(data)

        self.assertNotIn("Dados atrasados", page_with(TODAY - timedelta(days=3)))
        late = page_with(TODAY - timedelta(days=4))
        header = late.split("</header>")[0]
        self.assertIn("<strong>Dados atrasados:</strong> a última sessão registrada é de "
                      "26/03/2026, há 4 dias.", header)
        self.assertNotIn("Dados atrasados", page_with(None))

    def test_late_data_uses_the_newest_session_of_either_source(self):
        data, _ = build_html()
        data["through_volume"] = TODAY - timedelta(days=10)
        data["through_cardio"] = TODAY - timedelta(days=1)
        self.assertNotIn("Dados atrasados", painel.render(data))
        self.assertEqual(painel.last_session(data), TODAY - timedelta(days=1))
        self.assertTrue(painel.is_late(TODAY - timedelta(days=4), TODAY))
        self.assertFalse(painel.is_late(TODAY - timedelta(days=3), TODAY))
        self.assertFalse(painel.is_late(None, TODAY))

    def test_stale_banner(self):
        _, fresh = build_html()
        self.assertNotIn('class="stale"', fresh)
        _, stale = build_html(FakeConn(last_sync=NOW - timedelta(days=3)))
        self.assertIn('class="stale"', stale)


def calendar(page):
    return page.split('<section id="consistencia">')[1].split("</section>")[0]


class CalendarTests(unittest.TestCase):
    WEDNESDAY = date(2026, 4, 1)

    def test_twelve_closed_weeks_and_the_current_one_partial(self):
        data, page = build_html(today=self.WEDNESDAY)
        weeks = data["calendar_weeks"]
        self.assertEqual(len(weeks), painel.CALENDAR_WEEKS + 1)
        self.assertEqual(weeks[-1], date(2026, 3, 30))
        self.assertEqual(weeks[0], date(2026, 1, 5))
        self.assertTrue(all(w.weekday() == 0 for w in weeks))
        cal = calendar(page)
        self.assertEqual(cal.count("<tr"), painel.CALENDAR_WEEKS + 2)
        self.assertIn('<tr class="partial"><th scope="row">30/03<small>parcial</small>'
                      '<span class="sr">semana atual</span></th>', cal)
        self.assertIn("quarta, 01/04: hoje", cal)
        self.assertIn("quinta, 02/04: ainda não chegou", cal)
        self.assertEqual(cal.count('class="fut"'), 4)

    def test_strength_days_column_counts_distinct_days(self):
        strength = [date(2026, 3, 30), date(2026, 3, 31), date(2026, 3, 31), date(2026, 4, 1)]
        _, page = build_html(FakeConn(strength=strength), today=self.WEDNESDAY)
        self.assertIn('<td class="n">3</td></tr></tbody>', calendar(page))

    def test_cell_text_names_strength_and_each_sport(self):
        cardio = [(date(2026, 3, 24), "Run", 1, Decimal(30), Decimal(5)),
                  (date(2026, 3, 24), "Ride", 1, Decimal(60), Decimal(20)),
                  (date(2026, 3, 25), "Kitesurf", 1, Decimal(40), Decimal(9))]
        _, page = build_html(FakeConn(cardio=cardio))
        cal = calendar(page)
        self.assertIn('<td class="f"><span class="sr">terça, 24/03: força, Corrida, Pedal</span>'
                      '<span class="dots" aria-hidden="true"><i class="dot c-run"></i>'
                      '<i class="dot c-ride"></i></span></td>', cal)
        self.assertIn("quarta, 25/03: Kitesurf", cal)
        self.assertIn('<i class="dot c-other"></i>', cal)
        self.assertIn("domingo, 22/03: sem treino", cal)
        self.assertIn("Força</li>", cal)

    def test_today_follows_sao_paulo_from_the_same_clock(self):
        # Segunda 01:30 em UTC ainda é domingo à noite em São Paulo.
        now = datetime(2026, 3, 30, 1, 30, tzinfo=timezone.utc)
        folder = Path(tempfile.mkdtemp(prefix="painel-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        data = painel.build(folder, connect=FakeConn, now=now)
        self.assertEqual(data["today"], date(2026, 3, 29))
        self.assertEqual(data["calendar_weeks"][-1], date(2026, 3, 23))
        page = (folder / "index.html").read_text(encoding="utf-8")
        self.assertIn("domingo, 29/03: hoje", calendar(page))
        self.assertNotIn("30/03", calendar(page))

    def test_few_data(self):
        conn = FakeConn(strength=[date(2026, 3, 27)],
                        cardio=[(date(2026, 3, 28), "Run", 1, Decimal(32), Decimal("5.1"))])
        _, page = build_html(conn)
        cal = calendar(page)
        self.assertNotIn('class="headline"', cal)
        self.assertEqual(cal.count('<td class="f">'), 1)
        self.assertEqual(cal.count('<i class="dot c-run">'), 1)

    def test_a_source_without_rows_says_so(self):
        data, _ = build_html()
        data["through_cardio"] = None
        cal = calendar(painel.render(data))
        self.assertIn("Força: dados até 29/03/2026 · Cardio: ainda sem dados", cal)
        self.assertNotIn("sem dados</p>", cal.replace("ainda sem dados", ""))



class CycleTests(unittest.TestCase):
    """Emenda 2 do ADR 0015: manchete A + B, semana do mesociclo e próximo treino."""

    def page(self, routines=CYCLE_SESSIONS, cycle=None, **kwargs):
        return build_html(FakeConn(routines=routines, **kwargs), cycle=cycle or cycle_ok())

    def test_headline_counts_closed_cycle_weeks_with_a_and_b(self):
        data, page = self.page()
        cal = calendar(page)
        # 4 semanas fechadas desde 02/03: A + B em 02/03 e 16/03; 09/03 só A; 23/03 tem sessão
        # fora do bloco e A, sem B.
        self.assertIn('<p class="headline"><strong>2 de 4</strong> semanas do ciclo com A + B</p>',
                      cal)
        self.assertIn("extras (C, D) não mudam a conta", cal)
        self.assertEqual(data["cycle"]["state"]["mesocycle_week"], 3)

    def test_week_verdicts_only_inside_the_cycle_and_without_unclassified_sessions(self):
        _, page = self.page()
        rows = {re.search(r'<th scope="row">(\d\d/\d\d)', row).group(1): row
                for row in calendar(page).split("<tr")[2:]}
        self.assertIn('<td class="v"><span aria-hidden="true">sim</span>', rows["02/03"])
        self.assertIn('<td class="v"><span aria-hidden="true">não</span>', rows["09/03"])
        self.assertIn('<td class="v"><span aria-hidden="true">sim</span>', rows["16/03"])
        for week in ("23/02", "23/03", "30/03"):  # antes do ciclo, sessão fora do bloco, atual
            self.assertIn('<td class="v"><span class="sr">sem conta do ciclo</span></td>',
                          rows[week])
        self.assertIn('<th scope="col" class="vh"><span aria-hidden="true">A+B</span>', page)

    def verdicts(self, routines):
        _, page = self.page(routines=routines)
        return {re.search(r'<th scope="row">(\d\d/\d\d)', row).group(1): row
                for row in calendar(page).split("<tr")[2:]}, page

    def test_a_and_b_with_a_session_outside_the_block_is_yes(self):
        routines = [(date(2026, 3, 9), 1, "f1c71c1a-0000-4000-8000-00000000000a"),
                    (date(2026, 3, 10), 1, "f1c71c1a-0000-4000-8000-0000000000ff"),
                    (date(2026, 3, 11), 1, "f1c71c1a-0000-4000-8000-0000000000b1")]
        rows, page = self.verdicts(routines)
        self.assertIn('<td class="v"><span aria-hidden="true">sim</span>', rows["09/03"])
        self.assertIn("<strong>1 de 4</strong> semanas do ciclo com A + B", page)

    def test_only_a_with_a_session_outside_the_block_has_no_verdict(self):
        routines = [(date(2026, 3, 9), 1, "f1c71c1a-0000-4000-8000-00000000000a"),
                    (date(2026, 3, 10), 1, "f1c71c1a-0000-4000-8000-0000000000ff")]
        rows, _ = self.verdicts(routines)
        self.assertIn('<td class="v"><span class="sr">sem conta do ciclo</span></td>',
                      rows["09/03"])
        self.assertIn('<td class="v"><span aria-hidden="true">não</span>', rows["16/03"])

    def test_yes_cells_add_up_to_the_headline(self):
        data, page = self.page()
        yes = calendar(page).count('<span aria-hidden="true">sim</span>')
        self.assertEqual(yes, data["cycle"]["state"]["mesocycle_week"] - 1)

    def test_cells_show_letters_never_ids(self):
        _, page = self.page()
        cal = calendar(page)
        self.assertIn('segunda, 02/03: força, ficha A, Corrida</span><b class="lt" '
                      'aria-hidden="true">A</b>', cal)
        self.assertIn("quinta, 19/03: força, ficha C", cal)
        ids = re.findall(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", CYCLE_NOTE)
        self.assertEqual(len(ids), 5)  # A, C e D com um id, B com dois
        for routine_id in ids:
            self.assertNotIn(routine_id, page)

    def test_cycle_section_from_the_computed_state(self):
        _, page = self.page()
        cycle = page.split('<section id="ciclo">')[1].split("</section>")[0]
        self.assertIn("<span>Semana do mesociclo</span><strong>3 de 6</strong>", cycle)
        self.assertIn("<span>Próximo treino</span><strong>ficha B</strong>", cycle)
        self.assertIn("<span>Última sessão</span><strong>ficha A em 26/03/2026</strong>", cycle)
        self.assertIn("<span>Esta semana</span><strong>nenhuma ficha feita; falta A, B para A + B"
                      "</strong>", cycle)
        self.assertIn("Sem proposta registrada para o próximo treino.", cycle)
        self.assertIn("1 sessão sem ficha do bloco do ciclo fica fora da conta; uma semana com "
                      "sessão assim e sem A + B fica sem veredito", cycle)
        self.assertNotIn("RPE", cycle)
        order = [page.index(f'<section id="{a}">') for a in ("consistencia", "ciclo", "progressao")]
        self.assertEqual(order, sorted(order))

    def test_without_a_valid_block_only_days(self):
        for status in ("not_configured", "invalid_block", "unavailable"):
            _, page = self.page(cycle={"status": status})
            cal = calendar(page)
            self.assertNotIn('class="headline"', cal)
            self.assertNotIn('class="v"', cal)
            self.assertNotIn('class="lt"', cal)
            self.assertIn('<td class="f">', cal)
            cycle = page.split('<section id="ciclo">')[1].split("</section>")[0]
            self.assertIn(painel.CYCLE_UNAVAILABLE[status], cycle)
        data, _ = build_html()
        self.assertEqual(data["cycle"], {"status": "not_configured"})

    def test_a_denied_query_leaves_the_page_without_the_cycle(self):
        data, page = self.page(deny_routine=True)
        self.assertEqual(data["cycle"]["status"], "unavailable")
        self.assertIn('<section id="progressao">', page)

    def test_first_cycle_week(self):
        block = painel.mcp_cycle.parse_cycle_block(
            CYCLE_NOTE.replace("ciclo_inicio: 2026-03-02", "ciclo_inicio: 2026-03-30"))
        _, page = self.page(cycle={"status": "ok", "block": block})
        self.assertIn("<strong>Primeira semana</strong> do ciclo", calendar(page))
        self.assertIn("<strong>1 de 6</strong>", page)


class CycleNoteTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="painel ciclo "))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def note(self, text, name="Nota do ciclo fictício.md"):
        path = self.folder / "pasta com espaços" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_path_with_spaces_from_the_variable_is_used_whole(self):
        path = self.note(CYCLE_NOTE)
        self.assertIn(" ", str(path))
        with patch.dict(os.environ, {painel.CYCLE_NOTE_VAR: str(path)}), \
                patch.object(painel, "load_env"):
            cycle = painel.load_cycle()
        self.assertEqual(cycle["status"], "ok")
        self.assertEqual(cycle["block"].week_counts_with, ("A", "B"))

    def test_states(self):
        with patch.dict(os.environ, {painel.CYCLE_NOTE_VAR: ""}), patch.object(painel, "load_env"):
            self.assertEqual(painel.load_cycle(), {"status": "not_configured"})
        self.assertEqual(painel.load_cycle(self.folder / "não existe.md"),
                         {"status": "unavailable"})
        self.assertEqual(painel.load_cycle(self.note("# Sem bloco\n")),
                         {"status": "not_configured"})
        bad = CYCLE_NOTE.replace("ciclo_semanas: 6", "ciclo_semanas: seis")
        self.assertEqual(painel.load_cycle(self.note(bad)), {"status": "invalid_block"})

    def test_run_names_only_the_state_never_the_path(self):
        path = self.note(CYCLE_NOTE.replace("ciclo_semanas: 6", "ciclo_semanas: seis"))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = painel.run(SimpleNamespace(saida=self.folder / "saida", exigir_fresco=True),
                              today=TODAY, now=NOW, connect=FakeConn, cycle_note=path)
        self.assertEqual(code, 0)
        self.assertIn("estado do ciclo invalid_block", err.getvalue())
        self.assertNotIn("fictício", out.getvalue() + err.getvalue())
        self.assertNotIn("espaços", out.getvalue() + err.getvalue())


# Bloco de metas inventado, no front matter de uma nota de volume fictícia.
VOLUME_NOTE = """---
titulo: Volume fictício
meta_series_quadriceps: 10
meta_series_upper_back: 3
---
# Volume semanal fictício
"""


class MuscleTargetTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="painel volume "))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def note(self, text, name="Nota de volume fictícia.md"):
        path = self.folder / "pasta com espaços" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def grid(self, targets):
        data = painel.collect(FakeConn(), TODAY, NOW, None, targets)
        return painel.render(data).split('<section id="semanas">')[1].split("</section>")[0]

    def test_valid_block(self):
        self.assertEqual(painel.parse_targets(VOLUME_NOTE), {"quadriceps": 10, "upper_back": 3})
        loaded = painel.load_targets(self.note(VOLUME_NOTE))
        self.assertEqual(loaded, {"status": "ok", "targets": {"quadriceps": 10, "upper_back": 3}})

    def test_positions_against_each_muscle_target(self):
        self.assertEqual([painel.target_position(v, 10) for v in (None, 9.5, 10, 10.5)],
                         ["abaixo da meta", "abaixo da meta", "meta atingida", "meta atingida"])
        grid = self.grid({"status": "ok", "targets": {"quadriceps": 10, "upper_back": 3}})
        self.assertIn('<td class="q4 at">10<span class="sr">meta atingida de 10</span></td>', grid)
        self.assertIn('<td class="q5 at">12,5<span class="sr">meta atingida de 10</span></td>',
                      grid)
        self.assertNotIn("acima", grid)
        # Semana atual, parcial: sem marca nem texto de meta.
        self.assertIn('<td class="q2 partial">3</td>', grid)
        self.assertIn("<span>Abaixo da meta</span><strong>Costas (parte alta) (0 de 3)</strong>",
                      grid)
        self.assertIn("<span>Meta atingida</span><strong>Quadríceps (12,5 de 10)</strong>", grid)
        self.assertEqual(grid.count("<li><span>"), 2)
        self.assertIn("nota de volume semanal da metodologia", grid)
        # Referência, nunca alerta: as marcas usam a cor do texto da célula.
        self.assertIn(".grid td.at{box-shadow:inset 0 -3px 0 currentColor}", painel.STYLE)

    def test_half_sets_around_the_target(self):
        rows = [(date(2026, 3, 16), "quadriceps", Decimal("10.5")),
                (date(2026, 3, 23), "quadriceps", Decimal("9.5")),
                (date(2026, 3, 30), "quadriceps", Decimal(2))]

        class Conn(FakeConn):
            def rows(self, sql):
                if "FROM v_weekly_volume_by_muscle" in sql:
                    return rows
                return super().rows(sql)

        data = painel.collect(Conn(), TODAY, NOW, None, {"status": "ok",
                                                          "targets": {"quadriceps": 10}})
        grid = painel.render(data).split('<section id="semanas">')[1].split("</section>")[0]
        self.assertIn('10,5<span class="sr">meta atingida de 10</span>', grid)
        self.assertIn('9,5<span class="sr">abaixo da meta de 10</span>', grid)
        self.assertIn("<span>Abaixo da meta</span><strong>Quadríceps (9,5 de 10)</strong>", grid)

    def test_known_muscles_are_the_hevy_muscle_groups(self):
        # As 20 chaves do enum MuscleGroup da API do Hevy, a única fonte da visão.
        hevy = {"abdominals", "abductors", "adductors", "biceps", "calves", "cardio", "chest",
                "forearms", "full_body", "glutes", "hamstrings", "lats", "lower_back", "neck",
                "other", "quadriceps", "shoulders", "traps", "triceps", "upper_back"}
        self.assertEqual(set(painel.MUSCLES), hevy)

    def test_muscle_without_a_key_shows_only_the_sets(self):
        grid = self.grid({"status": "ok", "targets": {"quadriceps": 10}})
        back = grid.split('<th scope="row">Costas (parte alta)</th>')[1].split("</tr>")[0]
        self.assertNotIn("meta", back)
        self.assertNotIn(" at", back)
        self.assertNotIn("Costas", grid.split('<div class="scroll"')[0])

    def test_without_targets_only_the_sets(self):
        for status in ("not_configured", "invalid_block", "unavailable"):
            grid = self.grid({"status": status})
            self.assertNotIn("da meta", grid)
            self.assertNotIn(' at"', grid)
            self.assertNotIn("<h3>Semana de", grid)
            self.assertIn(painel.TARGETS_UNAVAILABLE[status], grid)
        data, _ = build_html()
        self.assertEqual(data["targets"], {"status": "not_configured"})

    def test_each_invalid_block_fails_closed(self):
        cases = {
            "músculo desconhecido": "meta_series_quadriceps: 10\nmeta_series_asas: 4\n",
            "zero": "meta_series_quadriceps: 0\n",
            "negativo": "meta_series_quadriceps: -2\n",
            "decimal": "meta_series_quadriceps: 10.5\n",
            "texto": "meta_series_quadriceps: dez\n",
            "vazio": "meta_series_quadriceps:\n",
            "repetida": "meta_series_quadriceps: 10\nmeta_series_quadriceps: 12\n",
            "indentada": "  meta_series_quadriceps: 10\n",
            "entre aspas": '"meta_series_quadriceps": 10\n',
            "com hífen": "meta-series-quadriceps: 10\n",
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(painel.load_targets(self.note("---\n" + body + "---\n")),
                                 {"status": "invalid_block"})
        self.assertEqual(painel.load_targets(self.note("---\nmeta_series_quadriceps: 10\n")),
                         {"status": "invalid_block"})

    def test_missing_variable_file_or_block(self):
        with patch.dict(os.environ, {painel.TARGETS_NOTE_VAR: ""}), patch.object(painel, "load_env"):
            self.assertEqual(painel.load_targets(), {"status": "not_configured"})
        self.assertEqual(painel.load_targets(self.folder / "não existe.md"),
                         {"status": "unavailable"})
        self.assertEqual(painel.load_targets(self.note("# Sem bloco\n")),
                         {"status": "not_configured"})
        self.assertEqual(painel.load_targets(self.note("---\ntitulo: x\n---\n")),
                         {"status": "not_configured"})

    def test_path_with_spaces_from_the_variable_is_used_whole(self):
        path = self.note(VOLUME_NOTE)
        self.assertIn(" ", str(path))
        with patch.dict(os.environ, {painel.TARGETS_NOTE_VAR: str(path)}), \
                patch.object(painel, "load_env"):
            self.assertEqual(painel.load_targets()["status"], "ok")

    def test_stderr_names_only_the_state_never_the_path(self):
        path = self.note("---\nmeta_series_quadriceps: dez\n---\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = painel.run(SimpleNamespace(saida=self.folder / "saida", exigir_fresco=True),
                              today=TODAY, now=NOW, connect=FakeConn, cycle_note="",
                              volume_note=path)
        self.assertEqual(code, 0)
        self.assertIn("metas por músculo invalid_block", err.getvalue())
        for leak in ("fictícia", "espaços", "dez", "meta_series"):
            self.assertNotIn(leak, out.getvalue() + err.getvalue())


class FreshnessTests(unittest.TestCase):
    def test_two_days_is_the_limit(self):
        self.assertFalse(painel.is_stale(NOW - timedelta(days=2), NOW))
        self.assertTrue(painel.is_stale(NOW - timedelta(days=2, seconds=1), NOW))
        self.assertTrue(painel.is_stale(None, NOW))


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="painel-test-"))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def args(self, fresh=False):
        return SimpleNamespace(saida=self.folder, exigir_fresco=fresh)

    def test_atomic_write_replaces_and_leaves_no_temp_file(self):
        painel.write_atomic(self.folder, "velha")
        painel.write_atomic(self.folder, "nova")
        self.assertEqual((self.folder / "index.html").read_text(encoding="utf-8"), "nova")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["index.html"])

    def test_failed_write_keeps_the_old_page(self):
        painel.write_atomic(self.folder, "ontem")
        with patch.object(os, "replace", side_effect=OSError("disco")), \
                self.assertRaises(OSError):
            painel.write_atomic(self.folder, "hoje")
        self.assertEqual((self.folder / "index.html").read_text(encoding="utf-8"), "ontem")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["index.html"])

    def test_run_prints_only_counts_and_fails_on_stale_data_after_writing(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = painel.run(self.args(fresh=True), today=TODAY, now=NOW,
                              connect=lambda: FakeConn(last_sync=NOW - timedelta(days=5)))
        self.assertEqual(code, painel.STALE_EXIT)
        self.assertTrue((self.folder / "index.html").exists())
        self.assertRegex(out.getvalue(), r"^Painel gerado: \d+ linhas lidas\.\n$")
        self.assertNotIn("Exercicio", out.getvalue() + err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(painel.run(self.args(fresh=False), today=TODAY, now=NOW,
                                        connect=lambda: FakeConn(last_sync=None)), 0)
            self.assertEqual(painel.run(self.args(fresh=True), today=TODAY, now=NOW,
                                        connect=FakeConn), 0)

    def test_missing_url_is_a_config_error_without_falling_back(self):
        with patch.dict(os.environ, {painel.URL_VAR: "", "DATABASE_URL": "postgresql://x"}), \
                patch.object(painel, "load_env"), self.assertRaises(painel.ConfigError):
            painel.connect_readonly()


class JobTests(unittest.TestCase):
    def test_painel_job_runs_the_module_with_the_freshness_check(self):
        calls, pings = [], []

        def runner(cmd, cwd=None):
            calls.append(cmd[1:])
            return SimpleNamespace(returncode=painel.STALE_EXIT)

        with patch.object(job, "ping", lambda base, suffix="", body=None:
                          pings.append((suffix, body))), \
                patch.dict(os.environ, {"HEALTHCHECK_URL_PAINEL": "https://hc-ping.example/p"}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(job.run("painel", runner), painel.STALE_EXIT)
        self.assertEqual(calls, [["-m", "treino_evolucao", "painel", "--exigir-fresco"]])
        self.assertEqual([suffix for suffix, _ in pings], ["/start", "/fail"])
        self.assertNotIn("hc-ping", pings[-1][1])


# Plano vivo inventado, no formato livre que o agente de treino escreve.
LIVING_PLAN = """---
atualizado: 2026-03-28
---
# Plano do ciclo fictício

## Volume

Texto fictício de volume.

## Proposta para o próximo treino

Ficha B, foco fictício em costas.
Subir a carga só se a técnica permitir.

- Remada fictícia 3x10
- Puxada fictícia 3x12

### Detalhe

Nota fictícia de detalhe.

## Depois

Fora da proposta.
"""


class LivingPlanTests(unittest.TestCase):
    """Emenda 3 do ADR 0015: a proposta do próximo treino, do plano vivo."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="painel plano "))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def note(self, text, name=None):
        path = self.folder / "pasta do agente fictícia" / (name or painel.PLAN_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        stamp = datetime(2026, 3, 28, 15, tzinfo=timezone.utc).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def section(self, plan):
        data = painel.collect(FakeConn(routines=CYCLE_SESSIONS), TODAY, NOW, cycle_ok(),
                              plan=plan)
        page = painel.render(data)
        return page.split('<section id="ciclo">')[1].split("</section>")[0]

    def test_section_up_to_the_next_heading_of_the_same_level(self):
        plan = painel.load_plan(self.note(LIVING_PLAN))
        self.assertEqual(plan["status"], "ok")
        self.assertIn("### Detalhe", plan["text"])
        self.assertNotIn("Fora da proposta", plan["text"])
        self.assertNotIn("Texto fictício de volume", plan["text"])
        cycle = self.section(plan)
        self.assertIn("<h3>Proposta para o próximo treino</h3>", cycle)
        self.assertIn("atualizado em 28/03/2026", cycle)
        self.assertIn("<p>Ficha B, foco fictício em costas.<br>Subir a carga só se a técnica "
                      "permitir.</p>", cycle)
        self.assertIn("<ul><li>Remada fictícia 3x10</li><li>Puxada fictícia 3x12</li></ul>", cycle)
        self.assertNotIn("Sem proposta registrada", cycle)
        self.assertNotIn("RPE", cycle)

    def test_missing_empty_or_lookalike_section_says_no_proposal(self):
        cases = {
            "no_section": "# Plano fictício\n\n## Volume\n\nTexto.\n",
            "empty": "## Proposta para o próximo treino\n\n   \n## Depois\n\nTexto.\n",
        }
        lookalikes = ("### Proposta para o próximo treino\n\nTexto fictício.\n",
                      "## Proposta para o próximo treino (rascunho)\n\nTexto fictício.\n",
                      "## proposta para o próximo treino\n\nTexto fictício.\n",
                      "```\n## Proposta para o próximo treino\n```\nTexto fictício.\n")
        for status, text in cases.items():
            self.assertEqual(painel.load_plan(self.note(text)), {"status": status})
        for text in lookalikes:
            self.assertEqual(painel.load_plan(self.note(text)), {"status": "no_section"}, text)
        for plan in ({"status": "no_section"}, {"status": "empty"}, None):
            cycle = self.section(plan)
            self.assertIn("Sem proposta registrada para o próximo treino.", cycle)
            self.assertNotIn('<div class="plan">', cycle)

    def test_limits_and_file_name_come_from_the_agent_notes(self):
        from treino_evolucao import mcp_agent_notes
        self.assertEqual(painel.PLAN_FILE, mcp_agent_notes.PLAN_NAME)
        self.assertEqual(painel.PLAN_MAX_BYTES, mcp_agent_notes.MAX_BYTES)

    def test_subheading_becomes_a_bold_paragraph_without_hashes(self):
        cycle = self.section(painel.load_plan(self.note(LIVING_PLAN)))
        self.assertIn('<p class="sub"><strong>Detalhe</strong></p><p>Nota fictícia de detalhe.</p>',
                      cycle)
        self.assertNotIn("###", cycle)
        html_text = painel.plan_html("Texto fictício\n#### <b>Sub</b> & mais\n- item fictício\n#")
        self.assertEqual(html_text, '<p>Texto fictício</p><p class="sub"><strong>&lt;b&gt;Sub'
                                    '&lt;/b&gt; &amp; mais</strong></p><ul><li>item fictício</li>'
                                    '</ul>')

    def test_shown_also_without_the_cycle_block(self):
        plan = painel.load_plan(self.note(LIVING_PLAN))
        data = painel.collect(FakeConn(), TODAY, NOW, {"status": "not_configured"}, plan=plan)
        cycle = painel.render(data).split('<section id="ciclo">')[1].split("</section>")[0]
        self.assertIn("Remada fictícia 3x10", cycle)

    def test_html_and_script_come_out_escaped(self):
        text = ("## Proposta para o próximo treino\n\n<script>alert(1)</script>\n"
                "- <img src=x onerror=alert(2)> **negrito** [link](javascript:alert(3))\n")
        cycle = self.section(painel.load_plan(self.note(text)))
        self.assertNotIn("<script>", cycle)
        self.assertNotIn("<img", cycle)
        self.assertNotIn("<strong>negrito", cycle)
        self.assertNotIn("<a ", cycle)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", cycle)
        self.assertIn("<li>&lt;img src=x onerror=alert(2)&gt; **negrito** "
                      "[link](javascript:alert(3))</li>", cycle)

    def test_long_text_is_clipped_with_an_ellipsis(self):
        long_line = "palavra fictícia " * 200
        plan = painel.load_plan(self.note("## Proposta para o próximo treino\n\n" + long_line))
        self.assertLessEqual(len(plan["text"]), painel.PLAN_MAX_CHARS + 1)
        self.assertTrue(plan["text"].endswith("…"))
        many = "\n".join(f"- item fictício {i}" for i in range(60))
        plan = painel.load_plan(self.note("## Proposta para o próximo treino\n" + many))
        self.assertEqual(len(plan["text"].splitlines()), painel.PLAN_MAX_LINES)
        self.assertTrue(plan["text"].endswith("…"))
        self.assertNotIn("item fictício 59", plan["text"])

    def test_ids_are_hidden_before_the_text_is_clipped(self):
        routine_id = "f1c71c1a-0b2d-4e5f-8a9b-0123456789ab"
        start = "## Proposta para o próximo treino\n"
        for name, value in {"hífens": routine_id, "maiúsculas": routine_id.upper(),
                            "sem hífens": routine_id.replace("-", ""),
                            "outro traço": routine_id.replace("-", "\u2013")}.items():
            with self.subTest(name):
                plan = painel.load_plan(self.note(f"---\nx: {value}\n---\n{start}Ficha B: {value}.\n"))
                self.assertEqual(plan["text"], "Ficha B: [hidden id].")
                self.assertIn("Ficha B: [hidden id].", self.section(plan))
        with self.subTest("cortado no fim do arquivo"):
            plan = painel.load_plan(self.note(f"{start}Ficha B: {routine_id[:20]}"))
            self.assertEqual(plan["text"], "Ficha B: [hidden id]")
        for size in range(len(routine_id) + 1):  # o corte cai em cada caractere do id
            with self.subTest("em cima do corte", size=size):
                pad = "x" * (painel.PLAN_MAX_CHARS - size)
                plan = painel.load_plan(self.note(f"{start}{pad}{routine_id} resto {'y ' * 50}"))
                shown = plan["text"].removesuffix("…")
                self.assertTrue(f"{pad}[hidden id] resto {'y ' * 50}".startswith(shown), shown[-40:])
                self.assertGreaterEqual(len(shown), len(pad) + size - 1)  # menos o espaço final

    def test_variable_and_file_missing(self):
        with patch.dict(os.environ, {painel.PLAN_NOTE_VAR: ""}), patch.object(painel, "load_env"):
            self.assertEqual(painel.load_plan(), {"status": "not_configured"})
        self.assertEqual(painel.load_plan(self.folder / "não existe.md"),
                         {"status": "unavailable"})
        self.assertEqual(painel.load_plan(self.folder), {"status": "unavailable"})

    def test_path_with_spaces_from_the_variable_is_used_whole(self):
        path = self.note(LIVING_PLAN)
        self.assertIn(" ", str(path))
        with patch.dict(os.environ, {painel.PLAN_NOTE_VAR: str(path)}), \
                patch.object(painel, "load_env"):
            plan = painel.load_plan()
        self.assertEqual(plan["status"], "ok")
        self.assertEqual(plan["updated"], datetime(2026, 3, 28, 15, tzinfo=timezone.utc))

    def test_run_names_only_the_state_never_the_path_or_text(self):
        for text, status in (("# Sem proposta fictícia\n", "no_section"), (LIVING_PLAN, None)):
            path = self.note(text)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = painel.run(SimpleNamespace(saida=self.folder / "saida", exigir_fresco=False),
                                  today=TODAY, now=NOW, connect=FakeConn, living_plan=path)
            self.assertEqual(code, 0)
            logged = out.getvalue() + err.getvalue()
            if status:
                self.assertIn(f"proposta do plano vivo {status}", err.getvalue())
            else:
                self.assertNotIn("plano vivo", logged)
            for secret in ("fictícia", "fictício", "Remada", "Plano do ciclo", "pasta do agente"):
                self.assertNotIn(secret, logged)


if __name__ == "__main__":
    unittest.main()
