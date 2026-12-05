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
VIEWS = ("v_session_summary", "v_weekly_volume_by_muscle", "v_exercise_progression", "v_weekly_cardio")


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
        params = conninfo_to_dict(SERVER_URL)
        params["dbname"] = cls.dbname
        cls.url = make_conninfo(**params)

        # Raiz temporária: data/ e reports/ não sujam o checkout.
        cls.root = Path(tempfile.mkdtemp(prefix="treino-root-"))
        for name in ("examples", "supabase", "exercise_aliases.csv"):
            (cls.root / name).symlink_to(ROOT / name)
        shutil.copytree(ROOT / "examples" / "hevy", cls.root / "data" / "raw")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)
        with cls.psycopg.connect(SERVER_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{cls.dbname}" WITH (FORCE)')

    def env(self, **extra):
        return {**os.environ, "DATABASE_URL": self.url, "TREINO_ROOT": str(self.root),
                "OBSIDIAN_LOGS_DIR": str(self.root / "examples" / "obsidian"),
                "TREINO_NOTES_DIR": str(self.root / "examples" / "notes"),
                "PYTHONIOENCODING": "utf-8", **extra}

    def treino(self, *args, **extra):
        env = self.env(**extra)
        result = subprocess.run([sys.executable, "-m", "treino_evolucao", *args],
                                env=env, capture_output=True, text=True)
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

    def check_mcp_read_only_role(self):
        from psycopg import errors
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        password = secrets.token_urlsafe(24)
        out = self.treino("setup", "mcp-role", TREINO_MCP_PASSWORD=password)
        self.assertNotIn(password, out)
        params = conninfo_to_dict(self.url)
        params.update(user="treino_mcp", password=password)
        mcp_url = make_conninfo(**params)

        with self.psycopg.connect(mcp_url, autocommit=True) as conn:
            for view in VIEWS:
                conn.execute(f"SELECT * FROM {view} LIMIT 1")
            for statement in ("SELECT * FROM workouts LIMIT 1", "SELECT * FROM sync_state",
                              "DELETE FROM workouts", "CREATE TABLE x (id int)"):
                with self.assertRaises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction),
                                       msg=statement):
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
                resources = (await client.list_resources()).resources
                return tools, results, resources

        tools, results, resources = asyncio.run(run())
        self.assertEqual(len(tools), 5)
        for name, result in results.items():
            self.assertFalse(result.is_error, f"{name}: {result.content[0].text}")
            payload = json.loads(result.content[0].text)
            self.assertNotIn("title", json.dumps(payload["rows"]))
        sessions = json.loads(results["session_summary"].content[0].text)
        self.assertEqual(sessions["row_count"], self.counts()["v_session_summary"])
        self.assertEqual(len(resources), 4)


if __name__ == "__main__":
    unittest.main()
