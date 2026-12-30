"""Quick start fictício contra um Postgres de verdade: migrations, imports duas vezes, verify.

Roda só com TREINO_TEST_DATABASE_URL apontando para um servidor onde o usuário
pode criar bancos (no CI, o Postgres de serviço). O teste cria um banco novo com
nome aleatório, roda tudo nele e apaga no fim: nenhum banco existente é tocado.
Os dados são os fictícios de examples/.
"""

import asyncio
import contextlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from tests.fakes import run_with_fake_sources as fake_sources

ROOT = Path(__file__).resolve().parents[1]
SERVER_URL = os.environ.get("TREINO_TEST_DATABASE_URL", "")
TABLES = ("exercises", "workouts", "sets", "cardio_sessions", "exercise_hevy_templates")
VIEWS = ("v_session_summary", "v_weekly_volume_by_muscle", "v_exercise_progression", "v_weekly_cardio",
         "v_session_routine", "v_daily_exercise_volume", "v_daily_volume_by_muscle",
         "v_daily_cardio_by_sport", "v_canonical_equipment")
DASHBOARD_MIGRATION = "20261214120000_dashboard_views_and_role.sql"


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class QuickStartDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        cls.psycopg = psycopg
        cls.dbname = f"treino_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{cls.dbname}"')
        # addClassCleanup, e não tearDownClass: roda também quando setUpClass falha no meio.
        cls.addClassCleanup(cls.drop_database)
        params = conninfo_to_dict(SERVER_URL)
        params["dbname"] = cls.dbname
        cls.url = make_conninfo(**params)

        # Raiz temporária: data/ e reports/ não sujam o checkout.
        cls.root = Path(tempfile.mkdtemp(prefix="treino-root-"))
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)
        # Cópia, e não symlink: no Windows, criar symlink exige privilégio.
        for name in ("examples", "supabase"):
            shutil.copytree(ROOT / name, cls.root / name)
        shutil.copy2(ROOT / "exercise_aliases.csv", cls.root)
        shutil.copytree(ROOT / "examples" / "hevy", cls.root / "data" / "raw")

    @classmethod
    def drop_database(cls):
        with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{cls.dbname}" WITH (FORCE)')

    def env(self, **extra):
        return {**os.environ, "DATABASE_URL": self.url, "TREINO_ROOT": str(self.root),
                "OBSIDIAN_LOGS_DIR": str(self.root / "examples" / "obsidian"),
                # OBSIDIAN_LOGS_DIR conta como dado real: o CSV de exemplo vai explícito.
                "EXERCISE_ALIASES_FILE": str(self.root / "exercise_aliases.csv"),
                "TREINO_NOTES_DIR": str(self.root / "examples" / "notes"),
                "PYTHONIOENCODING": "utf-8", **extra}

    def treino(self, *args, **extra):
        env = self.env(**extra)
        result = subprocess.run([sys.executable, "-m", "treino_evolucao", *args],
                                env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, f"treino {' '.join(args)}:\n{result.stderr}")
        return result.stdout

    def counts(self):
        with self.psycopg.connect(self.url) as conn:
            return {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                    for name in TABLES + VIEWS}

    def test_quick_start_is_idempotent_and_verified(self):
        self.assertIn("Migration aplicada", self.treino("init-db"))
        self.treino("import-hevy")
        self.treino("aliases", "apply")
        self.treino("import-obsidian")
        first = self.counts()
        self.assertGreater(first["workouts"], 0)
        self.assertGreater(first["sets"], 0)
        for view in VIEWS[:3]:
            self.assertGreater(first[view], 0, view)

        # Rodar de novo não muda nada: migrations já aplicadas, upserts por chave natural.
        self.assertNotIn("Migration aplicada", self.treino("init-db"))
        self.treino("import-hevy")
        self.treino("aliases", "apply")
        self.treino("import-obsidian")
        self.assertEqual(self.counts(), first)

        self.assertIn("iguais às da view", self.treino("verify"))
        self.treino("report", "--all")
        self.treino("load-steps")
        self.assertTrue(list((self.root / "reports").glob("relatorio-*.md")))

        self.check_mcp_read_only_role()
        self.check_dashboard_role()

    def role_url(self, role, password):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        params = conninfo_to_dict(self.url)
        params.update(user=role, password=password)
        return make_conninfo(**params)

    def check_dashboard_role(self):
        """Papel treino_painel (ADR 0015): só as colunas da página, nenhuma tabela."""
        from psycopg import errors

        password = secrets.token_urlsafe(24)
        out = self.treino("setup", "painel-role", TREINO_PAINEL_PASSWORD=password)
        self.assertNotIn(password, out)
        allowed = {
            "v_daily_exercise_volume": ("date", "canonical_name", "effective_sets",
                                        "effective_tonnage_kg", "sessions"),
            "v_daily_volume_by_muscle": ("date", "muscle", "effective_sets"),
            "v_weekly_volume_by_muscle": ("week_start", "muscle", "effective_sets"),
            "v_exercise_progression": ("date", "canonical_name", "best_e1rm", "max_weight_kg"),
            "v_canonical_equipment": ("canonical_name", "equipment"),
            "v_daily_cardio_by_sport": ("date", "sport_type", "sessions", "moving_minutes", "km"),
            "v_hevy_sync_freshness": ("last_hevy_sync",),
            # Emenda 2 do ADR 0015: as mesmas quatro colunas do treino_mcp.
            "v_session_routine": ("date", "seq", "source", "routine_id"),
        }
        with self.psycopg.connect(self.role_url("treino_painel", password), autocommit=True) as conn:
            for view, columns in allowed.items():
                conn.execute(f"SELECT {', '.join(columns)} FROM {view} LIMIT 1")
            self.assertTrue(mcp_data_totals(conn)["exercises"])
            denied = ("SELECT title FROM v_session_summary LIMIT 1",
                      "SELECT date FROM v_session_summary LIMIT 1",
                      "SELECT workout_id FROM v_exercise_progression LIMIT 1",
                      "SELECT primary_muscle FROM v_daily_exercise_volume LIMIT 1",
                      "SELECT iso_week FROM v_weekly_volume_by_muscle LIMIT 1",
                      "SELECT workout_id FROM v_session_routine LIMIT 1",
                      "SELECT template_id FROM v_exercise_hevy_template LIMIT 1")
            for statement in denied:
                with self.assertRaises(errors.InsufficientPrivilege, msg=statement):
                    conn.execute(statement)
            # As consultas reais da página rodam com o papel (colunas de WHERE e ORDER BY inclusive).
            from datetime import datetime, timezone

            from treino_evolucao import painel
            last_day = painel._max_date(conn, "v_daily_exercise_volume")
            data = painel.collect(conn, last_day, datetime.now(timezone.utc))
            self.assertTrue(data["windows"][90]["exercises"])
            self.assertGreater(data["rows"], 0)
            self.assertTrue(data["stale"])  # o quick start não grava cursor do Hevy
            self.assertEqual(data["cycle"], {"status": "not_configured"})
            # Com um bloco fictício, a consulta do ciclo roda com o papel (WHERE e ORDER BY).
            block = painel.mcp_cycle.parse_cycle_block(
                "---\nciclo_inicio: 2000-01-03\nciclo_semanas: 6\nfila_alternada: [A, B]\n"
                "semana_conta_com: [A, B]\nrotina_A: f1c71c1a-0000-4000-8000-00000000000a\nrotina_B: f1c71c1a-0000-4000-8000-00000000000b\n---\n")
            cycle = painel.collect_cycle(conn, {"status": "ok", "block": block}, last_day)
            self.assertEqual(cycle["status"], "ok")
            conn.execute("SET default_transaction_read_only = off")
            for statement in ("SELECT * FROM workouts LIMIT 1", "SELECT * FROM sync_state",
                              "SELECT * FROM cardio_sessions LIMIT 1",
                              "INSERT INTO workouts DEFAULT VALUES", "CREATE TABLE x (id int)",
                              "CREATE TEMP TABLE x (id int)"):
                with self.assertRaises(errors.InsufficientPrivilege, msg=statement):
                    conn.execute(statement)
        self.check_dashboard_page(self.role_url("treino_painel", password))

    def check_dashboard_page(self, painel_url):
        """`treino painel` com o papel: página gerada, sem título de treino, e o job falha com dado velho."""
        out_dir = self.root / "data" / "painel"
        with self.psycopg.connect(self.url) as conn:
            last_day = conn.execute("SELECT max(date) FROM v_daily_exercise_volume").fetchone()[0]
        args = ("painel", "--saida", str(out_dir), "--hoje", last_day.isoformat())
        env = {"TREINO_PAINEL_DATABASE_URL": painel_url, "DATABASE_URL": ""}
        out = self.treino(*args, **env)
        self.assertRegex(out, r"^Painel gerado: \d+ linhas lidas\.\n$")
        page = (out_dir / "index.html").read_text(encoding="utf-8")
        with self.psycopg.connect(self.url) as conn:
            titles = [t for (t,) in conn.execute("SELECT DISTINCT title FROM workouts "
                                                 "WHERE length(title) > 3")]
        self.assertTrue(titles)
        for title in titles:
            self.assertNotIn(title, page)
        self.assertIn('<table class="cal">', page)
        self.assertNotIn("<text", page)
        self.assertNotRegex(page, r"https?:")
        self.assertNotIn("<script", page)

        self.check_dashboard_cycle(args, env, last_day)

        stale = subprocess.run([sys.executable, "-m", "treino_evolucao", *args, "--exigir-fresco"],
                               env=self.env(**env), capture_output=True, text=True)
        self.assertEqual(stale.returncode, 3, stale.stderr)
        with self.psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO sync_state (key, value) VALUES ('hevy_events_since', %s)",
                         (datetime_now_iso(),))
        self.treino(*args, "--exigir-fresco", **env)

    def check_dashboard_cycle(self, args, env, last_day):
        """Nota do ciclo fictícia (caminho com espaços): com o grant a página traz o ciclo; sem
        ele (migration ainda não aplicada à mão), sai mesmo assim, só com os dias."""
        from datetime import timedelta

        note = self.root / "pasta com espaços" / "Nota do ciclo.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        start = (last_day - timedelta(days=21)).isoformat()
        note.write_text(f"---\nciclo_inicio: {start}\nciclo_semanas: 6\nfila_alternada: [A, B]\n"
                        "semana_conta_com: [A, B]\nrotina_A: f1c71c1a-0000-4000-8000-00000000000a\n"
                        "rotina_B: f1c71c1a-0000-4000-8000-00000000000b\n---\n", encoding="utf-8")
        env = {**env, "TREINO_PAINEL_CYCLE_NOTE": str(note)}
        page = self.root / "data" / "painel" / "index.html"
        ok = subprocess.run([sys.executable, "-m", "treino_evolucao", *args],
                            env=self.env(**env), capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertNotIn("estado do ciclo", ok.stderr)
        self.assertIn("<span>Semana do mesociclo</span>", page.read_text(encoding="utf-8"))
        grant = "(date, seq, source, routine_id) ON public.v_session_routine"
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(f"REVOKE SELECT {grant} FROM treino_painel")
        try:
            page.unlink()
            denied = subprocess.run([sys.executable, "-m", "treino_evolucao", *args],
                                    env=self.env(**env), capture_output=True, text=True)
            self.assertEqual(denied.returncode, 0, denied.stderr)
            self.assertIn("estado do ciclo unavailable", denied.stderr)
            self.assertNotIn("espaços", denied.stdout + denied.stderr)
            html = page.read_text(encoding="utf-8")
            self.assertIn('<table class="cal">', html)
            self.assertNotIn('class="headline"', html)
        finally:
            with self.psycopg.connect(self.url, autocommit=True) as conn:
                conn.execute(f"GRANT SELECT {grant} TO treino_painel")

    def check_mcp_read_only_role(self):
        from psycopg import errors
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        password = secrets.token_urlsafe(24)
        out = self.treino("setup", "mcp-role", TREINO_MCP_PASSWORD=password)
        self.assertNotIn(password, out)
        params = conninfo_to_dict(self.url)
        params.update(user="treino_mcp", password=password)
        mcp_url = make_conninfo(**params)

        allowed = {
            "v_session_summary": ("date", "source", "duration_minutes", "effective_sets",
                                  "tonnage_kg", "avg_rpe"),
            "v_weekly_volume_by_muscle": ("week_start", "iso_week", "muscle", "effective_sets"),
            "v_exercise_progression": ("date", "canonical_name", "best_weight_kg", "best_reps",
                                       "best_e1rm", "max_weight_kg", "reps_at_max_weight"),
            "v_weekly_cardio": ("week_start", "sessions", "sessions_20min", "minutes", "km"),
            "v_session_routine": ("date", "seq", "source", "routine_id"),
            "v_exercise_hevy_template": ("canonical_name", "template_id"),
            "v_daily_exercise_volume": ("date", "canonical_name", "effective_sets",
                                        "effective_tonnage_kg", "sessions"),
            "v_daily_volume_by_muscle": ("date", "muscle", "effective_sets"),
            "v_daily_cardio_by_sport": ("date", "sport_type", "sessions", "moving_minutes", "km"),
        }
        with self.psycopg.connect(mcp_url, autocommit=True) as conn:
            for view, columns in allowed.items():
                conn.execute(f"SELECT {', '.join(columns)} FROM {view} LIMIT 1")
            with self.assertRaises(errors.InsufficientPrivilege):
                conn.execute("SELECT title FROM v_session_summary LIMIT 1")
            with self.assertRaises(errors.InsufficientPrivilege):
                conn.execute("SELECT workout_id FROM v_session_routine LIMIT 1")
            # Totais da janela (ADR 0015): a mesma função da página, com o papel do MCP.
            totals = mcp_data_totals(conn)
            self.assertTrue(totals["exercises"])
            self.assertTrue(totals["muscles"])
            # A consulta do estado do ciclo roda com o papel (filtro e ORDER BY só em colunas concedidas).
            from datetime import date

            from treino_evolucao import mcp_data
            sessions, _through = mcp_data.cycle_sessions(conn, date(2000, 1, 1), date(2100, 1, 1))
            self.assertEqual(len(sessions), self.counts()["v_session_routine"])
            # Templates do histórico para o Hevy (ADR 0014): só nome canônico e template.
            templates = mcp_data.exercise_templates(conn)
            self.assertTrue(templates)
            self.assertTrue(all(isinstance(name, str) and isinstance(template, str)
                                for name, template in templates))
            # Só privilégios: desliga o read-only da sessão e exige InsufficientPrivilege.
            conn.execute("SET default_transaction_read_only = off")
            for statement in ("SELECT * FROM workouts LIMIT 1", "SELECT * FROM sync_state",
                              "SELECT * FROM exercise_hevy_templates LIMIT 1",
                              "INSERT INTO workouts DEFAULT VALUES", "UPDATE workouts SET title = 'x'",
                              "DELETE FROM workouts", "CREATE TABLE x (id int)",
                              "CREATE TEMP TABLE x (id int)"):
                with self.assertRaises(errors.InsufficientPrivilege, msg=statement):
                    conn.execute(statement)

        try:
            from mcp.client import Client
            from mcp.client.stdio import StdioServerParameters
        except ImportError:
            self.skipTest("SDK mcp não instalado: o servidor por stdio não foi testado")
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "treino_evolucao", "mcp"],
            env=self.env(TREINO_MCP_DATABASE_URL=mcp_url, DATABASE_URL=""))

        async def run():
            async with Client(server) as client:
                tools = {t.name for t in (await client.list_tools()).tools}
                results = {name: await client.call_tool(name, {"since": "2000-01-01"})
                           for name in ("session_summary", "weekly_volume_by_muscle",
                                        "exercise_progression", "weekly_cardio")}
                results["list_exercises"] = await client.call_tool("list_exercises", {})
                results["period_totals"] = await client.call_tool("period_totals",
                                                                  {"since": "2000-01-01"})
                results["training_constraints"] = await client.call_tool("training_constraints", {})
                results["cycle_state"] = await client.call_tool("cycle_state", {})
                resources = (await client.list_resources()).resources
                return tools, results, resources

        tools, results, resources = asyncio.run(run())
        self.assertEqual(len(tools), 8)
        self.assertIn("period_totals", tools)
        for name, result in results.items():
            self.assertFalse(result.is_error, f"{name}: {result.content[0].text}")
            payload = json.loads(result.content[0].text)
            if "rows" in payload:
                self.assertNotIn("title", json.dumps(payload["rows"]))
        sessions = json.loads(results["session_summary"].content[0].text)
        self.assertEqual(sessions["row_count"], self.counts()["v_session_summary"])
        # ADR 0011: every .md note of the fictional vault is a resource.
        notes = list((self.root / "examples" / "notes").rglob("*.md"))
        self.assertEqual(len(resources), len(notes))


def datetime_now_iso():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def mcp_data_totals(conn):
    from datetime import date

    from treino_evolucao import mcp_data
    return mcp_data.period_totals(conn, date(2000, 1, 1))


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class WeeklyVolumeRegressionTests(unittest.TestCase):
    """ADR 0015: a semanal redefinida como soma da diária devolve as mesmas linhas."""

    WORKOUTS = (
        # (id, início, removido) com horário de São Paulo (-03).
        ("00000000-0000-0000-0000-0000000000a1", "2026-03-02 10:00-03", False),
        # Domingo 23h30 em São Paulo, já segunda em UTC: fica na semana de 02/03.
        ("00000000-0000-0000-0000-0000000000a2", "2026-03-08 23:30-03", False),
        ("00000000-0000-0000-0000-0000000000a3", "2026-03-03 10:00-03", True),
        ("00000000-0000-0000-0000-0000000000a4", "2026-03-09 08:00-03", False),
    )
    EXERCISES = (
        # Secundário repetido, igual ao principal e vazio contam uma vez ou nada.
        ("00000000-0000-0000-0000-0000000000e1", "Exercicio A", "musculo_a",
         ["musculo_b", "musculo_b", "musculo_a", ""]),
        ("00000000-0000-0000-0000-0000000000e2", "Exercicio B", "musculo_c",
         ["musculo_d", "musculo_e"]),
        ("00000000-0000-0000-0000-0000000000e3", "Exercicio C", None, ["musculo_f"]),
    )
    SETS = (  # (treino, exercício, tipo)
        ("a1", "e1", "warmup"), ("a1", "e1", "normal"), ("a1", "e1", "failure"),
        ("a1", "e2", "normal"), ("a2", "e1", "normal"), ("a2", "e3", "normal"),
        ("a3", "e2", "normal"), ("a3", "e2", "normal"), ("a4", "e2", "dropset"),
    )
    EXPECTED = (
        (("2026-03-02", "musculo_a"), 3), (("2026-03-02", "musculo_b"), 1.5),
        (("2026-03-02", "musculo_c"), 1), (("2026-03-02", "musculo_d"), 0.5),
        (("2026-03-02", "musculo_e"), 0.5), (("2026-03-02", "musculo_f"), 0.5),
        (("2026-03-09", "musculo_c"), 1), (("2026-03-09", "musculo_d"), 0.5),
        (("2026-03-09", "musculo_e"), 0.5),
    )

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        cls.psycopg = psycopg
        cls.dbname = f"treino_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{cls.dbname}"')
        params = conninfo_to_dict(SERVER_URL)
        params["dbname"] = cls.dbname
        cls.url = make_conninfo(**params)

    @classmethod
    def tearDownClass(cls):
        with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{cls.dbname}" WITH (FORCE)')

    def apply(self, conn, path):
        conn.execute(path.read_text(encoding="utf-8"), prepare=False)

    def weekly(self, conn):
        return conn.execute(
            "SELECT week_start::text, iso_week, muscle, effective_sets FROM v_weekly_volume_by_muscle "
            "ORDER BY week_start, muscle").fetchall()

    def test_weekly_view_is_unchanged_by_the_redefinition(self):
        migrations = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
        before = [path for path in migrations if path.name < DASHBOARD_MIGRATION]
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute("SET TimeZone = 'UTC'")
            for path in before:
                self.apply(conn, path)
            for exercise_id, name, primary, secondary in self.EXERCISES:
                conn.execute("INSERT INTO exercises (id, name, canonical_name, primary_muscle, "
                             "secondary_muscles) VALUES (%s, %s, %s, %s, %s)",
                             (exercise_id, name, name, primary, secondary))
            for workout_id, start, deleted in self.WORKOUTS:
                conn.execute("INSERT INTO workouts (id, source, title, start_time, deleted_at) "
                             "VALUES (%s, 'hevy', 'Titulo ficticio', %s, %s)",
                             (workout_id, start, start if deleted else None))
            for index, (workout, exercise, set_type) in enumerate(self.SETS):
                conn.execute("INSERT INTO sets (workout_id, exercise_id, exercise_order, set_index, "
                             "set_type, weight_kg, reps) VALUES (%s, %s, 0, %s, %s, 10, 5)",
                             (f"00000000-0000-0000-0000-0000000000{workout}",
                              f"00000000-0000-0000-0000-0000000000{exercise}", index, set_type))
            old = self.weekly(conn)
            self.assertEqual({(week, muscle): float(total) for week, _, muscle, total in old},
                             dict(self.EXPECTED))

            self.apply(conn, ROOT / "supabase" / "migrations" / DASHBOARD_MIGRATION)
            self.assertEqual(self.weekly(conn), old)
            # Outro fuso de sessão não muda a semana.
            conn.execute("SET TimeZone = 'Asia/Tokyo'")
            self.assertEqual(self.weekly(conn), old)

            daily = conn.execute(
                "SELECT date::text, muscle, effective_sets FROM v_daily_volume_by_muscle "
                "WHERE muscle = 'musculo_a' ORDER BY date").fetchall()
            self.assertEqual([(d, float(t)) for d, _, t in daily],
                             [("2026-03-02", 2.0), ("2026-03-08", 1.0)])
            exercise = conn.execute(
                "SELECT effective_sets, sessions, effective_tonnage_kg FROM v_daily_exercise_volume "
                "WHERE canonical_name = 'Exercicio A' AND date = '2026-03-02'").fetchone()
            self.assertEqual((exercise[0], exercise[1], float(exercise[2])), (2, 1, 100.0))
            # O papel do MCP continua lendo a semanal (CREATE OR REPLACE manteve o GRANT).
            granted = conn.execute(
                "SELECT has_column_privilege('treino_mcp', 'v_weekly_volume_by_muscle', "
                "'effective_sets', 'SELECT')").fetchone()[0]
            self.assertTrue(granted)


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class RecentRowsTests(unittest.TestCase):
    """Corte do query_view: ficam as linhas mais recentes, em ordem crescente (ADR 0006).

    40 treinos fictícios de 6 exercícios em 8 semanas, lidos com o papel treino_mcp.
    """

    START = date(2026, 1, 5)  # segunda-feira
    SINCE = date(2026, 1, 1)
    EXERCISES = tuple(f"Exercicio {letter}" for letter in "ABCDEF")
    DAYS = tuple(date(2026, 1, 5) + timedelta(weeks=week, days=day)
                 for week in range(8) for day in range(5))
    # Limites que cortam no meio de um dia ou de uma semana, onde a visão tem mais de uma linha.
    CUTS = {"session_summary": 7, "weekly_volume_by_muscle": 15,
            "exercise_progression": 200, "weekly_cardio": 3}
    TOTALS = {"session_summary": 40, "weekly_volume_by_muscle": 48,
              "exercise_progression": 240, "weekly_cardio": 8}

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        name = f"treino_test_{uuid.uuid4().hex[:12]}"

        def drop():
            with psycopg.connect(SERVER_URL, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

        cls.addClassCleanup(drop)
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
        url = make_conninfo(**{**conninfo_to_dict(SERVER_URL), "dbname": name})
        cls.conn = psycopg.connect(url, autocommit=True)
        cls.addClassCleanup(cls.conn.close)
        for path in sorted((ROOT / "supabase" / "migrations").glob("*.sql")):
            cls.conn.execute(path.read_text(encoding="utf-8"), prepare=False)
        cls.seed()
        # Só as colunas concedidas ao papel do MCP: uma coluna a mais na consulta falha aqui.
        cls.conn.execute("SET ROLE treino_mcp")

    @classmethod
    def seed(cls):
        ids = [cls.conn.execute(
            "INSERT INTO exercises (name, canonical_name, primary_muscle) VALUES (%s, %s, %s) "
            "RETURNING id", (name, name, f"musculo_{name[-1].lower()}")).fetchone()[0]
            for name in cls.EXERCISES]
        for index, day in enumerate(cls.DAYS):
            workout = cls.conn.execute(
                "INSERT INTO workouts (source, title, start_time, end_time) VALUES "
                "('hevy', 'Titulo ficticio', %s, %s) RETURNING id",
                (f"{day} 10:00-03", f"{day} 11:00-03")).fetchone()[0]
            for order, exercise in enumerate(ids):
                cls.conn.execute(
                    "INSERT INTO sets (workout_id, exercise_id, exercise_order, set_index, "
                    "set_type, weight_kg, reps) VALUES (%s, %s, %s, 0, 'normal', %s, 10)",
                    (workout, exercise, order, 10 + index))
            cls.conn.execute(
                "INSERT INTO cardio_sessions (strava_id, start_time, local_date, sport_type, "
                "moving_time_s, distance_m) VALUES (%s, %s, %s, 'Run', 1500, 5000)",
                (index + 1, f"{day} 07:00-03", day))

    def view(self, key, since=SINCE, **options):
        from treino_evolucao import mcp_data

        return mcp_data.query_view(self.conn, key, since, **options)

    @staticmethod
    def keys(key, result):
        """Chave de cada linha pelas colunas da ordenação da visão."""
        from treino_evolucao import mcp_data

        return [tuple(row[column] for column in mcp_data.VIEWS[key].order)
                for row in result["rows"]]

    def test_cut_keeps_the_most_recent_rows_in_ascending_order(self):
        for key, limit in self.CUTS.items():
            with self.subTest(view=key):
                full = self.view(key)
                self.assertEqual((full["row_count"], full["truncated"]), (self.TOTALS[key], False))
                cut = self.view(key, limit=limit)
                self.assertEqual((cut["row_count"], cut["truncated"]), (limit, True))
                self.assertEqual(len(cut["rows"]), limit)
                everything, kept = self.keys(key, full), self.keys(key, cut)
                self.assertEqual(kept, sorted(kept))
                self.assertEqual(kept[-1][0], everything[-1][0])
                self.assertEqual(kept, everything[-limit:])
                self.assertLessEqual(max(everything[:-limit]), kept[0])

    def test_oldest_date_of_a_cut_may_be_partial(self):
        # 200 linhas de 6 por dia: 33 dias inteiros e as 2 últimas linhas do dia anterior.
        kept = self.keys("exercise_progression", self.view("exercise_progression", limit=200))
        oldest = [name for day, name in kept if day == kept[0][0]]
        self.assertEqual(oldest, ["Exercicio E", "Exercicio F"])

    def test_until_in_the_past_keeps_the_rows_closest_to_it(self):
        until = self.DAYS[19]  # sexta da quarta semana; há mais quatro semanas depois
        expected = {"session_summary": until, "exercise_progression": until,
                    "weekly_volume_by_muscle": until - timedelta(days=4),
                    "weekly_cardio": until - timedelta(days=4)}
        for key, newest in expected.items():
            with self.subTest(view=key):
                limit = min(self.CUTS[key], 20)
                everything = self.keys(key, self.view(key, until_date=until))
                cut = self.view(key, until_date=until, limit=limit)
                self.assertTrue(cut["truncated"])
                self.assertEqual(self.keys(key, cut), everything[-limit:])
                self.assertEqual(self.keys(key, cut)[-1][0], newest.isoformat())

    def test_exercise_filter_keeps_its_most_recent_workouts(self):
        cut = self.view("exercise_progression", exercise="exercicio b", limit=4)
        self.assertEqual((cut["row_count"], cut["truncated"]), (4, True))
        self.assertEqual(self.keys("exercise_progression", cut),
                         [(day.isoformat(), "Exercicio B") for day in self.DAYS[-4:]])
        self.assertEqual([row["max_weight_kg"] for row in cut["rows"]], [46.0, 47.0, 48.0, 49.0])

    def test_limit_one_returns_a_row_of_the_newest_date(self):
        for key in self.CUTS:
            with self.subTest(view=key):
                newest = self.keys(key, self.view(key))[-1][0]
                cut = self.view(key, limit=1)
                self.assertEqual((cut["row_count"], cut["truncated"]), (1, True))
                self.assertEqual(self.keys(key, cut)[0][0], newest)

    def test_exactly_limit_rows_is_not_a_cut(self):
        for key, total in self.TOTALS.items():
            with self.subTest(view=key):
                result = self.view(key, limit=total)
                self.assertEqual((result["row_count"], result["truncated"]), (total, False))
                self.assertEqual(self.keys(key, result), self.keys(key, self.view(key)))

    def test_without_a_cut_fields_and_rows_are_the_ones_of_the_view(self):
        from treino_evolucao import mcp_data

        for key in self.CUTS:
            with self.subTest(view=key):
                view, result = mcp_data.VIEWS[key], self.view(key)
                self.assertEqual(set(result), {
                    "view", "source", "units", "period", "data_through", "data_through_meaning",
                    "row_count", "truncated", "rows"})
                # Referência independente do query_view, na ordem crescente de antes.
                rows = self.conn.execute(
                    f"SELECT {', '.join(view.columns)} FROM {view.name} "
                    f"ORDER BY {', '.join(view.order)}").fetchall()
                expected = [dict(zip(view.columns, map(mcp_data._jsonable, row))) for row in rows]
                self.assertEqual(result["rows"], expected)

    def test_cycle_sessions_stay_ascending(self):
        from treino_evolucao import mcp_data

        sessions, through = mcp_data.cycle_sessions(self.conn, self.SINCE, self.DAYS[-1])
        self.assertEqual([day for day, _seq, _routine in sessions], list(self.DAYS))
        self.assertEqual(through, self.DAYS[-1].isoformat())


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class CanonicalEquipmentTests(unittest.TestCase):
    """ADR 0015, decisão 8: equipamento por nome canônico, com nomes unidos de fora."""

    def test_merged_names_get_an_unknown_equipment_row(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        dbname = f"treino_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{dbname}"')
        try:
            params = conninfo_to_dict(SERVER_URL)
            params["dbname"] = dbname
            with psycopg.connect(make_conninfo(**params), autocommit=True) as conn:
                for path in sorted((ROOT / "supabase" / "migrations").glob("*.sql")):
                    conn.execute(path.read_text(encoding="utf-8"), prepare=False)
                rows = [("t1", "Maquina A", "machine"), ("t2", "Barra B", "barbell"),
                        ("t3", "Unido C", "barbell"), ("t5", "Halter D", "dumbbell")]
                for template, name, equipment in rows:
                    exercise_id = conn.execute(
                        "INSERT INTO exercises (hevy_template_id, name, canonical_name, equipment) "
                        "VALUES (%s, %s, %s, %s) RETURNING id", (template, name, name, equipment)
                    ).fetchone()[0]
                    conn.execute("INSERT INTO exercise_hevy_templates VALUES (%s, %s)",
                                 (template, exercise_id))
                # Um template de halter unido ao nome de barra: o equipamento dele se perdeu.
                conn.execute("INSERT INTO exercise_hevy_templates SELECT 't4', id FROM exercises "
                             "WHERE canonical_name = 'Unido C'")
                conn.execute("INSERT INTO exercises (name, canonical_name) VALUES ('Log E', 'Log E')")
                found = set(conn.execute("SELECT canonical_name, equipment FROM v_canonical_equipment"))
        finally:
            with psycopg.connect(SERVER_URL, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        self.assertEqual(found, {("Maquina A", "machine"), ("Barra B", "barbell"),
                                 ("Unido C", "barbell"), ("Unido C", None),
                                 ("Halter D", "dumbbell"), ("Log E", None)})


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class SupabaseRolesTests(unittest.TestCase):
    """Papéis do Supabase: nada pela API de dados e TEMP só para quem já tinha."""

    API_ROLES = ("anon", "authenticated", "service_role")
    OTHER_ROLE = "treino_test_outro_servico"

    def test_api_roles_lose_every_view_and_other_roles_keep_temp(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        dbname = f"treino_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{dbname}"')
            # Papéis de cluster, como no Supabase (anon etc.) e um serviço qualquer.
            for role in (*self.API_ROLES, self.OTHER_ROLE):
                if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                    conn.execute(f'CREATE ROLE "{role}" NOLOGIN')
        try:
            params = conninfo_to_dict(SERVER_URL)
            params["dbname"] = dbname
            with psycopg.connect(make_conninfo(**params), autocommit=True) as conn:
                # Os default privileges que o Supabase põe no schema public.
                conn.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES "
                             "TO anon, authenticated, service_role")
                for path in sorted((ROOT / "supabase" / "migrations").glob("*.sql")):
                    conn.execute(path.read_text(encoding="utf-8"), prepare=False)
                conn.execute("CREATE VIEW public.v_depois AS SELECT 1 AS x")
                exposed = conn.execute(
                    "SELECT c.relname, r.rolname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "CROSS JOIN pg_roles r WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v') "
                    "AND r.rolname = ANY(%s) AND (has_table_privilege(r.oid, c.oid, 'SELECT') "
                    "OR has_table_privilege(r.oid, c.oid, 'INSERT'))",
                    (list(self.API_ROLES),)).fetchall()
                temp = dict(conn.execute(
                    "SELECT rolname, has_database_privilege(oid, current_database(), 'TEMPORARY') "
                    "FROM pg_roles WHERE rolname = ANY(%s)",
                    (["treino_mcp", "treino_painel", self.OTHER_ROLE, *self.API_ROLES],)).fetchall())
                # Rollback documentado: volta TEMPORARY a PUBLIC.
                conn.execute(f'GRANT TEMPORARY ON DATABASE "{dbname}" TO PUBLIC')
                rolled_back = conn.execute(
                    "SELECT has_database_privilege('treino_mcp', current_database(), 'TEMPORARY')"
                ).fetchone()[0]
        finally:
            with psycopg.connect(SERVER_URL, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        self.assertEqual(exposed, [])
        self.assertEqual(temp, {"treino_mcp": False, "treino_painel": False, self.OTHER_ROLE: True,
                                "anon": True, "authenticated": True, "service_role": True})
        self.assertTrue(rolled_back)


class SyncRoleCase(unittest.TestCase):
    """Preparação comum dos testes do papel treino_sync (ADR 0017), sem teste próprio.

    Hevy e Strava são falsos (tests/fakes/run_with_fake_sources.py) e os dados,
    fictícios. O papel de administração só prepara o banco. Um sync que passe a usar
    outra tabela ou coluna falha aqui por falta de permissão.
    """

    # Variáveis do projeto que podem existir na máquina de quem roda: nenhuma passa adiante.
    PROJECT_VARS = ("HEVY_", "STRAVA_", "TREINO_", "HEALTHCHECK_", "PG", "DATABASE_URL",
                    "OBSIDIAN_LOGS_DIR", "EXERCISE_ALIASES_FILE", "TRAINING_HISTORY_START")

    @classmethod
    def setUpClass(cls):
        import psycopg

        cls.psycopg = psycopg
        cls.today = date.today()
        cls.root = Path(tempfile.mkdtemp(prefix="treino-root-"))
        # addClassCleanup, e não tearDownClass: vale também se a preparação falhar no meio.
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)
        shutil.copytree(ROOT / "supabase", cls.root / "supabase")
        cls.admin_url = cls.create_database(cls.addClassCleanup)
        cls.run_treino("init-db")

        cls.password = secrets.token_urlsafe(24)
        out = cls.run_treino("setup", "sync-role", TREINO_SYNC_PASSWORD=cls.password)
        assert cls.password not in out.stdout + out.stderr
        cls.painel_password = secrets.token_urlsafe(24)
        cls.run_treino("setup", "painel-role", TREINO_PAINEL_PASSWORD=cls.painel_password)
        cls.seed()

    @classmethod
    def create_database(cls, add_cleanup, template="template1"):
        name = f"treino_test_{uuid.uuid4().hex[:12]}"

        def drop():
            with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

        add_cleanup(drop)
        with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
        return cls.url_with(SERVER_URL, dbname=name)

    @staticmethod
    def url_with(url, **changes):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        return make_conninfo(**{**conninfo_to_dict(url), **changes})

    @classmethod
    def sync_url(cls):
        return cls.url_with(cls.admin_url, user="treino_sync", password=cls.password)

    @classmethod
    def run_treino(cls, *args, url=None, sources=None, check=True, **extra):
        """`treino <args>` em outro processo, sem .env e sem variável real do ambiente."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(cls.PROJECT_VARS)}
        env.update(DATABASE_URL=url or cls.admin_url, TREINO_ROOT=str(cls.root),
                   TRAINING_HISTORY_START=(cls.today - timedelta(days=90)).isoformat(),
                   PYTHONIOENCODING="utf-8", **extra)
        command = [sys.executable, "-m", "treino_evolucao"]
        if sources is not None:
            path = cls.root / "fontes.json"
            path.write_text(json.dumps(sources), encoding="utf-8")
            command = [sys.executable, str(ROOT / "tests/fakes/run_with_fake_sources.py"), str(path)]
            env["HEVY_API_KEY"] = fake_sources.HEVY_KEY
        result = subprocess.run([*command, *args], env=env, capture_output=True, text=True,
                                encoding="utf-8")
        if check and result.returncode:
            raise AssertionError(f"treino {' '.join(args)}:\n{result.stderr}")
        return result

    @classmethod
    def day(cls, days_ago):
        return (cls.today - timedelta(days=days_ago)).isoformat()

    @classmethod
    def workout(cls, hevy_id, days_ago, *exercises):
        """Treino no formato do Hevy; cada exercício é (template, nome, [(kg, reps)])."""
        return {"id": hevy_id, "title": f"Treino {hevy_id}", "description": "", "routine_id": None,
                "start_time": f"{cls.day(days_ago)}T12:00:00Z",
                "end_time": f"{cls.day(days_ago)}T13:00:00Z",
                "updated_at": f"{cls.day(days_ago)}T13:00:00Z",
                "exercises": [{"exercise_template_id": template, "title": title, "notes": None,
                               "sets": [{"type": "normal", "weight_kg": kg, "reps": reps, "rpe": 8}
                                        for kg, reps in sets]}
                              for template, title, sets in exercises]}

    @staticmethod
    def activity(strava_id, day, name, sport="Run", **extra):
        return {"id": strava_id, "start_date": f"{day}T10:00:00Z", "name": name,
                "start_date_local": f"{day}T07:00:00Z", "sport_type": sport, "distance": 5000,
                "moving_time": 1500, "elapsed_time": 1600, "commute": False, "trainer": False, **extra}

    @classmethod
    def seed(cls):
        """Estado inicial, com o papel de administração: backup, nome revisado e cursores."""
        raw = cls.root / "data" / "raw"
        raw.mkdir(parents=True)
        backup = {
            "exercise_templates": [
                {"id": "T1", "title": "Exercicio A", "primary_muscle_group": "musculo_a",
                 "secondary_muscle_groups": ["musculo_b"], "equipment": "machine"},
                {"id": "T2", "title": "Exercicio B", "primary_muscle_group": "musculo_c",
                 "secondary_muscle_groups": [], "equipment": "barbell"}],
            "workouts": [
                cls.workout("alterado", 20, ("T1", "Exercicio A", [(40, 10), (40, 10)])),
                cls.workout("serie-removida", 18, ("T1", "Exercicio A", [(42, 8), (42, 8), (42, 7)])),
                cls.workout("removido", 16, ("T1", "Exercicio A", [(44, 6)]))],
            "body_measurements": [{"date": cls.day(20), "weight_kg": 1}],
        }
        for name, rows in backup.items():
            (raw / f"{name}.json").write_text(json.dumps(rows), encoding="utf-8")
        (cls.root / "data" / "strava_tokens.json").write_text(json.dumps(
            {"access_token": fake_sources.STRAVA_TOKEN, "refresh_token": "fictional",
             "expires_at": 4102444800}), encoding="utf-8")
        cls.run_treino("import-hevy")
        with cls.psycopg.connect(cls.admin_url) as conn:
            conn.execute("UPDATE exercises SET canonical_name = 'Nome revisado A' "
                         "WHERE hevy_template_id = 'T1'")
            # Exercício com hevy_template_id e sem linha no mapa: o sync recria a linha.
            conn.execute("DELETE FROM exercise_hevy_templates WHERE template_id = 'T2'")
            conn.execute("INSERT INTO cardio_sessions (strava_id, start_time, local_date, name, "
                         "sport_type, moving_time_s, calories) "
                         "VALUES (9001, %s, %s, 'Nome antigo', 'Run', 60, 300)",
                         (f"{cls.day(15)}T10:00:00Z", cls.day(15)))
            conn.execute("INSERT INTO sync_state VALUES ('hevy_events_since', %s), "
                         "('strava_last_start', %s)",
                         (f"{cls.day(10)}T00:00:00Z", f"{cls.day(15)}T10:00:00Z"))

    def query(self, statement, params=()):
        with self.psycopg.connect(self.admin_url) as conn:
            return conn.execute(statement, params).fetchall()

    def hevy_sets(self, hevy_id):
        return [(order, index, float(kg), reps) for order, index, kg, reps in self.query(
            "SELECT s.exercise_order, s.set_index, s.weight_kg, s.reps FROM sets s "
            "JOIN workouts w ON w.id = s.workout_id WHERE w.hevy_id = %s "
            "ORDER BY 1, 2", (hevy_id,))]

    def snapshot(self):
        return {table: self.query(f"SELECT to_jsonb(t) - 'synced_at' FROM {table} t ORDER BY 1")
                for table in ("exercises", "exercise_hevy_templates", "workouts", "sets",
                              "cardio_sessions", "body_metrics")}


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class SyncRoleTests(SyncRoleCase):
    """Os syncs e o relatório rodam com o papel treino_sync, e nada além."""

    TABLE_GRANTS = {
        "exercises": {"SELECT", "INSERT"},
        "exercise_hevy_templates": {"SELECT", "INSERT", "UPDATE"},
        "workouts": {"SELECT", "INSERT", "UPDATE"},
        "sets": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "cardio_sessions": {"SELECT", "INSERT", "UPDATE"},
        "sync_state": {"SELECT", "INSERT", "UPDATE"},
        "v_session_summary": {"SELECT"},
        "v_weekly_cardio": {"SELECT"},
        "v_exercise_progression": {"SELECT"},
    }
    COLUMN_GRANTS = {("exercises", column, "UPDATE")
                     for column in ("name", "primary_muscle", "secondary_muscles", "equipment")}
    DENIED = (
        "DELETE FROM workouts", "DELETE FROM exercises", "DELETE FROM cardio_sessions",
        "TRUNCATE sets", "UPDATE exercises SET canonical_name = 'x'",
        "SELECT * FROM body_metrics", "SELECT * FROM local_schema_migrations",
        "CREATE TABLE x (id int)", "CREATE TEMP TABLE x (id int)",
        "CREATE ROLE treino_test_papel_negado",
    )

    def test_syncs_report_and_dashboard(self):
        new = self.workout("novo", 3, ("T1", "Exercicio A renomeado", [(50, 5)]),
                           ("T2", "Exercicio B", [(60, 5)]), ("T3", "Exercicio C", [(20, 12)]),
                           (None, "Exercicio sem template", [(10, 15)]))
        sources = {
            "hevy_events": [
                {"type": "deleted", "id": "removido", "deleted_at": f"{self.day(1)}T00:00:00Z"},
                {"type": "updated", "workout": self.workout(
                    "serie-removida", 18, ("T1", "Exercicio A renomeado", [(42, 8)]))},
                {"type": "updated", "workout": self.workout(
                    "alterado", 20, ("T1", "Exercicio A renomeado", [(45, 9), (40, 10)]))},
                {"type": "updated", "workout": new}],
            "strava": [self.activity(9001, self.day(15), "Nome novo"),
                       self.activity(9002, self.day(2), "Corrida ficticia"),
                       self.activity(9003, self.day(2), "Copia do Hevy", sport="WeightTraining")],
            "strava_details": {"9002": self.activity(9002, self.day(2), "Corrida ficticia",
                                                     calories=250)},
        }
        url = self.sync_url()
        measured = self.query("SELECT to_jsonb(b) FROM body_metrics b")
        self.assertEqual(len(measured), 1)

        # Sem cursor, o sync importa o backup; este tem uma medição, e body_metrics recusa.
        with self.subTest("sync do Hevy sem cursor, com medição no backup"):
            before = self.snapshot()
            (cursor,), = self.query("DELETE FROM sync_state WHERE key = 'hevy_events_since' RETURNING value")
            first = self.run_treino("sync-hevy", url=url, sources=sources, check=False)
            self.assertEqual(first.returncode, 1)
            self.assertIn("InsufficientPrivilege", first.stderr)
            self.assertIn("body_metrics", first.stderr)
            self.assertEqual(self.snapshot(), before)
            self.query("INSERT INTO sync_state VALUES ('hevy_events_since', %s) RETURNING key", (cursor,))

        out = self.run_treino("sync-hevy", url=url, sources=sources).stdout
        self.assertIn("4 eventos (3 atualizados, 1 removidos)", out)
        with self.subTest("treino novo"):
            self.assertEqual(self.hevy_sets("novo"),
                             [(0, 0, 50, 5), (1, 0, 60, 5), (2, 0, 20, 12), (3, 0, 10, 15)])
        with self.subTest("treino alterado"):
            self.assertEqual(self.hevy_sets("alterado"), [(0, 0, 45, 9), (0, 1, 40, 10)])
        with self.subTest("série removida"):
            self.assertEqual(self.hevy_sets("serie-removida"), [(0, 0, 42, 8)])
        with self.subTest("treino removido"):
            self.assertEqual(self.query("SELECT hevy_id FROM workouts WHERE deleted_at IS NOT NULL"),
                             [("removido",)])
            self.assertEqual(len(self.hevy_sets("removido")), 1)
        with self.subTest("exercício novo com e sem template, e nome revisado intacto"):
            self.assertEqual(set(self.query(
                "SELECT e.name, e.canonical_name, e.hevy_template_id, t.template_id FROM exercises e "
                "LEFT JOIN exercise_hevy_templates t ON t.exercise_id = e.id")), {
                    ("Exercicio A renomeado", "Nome revisado A", "T1", "T1"),
                    ("Exercicio B", "Exercicio B", "T2", "T2"),
                    ("Exercicio C", "Exercicio C", "T3", "T3"),
                    ("Exercicio sem template", "Exercicio sem template", None, None)})

        out = self.run_treino("sync-strava", url=url, sources=sources).stdout
        self.assertIn("Importadas: 1; atualizadas: 1; ignoradas por serem cópias do Hevy: 1", out)
        with self.subTest("cardio novo e cardio existente"):
            self.assertEqual(self.query("SELECT strava_id, name, moving_time_s, calories::int "
                                        "FROM cardio_sessions ORDER BY 1"),
                             [(9001, "Nome novo", 1500, 300), (9002, "Corrida ficticia", 1500, 250)])
        with self.subTest("cursores avançaram"):
            state = dict(self.query("SELECT key, value FROM sync_state"))
            self.assertGreater(state["hevy_events_since"], cursor)
            self.assertEqual(state["strava_last_start"], f"{self.day(2)}T10:00:00Z")

        with self.subTest("segunda rodada não muda nada"):
            after = self.snapshot()
            self.run_treino("sync-hevy", url=url, sources=sources)
            self.run_treino("sync-strava", url=url, sources=sources)
            self.assertEqual(self.snapshot(), after)
            self.assertEqual(self.query("SELECT to_jsonb(b) FROM body_metrics b"), measured)

        with self.subTest("relatório com treino_sync"):
            reports = self.root / "reports"
            for period in (("--weeks", "8"), ("--all",)):
                self.run_treino("report", *period, url=url)
                (path,) = reports.glob("relatorio-*.md")
                text = path.read_text(encoding="utf-8")
                self.assertIn("Nome revisado A", text)
                self.assertIn("Corrida ficticia", text)
                path.unlink()
            # `treino job relatorio` roda também os degraus de carga.
            self.run_treino("load-steps", url=url)
            self.assertTrue(list(reports.glob("cargas-*.md")))

        with self.subTest("painel com treino_painel, depois do sync"):
            painel_url = self.url_with(self.admin_url, user="treino_painel",
                                       password=self.painel_password)
            page = self.run_treino("painel", "--exigir-fresco", url="postgresql://127.0.0.1:1/nenhum",
                                   TREINO_PAINEL_DATABASE_URL=painel_url)
            self.assertRegex(page.stdout, r"^Painel gerado: [1-9]\d* linhas lidas\.\n$")

    def test_everything_else_is_denied(self):
        with self.psycopg.connect(self.sync_url(), autocommit=True) as conn:
            for statement in self.DENIED:
                with self.subTest(statement):
                    # Desfaz sempre: se a permissão existir, nada fica, nem o papel do CREATE ROLE.
                    with conn.transaction(force_rollback=True):
                        with self.assertRaises(self.psycopg.Error) as caught:
                            conn.execute(statement)
                    self.assertEqual(caught.exception.sqlstate, "42501")

    def test_grants_are_exactly_the_listed_ones(self):
        """Pega também permissão a mais, que o ensaio do sync não veria.

        Compara o que o papel pode de fato, e não só o que foi concedido a ele: um GRANT
        a PUBLIC também conta.
        """
        table_privileges = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
        (version,), = self.query("SELECT current_setting('server_version_num')::int")
        if version >= 170000:
            table_privileges.append("MAINTAIN")
        user_schema = "n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"
        relations = (f"pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND {user_schema} "
                     "AND c.relkind IN ('r', 'p', 'v', 'm', 'f')")
        self.assertEqual(
            set(self.query(f"SELECT c.oid::regclass::text, p FROM {relations}, unnest(%s::text[]) p "
                           "WHERE has_table_privilege('treino_sync', c.oid, p)", (table_privileges,))),
            {(name, privilege) for name, privileges in self.TABLE_GRANTS.items()
             for privilege in privileges})
        # Por coluna, o direito na tabela inteira também aparece: sai do esperado aqui.
        columns = self.query(
            f"SELECT c.oid::regclass::text, a.attname, p FROM {relations} "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped, "
            "unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) p "
            "WHERE has_column_privilege('treino_sync', c.oid, a.attnum, p)")
        self.assertEqual({(table, column, privilege) for table, column, privilege in columns
                          if privilege not in self.TABLE_GRANTS.get(table, ())}, self.COLUMN_GRANTS)
        others = self.query(
            "SELECT 'schema', n.nspname::text, p FROM pg_namespace n, unnest(ARRAY['USAGE', 'CREATE']) p "
            f"WHERE {user_schema} AND has_schema_privilege('treino_sync', n.oid, p) UNION ALL "
            "SELECT 'database', '', p FROM unnest(ARRAY['CONNECT', 'CREATE', 'TEMPORARY']) p "
            "WHERE has_database_privilege('treino_sync', current_database(), p) UNION ALL "
            "SELECT 'sequence', c.relname::text, p FROM pg_class c JOIN pg_namespace n "
            f"ON n.oid = c.relnamespace AND {user_schema}, unnest(ARRAY['USAGE', 'SELECT', 'UPDATE']) p "
            "WHERE CASE WHEN c.relkind = 'S' THEN has_sequence_privilege('treino_sync', c.oid, p) END "
            "UNION ALL SELECT 'function', f.proname::text, 'EXECUTE' FROM pg_proc f "
            f"JOIN pg_namespace n ON n.oid = f.pronamespace AND {user_schema} "
            "WHERE has_function_privilege('treino_sync', f.oid, 'EXECUTE')")
        # O CONNECT vem de PUBLIC, como em todo banco.
        self.assertEqual(set(others), {("schema", "public", "USAGE"), ("database", "", "CONNECT")})
        role = self.query(
            "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, "
            "rolbypassrls, rolconfig, (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) "
            "FROM pg_roles r WHERE rolname = 'treino_sync'")
        self.assertEqual(role, [(True, False, False, False, False, False, False,
                                 ["statement_timeout=60s"], 0)])

    def test_temp_stays_denied_when_the_role_is_older_than_the_database(self):
        """O papel é do servidor: num banco novo, a migration do TEMP o encontra já criado."""
        url = self.create_database(self.addCleanup)
        self.run_treino("init-db", url=url)
        with self.psycopg.connect(self.url_with(url, user="treino_sync", password=self.password),
                                  autocommit=True) as conn:
            with self.assertRaises(self.psycopg.Error) as caught:
                conn.execute("CREATE TEMP TABLE x (id int)")
        self.assertEqual(caught.exception.sqlstate, "42501")

    def test_password_leaves_the_client_only_as_a_scram_verifier(self):
        from psycopg import sql

        from treino_evolucao import sync_role

        sent = []

        class RecordingCursor(self.psycopg.Cursor):
            def execute(self, query, params=None, **kwargs):
                text = query.as_string(self) if isinstance(query, sql.Composable) else query
                sent.append(f"{text} {params}")
                return super().execute(query, params, **kwargs)

        def connect():
            return self.psycopg.connect(self.admin_url, cursor_factory=RecordingCursor)

        with patch.object(sync_role, "connect", connect), \
                patch.dict(os.environ, {"TREINO_SYNC_PASSWORD": self.password}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sync_role.main(), 0)
        self.assertRegex(sent[-1], r"""^ALTER ROLE "treino_sync" PASSWORD 'SCRAM-SHA-256\$""")
        self.assertNotIn(self.password, "\n".join(sent) + out.getvalue())
        # O verificador enviado é o desta senha: ela entra e outra não.
        self.psycopg.connect(self.sync_url()).close()
        with self.assertRaises(self.psycopg.OperationalError):
            self.psycopg.connect(self.url_with(self.sync_url(), password="outra-senha-ficticia"))


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class SyncMuscleTests(SyncRoleCase):
    """O sync completa pelo catálogo do Hevy os exercícios usados que estão sem músculo."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seeded_url = cls.admin_url
        for name in ("sync.py", "sync_strava.py", "_src_path.py"):
            shutil.copy2(ROOT / name, cls.root)
        # `job sync` abre um processo por passo: o sitecustomize troca a rede em cada um.
        hook = cls.root / "hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT / 'tests' / 'fakes')!r})\n"
            f"from run_with_fake_sources import install\ninstall({str(cls.root / 'fontes.json')!r})\n",
            encoding="utf-8")
        cls.job_path = os.pathsep.join(filter(None, (str(hook), os.environ.get("PYTHONPATH"))))

    def setUp(self):
        # Cada teste usa uma cópia do banco preparado: a pendência de um não chega ao outro.
        from psycopg.conninfo import conninfo_to_dict

        type(self).admin_url = self.create_database(
            self.addCleanup, template=conninfo_to_dict(self.seeded_url)["dbname"])

    @staticmethod
    def template(key, muscle, secondary=(), equipment="machine"):
        return {"id": key, "title": f"Catalogo {key}", "primary_muscle_group": muscle,
                "secondary_muscle_groups": list(secondary), "equipment": equipment}

    def event(self, hevy_id, template, days_ago=3):
        """Treino novo com três séries de um exercício."""
        return {"type": "updated", "workout": self.workout(
            hevy_id, days_ago, (template, f"Exercicio {template}", [(20, 12)] * 3))}

    def sync(self, *events, templates=None, fail=None, job=False, during=None, check=True, **sources):
        """Roda o sync com treino_sync; `self.pages` fica com as páginas pedidas do catálogo.

        `job` roda a tarefa agendada inteira e `during`, um SQL durante a consulta ao catálogo.
        """
        if during:
            sources["during_catalogue"] = {"url": self.admin_url, "statement": during}
        log = self.root / "fontes.json.catalogo"
        log.unlink(missing_ok=True)
        result = self.run_treino(*(("job", "sync") if job else ("sync-hevy",)), check=check,
                                 **({"PYTHONPATH": self.job_path} if job else {}),
                                 url=self.sync_url(), sources={
            "hevy_events": list(events), "hevy_templates": templates, "hevy_templates_fail": fail,
            "strava": [self.activity(9002, self.day(2), "Corrida ficticia")],
            "strava_details": {"9002": self.activity(9002, self.day(2), "Corrida ficticia")}, **sources})
        self.pages = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return result

    def exercise(self, template):
        rows = self.query("SELECT primary_muscle, secondary_muscles, equipment FROM exercises "
                          "WHERE hevy_template_id = %s", (template,))
        return rows[0] if rows else None

    def volume(self):
        return {muscle: float(total) for muscle, total in self.query(
            "SELECT muscle, SUM(effective_sets) FROM v_daily_volume_by_muscle GROUP BY 1")}

    def cursor(self):
        return self.query("SELECT value FROM sync_state WHERE key = 'hevy_events_since'")[0][0]

    def test_new_exercise_outside_the_catalogue_counts_in_the_muscle_volume(self):
        before = self.volume()
        catalogue = [self.template(f"F{i}", "outro") for i in range(150)]
        catalogue.append(self.template("N1", "musculo_n", ["musculo_s"]))
        out = self.sync(self.event("n1", "N1"), templates=catalogue).stdout
        self.assertEqual(self.exercise("N1"), ("musculo_n", ["musculo_s"], "machine"))
        self.assertEqual(self.volume(), {**before, "musculo_n": 3, "musculo_s": 1.5})
        self.assertIn("1 exercícios preenchidos, 0 seguem sem músculo", out)
        self.assertEqual(self.pages, ["1 100", "2 100"])
        # O catálogo não entra na tabela: só o exercício usado.
        self.assertIsNone(self.exercise("F1"))

        after = self.snapshot()
        self.assertEqual(self.sync(self.event("n1", "N1"), templates=catalogue).stderr, "")
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(self.pages, [])

    def test_catalogue_failure_keeps_the_workout_and_the_next_sync_recovers(self):
        catalogue = [self.template("N2", "musculo_n"),
                     *(self.template(f"F{i}", "outro") for i in range(120))]
        failures = [{"page": page, "kind": kind} for page in (1, 2)
                    for kind in ("http", "timeout", "json", "cut")]
        for number, fail in enumerate(failures):
            with self.subTest(**fail):
                result = self.sync(self.event(f"n2-{number}", "N2"), templates=catalogue, fail=fail)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(len(self.hevy_sets(f"n2-{number}")), 3)
                self.assertIn("exercícios sem músculo: 1", result.stderr)
                self.assertNotIn("https", result.stderr)
                self.assertEqual(self.exercise("N2"), (None, [], None))
        self.sync(templates=catalogue)  # sem treino novo
        self.assertEqual(self.exercise("N2"), ("musculo_n", [], "machine"))
        self.assertEqual(self.volume()["musculo_n"], 3 * len(failures))

    def test_merged_exercise_uses_its_own_template_first(self):
        # Linhas com id fixo: ao unir, fica a de menor id, aqui sem músculo. O músculo da outra se perde.
        kept, merged = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
        for exercise_id, template, muscle in ((kept, "M5", None), (merged, "M1", "ajustado")):
            self.query("INSERT INTO exercises (id, hevy_template_id, name, canonical_name, primary_muscle) "
                       "VALUES (%s, %s, %s, 'Nome unido', %s) RETURNING id",
                       (exercise_id, template, f"Exercicio {template}", muscle))
        self.sync(self.event("m5", "M5"), self.event("m1", "M1", 4))
        aliases = self.root / "aliases.csv"
        aliases.write_text("source,name,canonical_name\n", encoding="utf-8")
        out = self.run_treino("aliases", "apply", EXERCISE_ALIASES_FILE=str(aliases)).stdout
        self.assertIn("exercícios unidos: 1", out)
        self.assertEqual(self.exercise("M5"), (None, [], None))
        others = [self.template("M1", "do_unido"), self.template("M3", "terceiro")]
        self.sync(templates=[*others, self.template("M5", "proprio")])
        self.assertEqual(self.exercise("M5")[0], "proprio")
        self.assertEqual(self.volume()["proprio"], 6)
        # O próprio não tem músculo no catálogo: valem os outros, em ordem fixa.
        self.query("INSERT INTO exercise_hevy_templates VALUES ('M3', %s) RETURNING 1", (kept,))
        self.query("UPDATE exercises SET primary_muscle = NULL WHERE id = %s RETURNING id", (kept,))
        self.sync(templates=[*reversed(others), self.template("M5", None)])
        self.assertEqual(self.exercise("M5")[0], "do_unido")

    def test_values_set_by_hand_never_change(self):
        self.query("UPDATE exercises SET primary_muscle = 'ajustado', secondary_muscles = '{}', "
                   "equipment = NULL WHERE hevy_template_id = 'T1' RETURNING id")
        self.sync(self.event("n4", "N4"))
        self.query("UPDATE exercises SET secondary_muscles = '{manual}', equipment = 'manual' "
                   "WHERE hevy_template_id = 'N4' RETURNING id")
        self.sync(self.event("n4b", "T1"), templates=[
            self.template(key, "do_catalogo", ["outro"]) for key in ("T1", "T2", "N4")])
        self.assertEqual(self.exercise("T1"), ("ajustado", [], None))
        self.assertEqual(self.exercise("T2"), ("musculo_c", [], "barbell"))
        self.assertEqual(self.exercise("N4"), ("do_catalogo", ["manual"], "manual"))

    def test_same_muscle_is_not_primary_and_secondary(self):
        self.sync(self.event("n5", "N5"),
                  templates=[self.template("N5", "musculo_n", ["musculo_n", "musculo_s"])])
        self.assertEqual(self.exercise("N5"), ("musculo_n", ["musculo_s"], "machine"))

    def test_primary_already_in_secondary_set_by_hand_counts_once_everywhere(self):
        """Secundários ajustados à mão ficam; chat, painel e relatório contam só o principal."""
        from datetime import datetime, timezone

        from treino_evolucao import mcp_data, painel

        self.sync(self.event("n6", "N6"))
        self.query("UPDATE exercises SET secondary_muscles = '{musculo_n,musculo_s}' "
                   "WHERE hevy_template_id = 'N6' RETURNING id")
        self.sync(templates=[self.template("N6", "musculo_n", ["outro"])])
        self.assertEqual(self.exercise("N6"), ("musculo_n", ["musculo_n", "musculo_s"], "machine"))

        expected = {"musculo_n": 3, "musculo_s": 1.5}
        totals = {}
        with self.psycopg.connect(self.admin_url) as conn:
            for view in ("v_daily_volume_by_muscle", "v_weekly_volume_by_muscle"):
                totals[view] = conn.execute(f"SELECT muscle, effective_sets FROM {view}").fetchall()
            since = self.today - timedelta(days=60)
            totals["chat, semanal"] = [
                (row["muscle"], row["effective_sets"])
                for row in mcp_data.query_view(conn, "weekly_volume_by_muscle", since)["rows"]]
            totals["chat, período"] = [(row["muscle"], row["effective_sets"])
                                       for row in mcp_data.period_totals(conn, since)["muscles"]]
            page = painel.collect(conn, self.today, datetime.now(timezone.utc))
        totals["painel, grade"] = [(muscle, sets) for _, muscle, sets in page["grid"]]
        for days, window in page["windows"].items():
            totals[f"painel, {days} dias"] = [(row["muscle"], row["effective_sets"])
                                              for row in window["muscles"]]
        self.run_treino("report", "--weeks", "8", url=self.sync_url())
        (path,) = (self.root / "reports").glob("relatorio-*.md")
        self.addCleanup(path.unlink)
        section = path.read_text(encoding="utf-8").split("## Volume semanal por músculo", 1)[1]
        header, _, *rows = [[cell.strip() for cell in line.strip("| ").split("|")]
                            for line in section.split("\n## ", 1)[0].splitlines()
                            if line.startswith("|")]
        totals["relatório"] = [(muscle, value.replace(",", ".")) for row in rows
                               for muscle, value in zip(header[2:], row[2:])]
        for source, values in totals.items():
            with self.subTest(source):
                self.assertEqual({muscle: sum(float(v) for m, v in values if m == muscle)
                                  for muscle in expected}, expected)
        self.assertIn("iguais às da view", self.run_treino("verify").stdout)

    def test_template_without_muscle_stays_pending(self):
        events = (self.event("n7", "N7"), self.event("n8", "SUMIU"))
        out = self.sync(*events, templates=[self.template("N7", None)]).stdout
        self.assertIn("0 exercícios preenchidos, 2 seguem sem músculo", out)
        self.assertEqual(self.exercise("N7"), (None, [], None))
        self.assertEqual(self.exercise("SUMIU"), (None, [], None))
        self.sync(templates=[self.template("N7", "musculo_n")])  # tenta de novo, sem treino novo
        self.assertEqual(self.exercise("N7")[0], "musculo_n")

    def test_exercise_without_template_is_not_pending_but_verify_counts_it(self):
        self.assertIn("Séries sem músculo principal: 0 de 6", self.run_treino("verify").stdout)
        result = self.sync(self.event("n9", None), templates=[])
        self.assertEqual((self.pages, result.stderr), ([], ""))
        self.assertIn("Séries sem músculo principal: 3 de 9", self.run_treino("verify").stdout)

    def test_scheduled_job_runs_to_the_end_with_the_catalogue_down(self):
        result = self.sync(self.event("n10", "N10"), job=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.pages, ["1 100"])
        self.assertIn("exercícios sem músculo: 1", result.stderr)
        self.assertEqual(len(self.hevy_sets("n10")), 3)
        self.assertEqual(self.query("SELECT strava_id FROM cardio_sessions ORDER BY 1"), [(9001,), (9002,)])

    def test_scheduled_job_fails_only_when_a_strava_activity_is_missing(self):
        good = self.activity(9002, self.day(2), "Corrida ficticia")
        stored = self.activity(9001, self.day(15), "Nome novo", distance="")
        new = self.activity(9003, self.day(3), "Corrida que falha")
        for bad, code, line in ((stored, 0, "aviso: atividades do Strava não atualizadas: 1 "),
                                (new, 1, "erro: atividades do Strava que não entraram: 1 ")):
            with self.subTest(code=code):
                result = self.sync(self.event(f"n11-{code}", "T1"), job=True, check=False,
                                   strava=[bad, good], strava_detail_status={"9003": 404})
                self.assertEqual(result.returncode, code)
                self.assertIn(line, result.stderr)
                self.assertEqual(len(self.hevy_sets(f"n11-{code}")), 3)
                self.assertEqual(self.query("SELECT strava_id, name FROM cardio_sessions ORDER BY 1"),
                                 [(9001, "Nome antigo"), (9002, "Corrida ficticia")])

    def test_malformed_items_are_skipped_and_the_good_ones_fill(self):
        bad = {"SEM_ID": {"id": None}, "ID_OBJETO": {"id": {"x": 1}},
               "MUSCULO_OBJETO": {"primary_muscle_group": {"x": 1}},
               "MUSCULO_NUMERO": {"primary_muscle_group": 7},
               "MUSCULO_NUL": {"primary_muscle_group": "musculo\x00"},
               "MUSCULO_SURROGATE": {"primary_muscle_group": "musculo\ud800"},
               "SECUNDARIO_TEXTO": {"secondary_muscle_groups": "musculo_s"},
               "SECUNDARIO_OBJETO": {"secondary_muscle_groups": {"x": 1}},
               "SECUNDARIO_OBJETO_VAZIO": {"secondary_muscle_groups": {}},
               "SECUNDARIO_COM_OBJETO": {"secondary_muscle_groups": ["musculo_s", {"x": 1}]},
               "EQUIPAMENTO_OBJETO": {"equipment": {"x": 1}},
               "EQUIPAMENTO_LISTA": {"equipment": ["machine"]}}
        no_id = self.template("X", "musculo_n")
        del no_id["id"]
        items = [None, "texto", 7, ["lista"], no_id,
                 *({**self.template(key, "musculo_n"), **change} for key, change in bad.items()),
                 self.template("BOM", "musculo_n", ["musculo_s", None])]
        events = [self.event(f"w-{key}", key) for key in (*bad, "BOM")]
        result = self.sync(*events, templates=items, job=True)
        self.assertEqual(self.exercise("BOM"), ("musculo_n", ["musculo_s"], "machine"))
        for key in bad:
            with self.subTest(key):
                self.assertEqual(self.exercise(key), (None, [], None))
        self.assertIn(f"1 exercícios preenchidos, {len(bad)} seguem sem músculo", result.stdout)
        self.assertIn((9002,), self.query("SELECT strava_id FROM cardio_sessions"))
        for secret in (fake_sources.HEVY_KEY, "https", "Catalogo", "Exercicio"):
            self.assertNotIn(secret, result.stdout + result.stderr)

    def test_answer_without_the_shape_of_a_catalogue_is_a_warning(self):
        good = [self.template("N11", "musculo_n")]
        bodies = {"raiz nula": None, "raiz lista": good, "raiz texto": "x", "sem lista": {"page_count": 1},
                  "lista nula": {"page_count": 1, "exercise_templates": None},
                  "lista objeto": {"page_count": 1, "exercise_templates": {"x": 1}},
                  "page_count nulo": {"page_count": None, "exercise_templates": good},
                  "page_count lista": {"page_count": [1], "exercise_templates": good},
                  "page_count texto": {"page_count": "x", "exercise_templates": good},
                  "page_count booleano": {"page_count": True, "exercise_templates": good},
                  "page_count infinito": {"page_count": float("inf"), "exercise_templates": good}}
        for number, (name, body) in enumerate(bodies.items()):
            with self.subTest(name):
                cursor = self.cursor()
                # A tarefa inteira no primeiro; nos outros basta o código 0, que deixa o job seguir.
                result = self.sync(self.event(f"n11-{number}", "N11"), hevy_templates_body=body,
                                   job=not number, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("catálogo do Hevy indisponível (ValueError); exercícios sem músculo: 1",
                              result.stderr)
                self.assertEqual(len(self.hevy_sets(f"n11-{number}")), 3)
                self.assertNotEqual(self.cursor(), cursor)
                self.assertEqual(self.exercise("N11"), (None, [], None))
        self.assertIn((9002,), self.query("SELECT strava_id FROM cardio_sessions"))

    def test_database_error_is_not_reported_as_a_catalogue_failure(self):
        result = self.sync(self.event("n12", "N12"), templates=[self.template("N12", "musculo_n")],
                           during="REVOKE UPDATE (primary_muscle) ON exercises FROM treino_sync", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("InsufficientPrivilege", result.stderr)
        self.assertNotIn("catálogo do Hevy indisponível", result.stderr)
        self.assertEqual(len(self.hevy_sets("n12")), 3)

    def test_value_set_by_hand_while_the_catalogue_is_read_stays(self):
        self.sync(self.event("n13", "N13"), templates=[self.template("N13", "do_catalogo", ["outro"])],
                  during="UPDATE exercises SET primary_muscle = 'ajustado' WHERE hevy_template_id = 'N13'")
        self.assertEqual(self.exercise("N13"), ("ajustado", [], None))

    def test_no_database_connection_is_open_while_the_catalogue_is_read(self):
        # Espera até 2 s: o servidor leva um instante para encerrar a conexão já fechada.
        self.sync(self.event("n14", "N14"), templates=[self.template("N14", "musculo_n")], during="""
            DO $$ BEGIN
                FOR attempt IN 1..40 LOOP
                    PERFORM pg_stat_clear_snapshot();
                    IF NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename = 'treino_sync'
                                   AND datname = current_database()) THEN RETURN; END IF;
                    PERFORM pg_sleep(0.05);
                END LOOP;
                RAISE EXCEPTION 'conexao do sync aberta durante o catalogo';
            END $$""")
        self.assertEqual(self.exercise("N14")[0], "musculo_n")

    def test_removed_workout_is_not_pending(self):
        event, catalogue = self.event("n15", "N15"), [self.template("N15", "musculo_n")]
        removed = {"type": "deleted", "id": "n15", "deleted_at": f"{self.day(1)}T00:00:00Z"}
        self.sync(removed, event, templates=catalogue)  # do mais novo ao mais antigo
        self.assertEqual((self.pages, self.exercise("N15")), ([], (None, [], None)))
        self.sync(event, templates=catalogue)  # o treino volta
        self.assertEqual(self.exercise("N15")[0], "musculo_n")

    def test_empty_text_is_a_missing_muscle(self):
        self.sync(self.event("n16", "N16"))
        self.query("UPDATE exercises SET primary_muscle = '', equipment = '' "
                   "WHERE hevy_template_id = 'N16' RETURNING id")
        self.assertIn("Séries sem músculo principal: 3 de", self.run_treino("verify").stdout)
        self.sync(templates=[self.template("N16", "musculo_n")])
        self.assertEqual(self.exercise("N16"), ("musculo_n", [], "machine"))

    def test_verify_counts_sets_with_secondary_and_no_primary(self):
        self.sync(self.event("n17", "N17"))
        self.query("UPDATE exercises SET secondary_muscles = '{musculo_s}' "
                   "WHERE hevy_template_id = 'N17' RETURNING id")
        self.assertIn("Séries sem músculo principal: 3 de 9", self.run_treino("verify").stdout)


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class StravaLateUploadTests(SyncRoleCase):
    """Atividade do Strava enviada depois de outra mais recente: o sync relê 30 dias."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seeded_url = cls.admin_url

    def setUp(self):
        """Banco próprio, com a 9001 (15 dias atrás) e o marcador numa cópia do Hevy de 2 dias atrás."""
        from psycopg.conninfo import conninfo_to_dict

        type(self).admin_url = self.create_database(
            self.addCleanup, template=conninfo_to_dict(self.seeded_url)["dbname"])
        self.copy = self.activity(1, self.day(2), "Copia do Hevy", sport="WeightTraining")
        self.sync(self.copy)
        self.assertEqual(self.marker(), self.copy["start_date"])

    def sync(self, *activities, details=(), check=True, **options):
        """`details` são as completas; pedir uma que não está ali derruba o sync."""
        return self.run_treino("sync-strava", url=self.sync_url(), check=check, sources={
            "strava": list(activities), "strava_details": {str(a["id"]): a for a in details}, **options})

    def marker(self):
        return self.query("SELECT value FROM sync_state WHERE key = 'strava_last_start'")[0][0]

    def ids(self):
        return [strava_id for strava_id, in self.query("SELECT strava_id FROM cardio_sessions ORDER BY 1")]

    def test_late_upload_enters_and_nothing_else_changes(self):
        before = self.snapshot()
        late = self.activity(2, self.day(3), "Corrida atrasada")
        self.assertIn("Importadas: 1; atualizadas: 0", self.sync(self.copy, late, details=[late]).stdout)
        self.assertEqual(self.ids(), [2, 9001])
        self.assertEqual(self.marker(), self.copy["start_date"])

        after = self.snapshot()
        added = [row for row in after["cardio_sessions"] if row not in before["cardio_sessions"]]
        self.assertEqual([row["strava_id"] for row, in added], [2])
        self.assertEqual({**after, "cardio_sessions": [r for r in after["cardio_sessions"] if r not in added]},
                         before)
        # Repetir não duplica nem muda nada, e atividade que sumiu da lista continua no banco.
        for activities in ((self.copy, late), (self.copy,), ()):
            self.sync(*activities)
            self.assertEqual(self.snapshot(), after)
            self.assertEqual(self.marker(), self.copy["start_date"])

    def test_window_is_30_days_before_the_marker(self):
        # O marcador é de 2 dias atrás, às 10:00:00. Exatamente 30 dias antes dele já fica de fora.
        limit = self.day(32)
        inside = self.activity(10, limit, "30 dias menos 1 segundo", start_date=f"{limit}T10:00:01Z")
        outside = self.activity(11, limit, "30 dias exatos", start_date=f"{limit}T10:00:00Z")
        self.sync(self.copy, inside, outside, details=[inside, outside])
        self.assertEqual(self.ids(), [10, 9001])

    def test_marker_in_the_future_does_not_hide_activities(self):
        future = "2099-01-01T00:00:00Z"
        self.query("UPDATE sync_state SET value = %s WHERE key = 'strava_last_start' RETURNING key", (future,))
        run = self.activity(3, self.day(1), "Corrida")
        self.sync(run, details=[run])
        self.assertEqual(self.ids(), [3, 9001])
        self.assertEqual(self.marker(), future)

    def test_field_missing_from_the_summary_keeps_the_stored_value(self):
        full = self.activity(4, self.day(1), "Corrida", total_elevation_gain=10, average_speed=3,
                             max_speed=4, average_heartrate=100, max_heartrate=120, suffer_score=5,
                             calories=200)
        self.sync(full, details=[full])
        stored = self.query("SELECT to_jsonb(c) - 'synced_at' FROM cardio_sessions c WHERE strava_id = 4")[0][0]
        self.assertNotIn(None, stored.values())
        required = ("id", "start_date", "start_date_local", "sport_type")
        summary = {key: full[key] for key in required}
        for name, activity in (("ausente", summary), ("nulo", {**dict.fromkeys(full), **summary})):
            with self.subTest(name):
                self.sync({**activity, "name": f"Nome {name}"})
                self.assertEqual(self.query("SELECT to_jsonb(c) - 'synced_at' FROM cardio_sessions c "
                                            "WHERE strava_id = 4"), [({**stored, "name": f"Nome {name}"},)])

    def test_zero_and_false_replace_the_stored_value(self):
        numbers = ("distance", "moving_time", "elapsed_time", "total_elevation_gain", "average_speed",
                   "max_speed", "average_heartrate", "max_heartrate", "suffer_score", "calories")
        flags = ("commute", "trainer")
        columns = ("distance_m, moving_time_s, elapsed_time_s, elevation_gain_m, avg_speed_mps, max_speed_mps, "
                   "avg_heartrate, max_heartrate, relative_effort, calories, is_commute, is_trainer")
        for number, flag in ((7, True), (0, False)):
            run = self.activity(12, self.day(1), "Corrida",
                                **dict.fromkeys(numbers, number), **dict.fromkeys(flags, flag))
            self.sync(run, details=[run])
            self.assertEqual(self.query(f"SELECT {columns} FROM cardio_sessions WHERE strava_id = 12"),
                             [(number,) * 10 + (flag,) * 2])

    def test_short_page_does_not_end_the_reading(self):
        runs = [self.activity(number, self.day(20 - number), "Corrida") for number in (5, 6, 7)]
        self.sync(*runs, details=runs, strava_page_size=1)
        self.assertEqual(self.ids(), [5, 6, 7, 9001])

    def test_failure_in_the_middle_is_recovered_by_the_next_sync(self):
        # A primeira página já traz uma atividade depois do marcador, que não pode avançar.
        runs = [self.activity(5, self.day(3), "Corrida"), self.activity(6, self.day(1), "Corrida"),
                self.activity(8, self.day(1), "Corrida", start_date=f"{self.day(1)}T12:00:00Z")]
        failed = self.sync(*runs, details=runs, strava_page_size=2, strava_fail_page=2, check=False)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("HTTP 500", failed.stderr)
        self.assertEqual(self.ids(), [5, 6, 9001])
        self.assertEqual(self.marker(), self.copy["start_date"])
        self.sync(*runs, details=runs[2:])
        self.assertEqual(self.ids(), [5, 6, 8, 9001])
        self.assertEqual(self.marker(), runs[2]["start_date"])

    def set_marker(self, value):
        self.query("UPDATE sync_state SET value = %s WHERE key = 'strava_last_start' RETURNING key", (value,))

    def assert_skipped(self, result, *missing, outdated=()):
        """O resumo de sempre e, no stderr, só a contagem e os tipos. Código 1 se alguma não entrou."""
        self.assertEqual(result.returncode, 1 if missing else 0)
        self.assertIn("Importadas: ", result.stdout)
        self.assertEqual(result.stderr.splitlines(), [
            f"{label}: {len(kinds)} ({'; '.join(f'{kind}: 1' for kind in kinds)})"
            for label, kinds in (("aviso: atividades do Strava não atualizadas", outdated),
                                 ("erro: atividades do Strava que não entraram", missing)) if kinds])

    def test_unreadable_stored_activity_stays_as_it_was_and_the_new_one_enters(self):
        shape, refused = "dado fora do formato", "recusada pelo banco, "
        cases = (({"distance": ""}, shape), ({"distance": {"km": 5}}, shape), ({"distance": True}, shape),
                 ({"distance": float("inf")}, shape),
                 ({"commute": "sim"}, shape), ({"start_date_local": "ontem"}, shape),
                 ({"sport_type": None}, shape), ({"name": "\ud800"}, shape), ({"start_date": None}, shape),
                 ({"moving_time": 10 ** 12}, refused + "NumericValueOutOfRange"),
                 ({"name": "Nome\0secreto"}, refused + "DataError"))
        stored = "SELECT to_jsonb(c) FROM cardio_sessions c WHERE strava_id = 9001"
        before = self.query(stored)
        for number, (bad, kind) in enumerate(cases):
            with self.subTest(bad):
                old = {**self.activity(9001, self.day(15), "Nome secreto"), **bad}
                new = self.activity(20 + number, self.day(1), "Corrida",
                                    start_date=f"{self.day(1)}T10:00:{number:02}Z")
                result = self.sync(old, new, details=[new], check=False)
                self.assert_skipped(result, outdated=[kind])
                self.assertIn("Importadas: 1; atualizadas: 0", result.stdout)
                self.assertEqual(self.query(stored), before)
                self.assertIn(new["id"], self.ids())
                self.assertEqual(self.marker(), new["start_date"])

    def test_stored_and_new_failures_have_a_line_each(self):
        self.set_marker(f"{self.day(60)}T10:00:00Z")
        old = self.activity(9001, self.day(15), "Nome novo", distance="")
        lost, bad = self.activity(45, self.day(50), "Corrida"), self.activity(46, self.day(12), "Corrida")
        new = self.activity(47, self.day(1), "Corrida")
        result = self.sync(old, lost, bad, new, details=[{**bad, "distance": ""}, new],
                           strava_detail_status={"45": 404}, check=False)
        self.assert_skipped(result, "dado fora do formato", "detalhe com HTTP 404",
                            outdated=["dado fora do formato"])
        self.assertEqual(self.ids(), [47, 9001])
        self.assertEqual(self.marker(), f"{self.day(20)}T09:59:59Z")

    def test_stored_failure_older_than_30_days_does_not_hold_the_marker(self):
        self.set_marker(f"{self.day(60)}T10:00:00Z")
        old, new = self.activity(48, self.day(50), "Corrida"), self.activity(49, self.day(1), "Corrida")
        self.sync(old, details=[old])
        self.assertEqual(self.marker(), old["start_date"])
        # Se ela segurasse o marcador, ele pararia 30 dias depois dela, antes da nova.
        result = self.sync({**old, "distance": ""}, new, details=[new], check=False)
        self.assert_skipped(result, outdated=["dado fora do formato"])
        self.assertEqual(self.ids(), [48, 49, 9001])
        self.assertEqual(self.marker(), new["start_date"])

    def test_marker_held_by_a_start_with_a_fraction_is_in_whole_seconds(self):
        self.set_marker(f"{self.day(60)}T10:00:00Z")
        run = self.activity(51, self.day(50), "Corrida", start_date=f"{self.day(50)}T10:00:00.500Z")
        new = self.activity(52, self.day(1), "Corrida")
        failed = {"strava_detail_status": {"51": 404}, "check": False}
        self.assert_skipped(self.sync(run, **failed), "detalhe com HTTP 404")
        self.assertEqual(self.marker(), f"{self.day(50)}T10:00:00Z")
        self.assert_skipped(self.sync(run, new, details=[new], **failed), "detalhe com HTTP 404")
        self.assertEqual(self.ids(), [52, 9001])
        self.assertEqual(self.marker(), f"{self.day(20)}T09:59:59Z")
        # Continua na janela: a leitura seguinte pede o detalhe de novo e ela entra.
        self.sync(run, new, details=[run])
        self.assertEqual(self.ids(), [51, 52, 9001])
        self.assertEqual(self.marker(), new["start_date"])

    def test_missing_detail_of_a_hevy_copy_holds_the_marker(self):
        self.set_marker(f"{self.day(60)}T10:00:00Z")
        # Só a descrição, que não vem na lista, diria que é uma cópia do Hevy.
        copy = self.activity(40, self.day(50), "Copia do Hevy", sport="Workout")
        new = self.activity(41, self.day(1), "Corrida")
        for new_details in ([new], []):
            result = self.sync(copy, new, details=new_details, strava_detail_status={"40": 404}, check=False)
            self.assert_skipped(result, "detalhe com HTTP 404")
            self.assertEqual(self.ids(), [41, 9001])
            self.assertEqual(self.marker(), f"{self.day(20)}T09:59:59Z")

    def test_new_activity_that_failed_enters_when_it_is_fixed(self):
        self.set_marker(f"{self.day(60)}T10:00:00Z")
        run = self.activity(42, self.day(50), "Corrida")
        bad = {**run, "distance": ""}
        newer = [self.activity(43, self.day(10), "Corrida"), self.activity(44, self.day(9), "Corrida")]
        self.assert_skipped(self.sync(run, details=[bad], check=False), "dado fora do formato")
        self.assertEqual(self.marker(), run["start_date"])
        for _ in range(3):
            self.assert_skipped(self.sync(run, *newer, details=[bad, *newer], check=False),
                                "dado fora do formato")
            self.assertEqual(self.ids(), [43, 44, 9001])
            self.assertEqual(self.marker(), f"{self.day(20)}T09:59:59Z")
        fixed = self.sync(run, *newer, details=[run])
        self.assertEqual((fixed.returncode, fixed.stderr), (0, ""))
        self.assertEqual(self.ids(), [42, 43, 44, 9001])
        self.assertEqual(self.marker(), newer[1]["start_date"])

    def test_activity_that_cannot_be_placed_in_time_stops_the_marker(self):
        before = self.marker()
        run = self.activity(50, self.day(1), "Corrida")
        without_start = {key: value for key, value in run.items() if key != "start_date"}
        without_id = {key: value for key, value in run.items() if key != "id"}
        cases = (without_start, {**run, "start_date": None}, {**run, "start_date": "ontem"},
                 {**run, "start_date": f"{self.day(1)}T10:00:00"}, without_id, {**run, "id": "50"}, None)
        for number, bad in enumerate(cases):
            with self.subTest(bad):
                new = self.activity(60 + number, self.day(1), "Corrida")
                self.assert_skipped(self.sync(bad, new, details=[run, new], check=False),
                                    "dado fora do formato")
                self.assertIn(new["id"], self.ids())
                self.assertNotIn(50, self.ids())
                self.assertEqual(self.marker(), before)

    def test_first_sync_with_a_failure(self):
        self.query("DELETE FROM sync_state WHERE key = 'strava_last_start' RETURNING key")
        old, new = self.activity(70, self.day(50), "Corrida"), self.activity(71, self.day(1), "Corrida")
        self.sync({**old, "start_date": None}, new, details=[new], check=False)
        self.assertEqual(self.query("SELECT value FROM sync_state WHERE key = 'strava_last_start'"), [])
        self.assertEqual(self.ids(), [71, 9001])
        self.sync(old, new, strava_detail_status={"70": 404}, check=False)
        self.assertEqual(self.marker(), f"{self.day(20)}T09:59:59Z")

    def test_general_failure_stops_the_sync_and_keeps_the_marker(self):
        before = self.marker()
        runs = [self.activity(80, self.day(1), "Corrida"),
                self.activity(81, self.day(1), "Corrida", start_date=f"{self.day(1)}T11:00:00Z")]
        for status, message in ((401, "HTTP 401"), (403, "HTTP 403"), (500, "HTTP 500"),
                                ("timeout", "TimeoutError"), ("json", "JSONDecodeError")):
            with self.subTest("detalhe", status=status):
                result = self.sync(*runs, details=runs, strava_detail_status={"80": status}, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn("que não entraram", result.stderr)
                self.assertEqual(self.ids(), [9001])
                self.assertEqual(self.marker(), before)
        for name, options, message in (
                *((str(status), {"strava_fail_status": status}, f"HTTP {status}") for status in (401, 404, 500)),
                *((json.dumps(body), {"strava_fail_body": body}, "não é uma lista")
                  for body in ({"message": "fictional"}, {}, None))):
            with self.subTest("lista", case=name):
                result = self.sync(*runs, details=runs, strava_page_size=1, strava_fail_page=2,
                                   check=False, **options)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.ids(), [80, 9001])
                self.assertEqual(self.marker(), before)

    def test_missing_database_permission_is_a_general_failure(self):
        before = self.marker()
        with self.psycopg.connect(self.admin_url) as conn:
            conn.execute("REVOKE INSERT ON cardio_sessions FROM treino_sync")
        run = self.activity(82, self.day(1), "Corrida")
        result = self.sync(run, details=[run], check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("InsufficientPrivilege", result.stderr)
        self.assertEqual(self.marker(), before)

    def test_database_connection_lost_in_one_write_is_a_general_failure(self):
        before = self.marker()
        # Só a gravação da 84 perde a conexão; as outras conexões do sync funcionam.
        with self.psycopg.connect(self.admin_url) as conn:
            conn.execute("CREATE FUNCTION cut_connection() RETURNS trigger LANGUAGE plpgsql AS "
                         "$$ BEGIN PERFORM pg_terminate_backend(pg_backend_pid()); RETURN NEW; END $$")
            conn.execute("CREATE TRIGGER cut_connection BEFORE INSERT ON cardio_sessions FOR EACH ROW "
                         "WHEN (NEW.strava_id = 84) EXECUTE FUNCTION cut_connection()")
        runs = [self.activity(84, self.day(1), "Corrida"),
                self.activity(85, self.day(1), "Corrida", start_date=f"{self.day(1)}T11:00:00Z")]
        result = self.sync(*runs, details=runs, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("AdminShutdown", result.stderr)
        self.assertNotIn("que não entraram", result.stderr)
        self.assertEqual(self.ids(), [9001])
        self.assertEqual(self.marker(), before)

    def test_older_sync_that_ends_later_does_not_move_the_marker_back(self):
        newer = f"{self.day(0)}T00:00:00Z"
        run = self.activity(83, self.day(1), "Corrida")
        self.sync(run, details=[run], during_strava={"url": self.admin_url, "statement":
                  f"UPDATE sync_state SET value = '{newer}' WHERE key = 'strava_last_start'"})
        self.assertEqual(self.ids(), [83, 9001])
        self.assertEqual(self.marker(), newer)


# Papel é do servidor inteiro: apagar o banco de teste não apaga o papel que as migrations
# (ou SupabaseRolesTests) criaram. Sai no fim só o que não existia antes, mesmo com falha.
TEST_ROLES = ("treino_mcp", "treino_painel", "treino_sync", *SupabaseRolesTests.API_ROLES,
              SupabaseRolesTests.OTHER_ROLE)
roles_before = set()


def existing_test_roles(conn):
    return {name for (name,) in conn.execute(
        "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (list(TEST_ROLES),))}


def setUpModule():
    if SERVER_URL:
        import psycopg

        with psycopg.connect(SERVER_URL) as conn:
            roles_before.update(existing_test_roles(conn))


def tearDownModule():
    if SERVER_URL:
        import psycopg

        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            for role in sorted(existing_test_roles(conn) - roles_before):
                conn.execute(f'DROP ROLE "{role}"')


@unittest.skipUnless(SERVER_URL, "TREINO_TEST_DATABASE_URL não definida (teste de banco)")
class ReportGapsTests(unittest.TestCase):
    """Lacunas do relatório: só semanas já encerradas, com os dados fictícios de examples/.

    A demo tem treino nas semanas 2026-15 e 2026-16 e nenhum nas 2026-14 e 2026-17.
    """

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        cls.psycopg = psycopg
        name = f"treino_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
        cls.addClassCleanup(cls.drop_database, name)
        params = conninfo_to_dict(SERVER_URL)
        params["dbname"] = name
        cls.url = make_conninfo(**params)

        cls.root = Path(tempfile.mkdtemp(prefix="treino-root-"))
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)
        for folder in ("examples", "supabase"):
            shutil.copytree(ROOT / folder, cls.root / folder)
        shutil.copy2(ROOT / "exercise_aliases.csv", cls.root)
        shutil.copytree(ROOT / "examples" / "hevy", cls.root / "data" / "raw")
        for command in (("init-db",), ("import-hevy",), ("aliases", "apply"), ("import-obsidian",)):
            cls.run_python("-m", "treino_evolucao", *command)

    @classmethod
    def drop_database(cls, name):
        with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    @classmethod
    def run_python(cls, *args):
        env = {**os.environ, "DATABASE_URL": cls.url, "TREINO_ROOT": str(cls.root),
               "OBSIDIAN_LOGS_DIR": str(cls.root / "examples" / "obsidian"),
               "EXERCISE_ALIASES_FILE": str(cls.root / "exercise_aliases.csv"),
               "TRAINING_HISTORY_START": "2026-01-05", "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run([sys.executable, *args], env=env, capture_output=True,
                                text=True, encoding="utf-8")
        if result.returncode:
            raise AssertionError(f"{' '.join(args)}:\n{result.stderr}")
        return result.stdout

    def gaps(self, today, weeks=3):
        """Linhas da seção de lacunas; confere que o terminal conta os mesmos itens."""
        # `treino report` não aceita data de referência: chama make_report em outro processo.
        out = self.run_python("-c", (
            "from datetime import date; from treino_evolucao.report import make_report; "
            f"make_report(weeks={weeks}, today=date.fromisoformat('{today}'))"))
        text = (self.root / "reports" / f"relatorio-{today}.md").read_text(encoding="utf-8")
        section = text.split("## Lacunas: semanas sem treino\n", 1)[1]
        lines = [line for line in section.splitlines() if line]
        items = [line for line in lines if line.startswith("- ")]
        self.assertIn(f", {len(items)} semanas sem treino)", out)
        return lines

    def test_monday_without_workout_is_not_a_gap(self):
        # Só a semana em curso (2026-17) seria lacuna.
        self.assertEqual(self.gaps("2026-04-20"), ["Nenhuma."])

    def test_week_becomes_a_gap_after_it_ends(self):
        self.assertEqual(self.gaps("2026-04-27"), ["- 2026-17 (2026-04-20)"])

    def test_closed_week_without_workout_stays_in_the_list(self):
        self.assertEqual(self.gaps("2026-04-19"), ["- 2026-14 (2026-03-30)"])

    def test_week_ending_on_sunday_is_still_in_progress(self):
        with self.psycopg.connect(self.url) as conn:
            removed = [row[0] for row in conn.execute(
                "UPDATE workouts SET deleted_at = now() WHERE deleted_at IS NULL "
                "AND (start_time AT TIME ZONE 'America/Sao_Paulo')::date "
                "BETWEEN '2026-04-13' AND '2026-04-19' RETURNING id")]
        self.addCleanup(self.restore, removed)
        self.assertEqual(len(removed), 2)
        # Domingo: a 2026-16 ainda não terminou. Na segunda, ela entra na lista.
        self.assertEqual(self.gaps("2026-04-19"), ["- 2026-14 (2026-03-30)"])
        self.assertEqual(self.gaps("2026-04-20"), ["- 2026-16 (2026-04-13)"])

    def restore(self, ids):
        with self.psycopg.connect(self.url) as conn:
            conn.execute("UPDATE workouts SET deleted_at = NULL WHERE id = ANY(%s)", (ids,))


if __name__ == "__main__":
    unittest.main()
