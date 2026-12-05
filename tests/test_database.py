"""Quick start fictício contra um Postgres de verdade: migrations, imports duas vezes, verify.

Roda só com TREINO_TEST_DATABASE_URL apontando para um servidor onde o usuário
pode criar bancos (no CI, o Postgres de serviço). O teste cria um banco novo com
nome aleatório, roda tudo nele e apaga no fim: nenhum banco existente é tocado.
Os dados são os fictícios de examples/.
"""

import os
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

    def treino(self, *args):
        env = {**os.environ, "DATABASE_URL": self.url, "TREINO_ROOT": str(self.root),
               "OBSIDIAN_LOGS_DIR": str(self.root / "examples" / "obsidian"),
               "PYTHONIOENCODING": "utf-8"}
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


if __name__ == "__main__":
    unittest.main()
