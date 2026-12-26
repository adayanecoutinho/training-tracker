"""Confere, sem rede e sem banco, que os dados fictícios de examples/ seguem os formatos lidos pelo ETL."""
import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from treino_evolucao import env, generate_aliases, import_obsidian, obsidian_parser
from treino_evolucao.history_config import DEFAULT_HISTORY_START
from treino_evolucao.import_hevy import SET_TYPES

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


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
        os.environ.pop("EXERCISE_ALIASES_FILE", None)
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


if __name__ == "__main__":
    unittest.main()
