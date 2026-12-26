"""Confere, sem rede e sem banco, que os dados fictícios de examples/ seguem os formatos lidos pelo ETL."""
import contextlib
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from treino_evolucao import (apply_aliases, cli, env, generate_aliases, import_obsidian,
                             obsidian_parser)
from treino_evolucao.history_config import DEFAULT_HISTORY_START
from treino_evolucao.import_hevy import SET_TYPES

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def load(name):
    return json.loads((EXAMPLES / "hevy" / f"{name}.json").read_text(encoding="utf-8"))


class HevyExampleTests(unittest.TestCase):
    def test_backup_has_the_files_import_hevy_reads(self):
        for name in ("exercise_templates", "workouts", "body_measurements"):
            self.assertIsInstance(load(name), list)
        self.assertTrue((EXAMPLES / "hevy" / "_dumped_at.txt").exists())

    def test_workouts_reference_known_templates_and_valid_set_types(self):
        templates = {t["id"] for t in load("exercise_templates")}
        workouts = load("workouts")
        self.assertTrue(workouts)
        for workout in workouts:
            for key in ("id", "title", "start_time", "end_time", "updated_at", "exercises"):
                self.assertIn(key, workout)
            self.assertGreaterEqual(workout["start_time"][:10], DEFAULT_HISTORY_START)
            for exercise in workout["exercises"]:
                self.assertIn(exercise["exercise_template_id"], templates)
                for item in exercise["sets"]:
                    self.assertIn(item["type"], SET_TYPES)


class ObsidianExampleTests(unittest.TestCase):
    def test_parser_reads_the_demo_logs(self):
        with patch.dict(os.environ, {"OBSIDIAN_LOGS_DIR": str(EXAMPLES / "obsidian")}):
            sessions = obsidian_parser.logs()
        self.assertEqual(len(sessions), 4)
        titles = {title for _, title in sessions}
        self.assertIn("Descanso", titles)
        rows = [row for rows in sessions.values() for row in rows]
        sets = [s for row in rows for s in obsidian_parser.parsed_sets(row)]
        self.assertTrue(any(s["rir"] is not None for s in sets))
        # '16 (2×8)' vira 8 kg por haltere, com o texto original na nota.
        self.assertTrue(any(s["weight_kg"] == 8.0 and "Peso original" in (s["notes"] or "") for s in sets))
        self.assertTrue(any(row["cardio_seconds"] == 1200 for row in rows))


class AliasesFileTests(unittest.TestCase):
    """O CSV do repositório é só exemplo; EXERCISE_ALIASES_FILE aponta para o real."""

    def setUp(self):
        # Sem o .env de quem roda os testes.
        for mock in (patch.object(env, "load_env"), patch.dict(os.environ)):
            mock.start()
            self.addCleanup(mock.stop)
        for name in ("EXERCISE_ALIASES_FILE", *env.REAL_DATA_VARS):
            os.environ.pop(name, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "nomes.csv"

    def demo_names(self):
        hevy = {e["title"] for w in load("workouts") for e in w["exercises"]}
        with patch.dict(os.environ, {"OBSIDIAN_LOGS_DIR": str(EXAMPLES / "obsidian")}):
            logs = {row["exercise"] for rows in obsidian_parser.logs().values() for row in rows}
        return {("hevy", n) for n in hevy} | {("obsidian", n) for n in logs}

    def test_repository_file_has_only_the_demo_names(self):
        with env.aliases_file().open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual({(r["source"], r["name"]) for r in rows}, self.demo_names())
        self.assertTrue(all(r["canonical_name"] for r in rows))

    def test_a_configured_file_that_does_not_exist_is_an_error(self):
        os.environ["EXERCISE_ALIASES_FILE"] = str(self.path)
        with self.assertRaises(FileNotFoundError):
            import_obsidian.obsidian_aliases()

    def test_generate_writes_only_beside_the_configured_file(self):
        example = env.aliases_file()
        before = example.read_bytes()
        os.environ["EXERCISE_ALIASES_FILE"] = str(self.path)
        conn = MagicMock()
        conn.__enter__.return_value.execute.return_value.fetchall.return_value = [("Nome Inventado",)]
        with patch.object(generate_aliases, "connect", return_value=conn), \
                patch.object(generate_aliases, "load", return_value=[]), \
                patch.object(generate_aliases, "logs", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            generate_aliases.run()
        self.assertIn("Nome Inventado", self.path.read_text(encoding="utf-8-sig"))
        self.assertTrue((self.path.parent / "reports" / "aliases-pendentes.md").exists())
        self.assertEqual(example.read_bytes(), before)


class RealDataGuardTests(unittest.TestCase):
    """Sinal de dados reais sem EXERCISE_ALIASES_FILE: os três comandos param sem gravar."""

    COMMANDS = {("aliases", "generate"): (generate_aliases, "generate_aliases.py"),
                ("aliases", "apply"): (apply_aliases, "apply_aliases.py"),
                ("import-obsidian",): (import_obsidian, "import_obsidian.py")}
    VALUE = "valor-ficticio"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        shutil.copy(ROOT / "exercise_aliases.csv", self.root)
        shutil.copytree(EXAMPLES, self.root / "examples")
        shutil.copytree(EXAMPLES / "hevy", self.root / "data" / "raw")
        for mock in (patch.object(env, "ROOT", self.root), patch.dict(os.environ)):
            mock.start()
            self.addCleanup(mock.stop)
        for name in ("EXERCISE_ALIASES_FILE", *env.REAL_DATA_VARS):
            os.environ.pop(name, None)

    def files(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def assert_stops(self, signals):
        before = self.files()
        for command, (module, _) in self.COMMANDS.items():
            err = io.StringIO()
            with self.subTest(command=command, signals=signals), \
                    patch.object(module, "connect") as connect, contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(list(command)), 1)
                connect.assert_not_called()
            for name in (*signals, "EXERCISE_ALIASES_FILE"):
                self.assertIn(name, err.getvalue())
            self.assertNotIn(self.VALUE, err.getvalue())
            self.assertNotIn(str(self.root), err.getvalue())
        self.assertEqual(self.files(), before)

    def signal(self, name):
        # Pasta de logs que existe: a parada vem da trava, não da falta da pasta.
        if name == "OBSIDIAN_LOGS_DIR":
            shutil.copytree(EXAMPLES / "obsidian", self.root / self.VALUE, dirs_exist_ok=True)
            return str(self.root / self.VALUE)
        return self.VALUE

    def test_each_signal_alone_stops_the_three_commands(self):
        for name in env.REAL_DATA_VARS:
            with patch.dict(os.environ, {name: self.signal(name)}):
                self.assert_stops([name])

    def test_an_empty_variable_counts_as_missing(self):
        for value in ("", "  "):
            with patch.dict(os.environ, {"HEVY_API_KEY": self.VALUE, "EXERCISE_ALIASES_FILE": value}):
                self.assert_stops(["HEVY_API_KEY"])

    def test_the_configured_file_is_used_with_real_data(self):
        path = self.root / "revisado.csv"
        with patch.dict(os.environ, {"HEVY_API_KEY": self.VALUE, "OBSIDIAN_LOGS_DIR": self.VALUE,
                                     "EXERCISE_ALIASES_FILE": str(path)}):
            self.assertEqual(env.aliases_file(), path)

    def test_without_a_signal_the_demo_file_is_used(self):
        self.assertEqual(env.aliases_file(), self.root / "exercise_aliases.csv")
        with patch.dict(os.environ, {name: "" for name in env.REAL_DATA_VARS}):
            self.assertEqual(env.aliases_file(), self.root / "exercise_aliases.csv")

    def test_a_signal_in_dotenv_stops_the_cli_and_the_old_scripts(self):
        (self.root / ".env").write_text(f"HEVY_API_KEY={self.VALUE}\nEXERCISE_ALIASES_FILE=\n",
                                        encoding="utf-8")
        before = self.files()
        environ = {**os.environ, "TREINO_ROOT": str(self.root), "PYTHONIOENCODING": "utf-8",
                   # Porta fechada: chegar ao banco daria outro erro.
                   "DATABASE_URL": "postgresql://postgres@127.0.0.1:1/postgres"}
        calls = [call for command, (_, script) in self.COMMANDS.items()
                 for call in (["-m", "treino_evolucao", *command], [script])]
        runs = [subprocess.Popen([sys.executable, *call], cwd=ROOT, env=environ, encoding="utf-8",
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for call in calls]
        for call, run in zip(calls, runs):
            out, err = run.communicate(timeout=60)
            with self.subTest(call=call):
                self.assertEqual(run.returncode, 1, err)
                self.assertIn("Sinal de dados reais em HEVY_API_KEY", err)
                self.assertNotIn(self.VALUE, out + err)
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
