"""Quick start fictício contra um Postgres de verdade: migrations, imports duas vezes, verify.

Roda só com TREINO_TEST_DATABASE_URL apontando para um servidor onde o usuário
pode criar bancos (no CI, o Postgres de serviço). O teste cria um banco novo com
nome aleatório, roda tudo nele e apaga no fim: nenhum banco existente é tocado.
Os dados são os fictícios de examples/.
"""

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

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
                "semana_conta_com: [A, B]\nrotina_A: id-ficticio-a\nrotina_B: id-ficticio-b\n---\n")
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
                        "semana_conta_com: [A, B]\nrotina_A: id-ficticio-a\n"
                        "rotina_B: id-ficticio-b\n---\n", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
