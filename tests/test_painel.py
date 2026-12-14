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

    def __init__(self, last_sync=NOW - timedelta(hours=20), empty=False, exercises=None):
        self.sql, self.last_sync, self.empty = [], last_sync, empty
        self.exercises = exercises

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rows(self, sql):
        if self.empty and "max(" not in sql and "v_hevy_sync" not in sql:
            return []
        if "FROM v_daily_exercise_volume" in sql and self.exercises:
            return self.exercises
        if "FROM v_daily_exercise_volume" in sql:
            return [("Exercicio <A>", Decimal(18), 6, Decimal(1200)),
                    ("Exercicio B", Decimal(9), 7, Decimal(800))]
        if "FROM v_daily_volume_by_muscle" in sql:
            return [("musculo_a", Decimal(22)), ("musculo_b", Decimal("4.5"))]
        if "GROUP BY sport_type" in sql:
            return [("Run", 4, Decimal(95), Decimal("12.5")), ("Ride", 2, Decimal(60), Decimal(20))]
        if "FROM v_daily_cardio_by_sport" in sql:
            return [(date(2026, 3, 2), "Run", 1, Decimal(30), Decimal(5)),
                    (date(2026, 3, 3), "Ride", 1, Decimal(60), Decimal(20)),
                    (date(2026, 3, 24), "Swim", 1, Decimal(20), Decimal(1))]
        if "FROM v_weekly_volume_by_muscle" in sql:
            return [(date(2026, 3, 16), "musculo_a", Decimal(10)),
                    (date(2026, 3, 23), "musculo_a", Decimal("12.5")),
                    (date(2026, 3, 23), "musculo_b", Decimal(3))]
        if "FROM v_canonical_equipment" in sql:
            return [("Maquina A", "machine"), ("Barra B", "barbell"), ("Halter C", "dumbbell"),
                    ("Misto D", "barbell"), ("Misto D", "dumbbell"), ("Log E", None)]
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
                if "v_hevy_sync_freshness" in sql:
                    return (conn.last_sync,)
                return (TODAY - timedelta(days=1),)

        return Result()


def build_html(conn=None):
    data = painel.collect(conn or FakeConn(), TODAY, NOW)
    return data, painel.render(data)


class QueryTests(unittest.TestCase):
    def test_sql_reads_only_views_and_never_a_forbidden_column(self):
        conn = FakeConn()
        build_html(conn)
        for sql, _params in conn.sql:
            self.assertRegex(sql, r"FROM v_[a-z_]+")
            self.assertNotRegex(sql.lower(), r"\bfrom (workouts|sets|exercises|sync_state|"
                                             r"cardio_sessions)\b")
            for column in mcp_data.FORBIDDEN_COLUMNS | {"workout_id", "routine_id",
                                                        "primary_muscle", "iso_week"}:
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
        self.assertIn("Exercicio &lt;A&gt;: 18 séries em 6 sessões", page)
        self.assertNotIn("<A>", page)

    def test_every_screen_says_data_through(self):
        _, page = build_html()
        self.assertEqual(page.count("Dados até 29/03/2026"), 4)
        for anchor in ("janela", "semanas", "progressao", "cardio"):
            self.assertIn(f'<section id="{anchor}">', page)

    def test_static_tabs_default_to_30_days(self):
        _, page = build_html()
        self.assertIn('<input type="radio" name="janela" id="j30" checked>', page)
        self.assertEqual(len(re.findall(r'type="radio" name="janela"', page)), 3)

    def test_top_by_sessions_is_not_cut_by_the_top_by_sets(self):
        rows = [(f"Exercicio {i:02d}", Decimal(30 - i), 3, Decimal(100)) for i in range(11)]
        rows.append(("Exercicio frequente", Decimal(16), 8, Decimal(100)))
        _, page = build_html(FakeConn(exercises=rows))
        self.assertIn("Exercicio frequente: 8 sessões", page)
        self.assertNotIn("Exercicio frequente: 16 séries", page)
        self.assertEqual(page.count("Exercicio 10: 20 séries"), 0)

    def test_cardio_split_by_sport_with_30_day_totals(self):
        _, page = build_html()
        self.assertIn("Corrida: 95 min, 12,5 km, 4 sessões", page)
        self.assertIn("Pedal: 60 min, 20 km, 2 sessões", page)
        self.assertIn("Minutos em movimento por semana", page)

    def test_empty_database_still_renders(self):
        data, page = build_html(FakeConn(empty=True))
        self.assertEqual(data["progression"], [])
        self.assertIn("Nenhuma série nas últimas 12 semanas.", page)

    def test_stale_banner(self):
        _, fresh = build_html()
        self.assertNotIn('class="stale"', fresh)
        _, stale = build_html(FakeConn(last_sync=NOW - timedelta(days=3)))
        self.assertIn('class="stale"', stale)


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


if __name__ == "__main__":
    unittest.main()
