"""Endereço do banco escolhido por db.connect(), sem rede e sem Postgres."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import db, env

DEFAULT_URL = "postgresql://postgres:postgres@127.0.0.1:58322/postgres"
ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"


class DatabaseUrlTests(unittest.TestCase):
    def setUp(self):
        # Raiz vazia: o .env de quem roda os testes nunca é lido.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def connected_url(self, **environ):
        with patch.dict(os.environ, environ, clear=True), \
                patch.object(env, "ROOT", self.root), \
                patch.object(db.psycopg, "connect") as connect:
            db.connect()
        connect.assert_called_once()
        return connect.call_args.args[0]

    def test_missing_variable_uses_default(self):
        self.assertEqual(self.connected_url(), DEFAULT_URL)

    def test_empty_or_blank_variable_uses_default(self):
        for value in ("", "   ", "\t"):
            with self.subTest(value=value):
                self.assertEqual(self.connected_url(DATABASE_URL=value), DEFAULT_URL)

    def test_untouched_env_example_uses_default(self):
        shutil.copyfile(ENV_EXAMPLE, self.root / ".env")
        self.assertIn("DATABASE_URL=", ENV_EXAMPLE.read_text(encoding="utf-8").splitlines())
        self.assertEqual(self.connected_url(), DEFAULT_URL)

    def test_filled_variable_is_used_unchanged(self):
        url = "postgresql://treino@db.example:5433/treino?sslmode=require"
        self.assertEqual(self.connected_url(DATABASE_URL=url), url)

    def test_filled_env_file_is_used_unchanged(self):
        url = "postgresql://treino@db.example:5433/treino?sslmode=require"
        (self.root / ".env").write_text(f"DATABASE_URL={url}\n", encoding="utf-8")
        self.assertEqual(self.connected_url(), url)


if __name__ == "__main__":
    unittest.main()
