"""Lista de permissão das notas de metodologia, com as notas fictícias de examples/notes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_notes

NOTES = Path(__file__).resolve().parents[1] / "examples" / "notes"
DEFAULT = ["current-cycle.md", "rules/operational-restrictions.md", "rules/progression.md",
           "rules/weekly-volume.md"]


def names(notes):
    return [note.relative for note in notes]


class NotesAllowListTests(unittest.TestCase):
    def test_default_is_rules_and_current_cycle_only(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES), "TREINO_NOTES_ALLOW": ""}):
            self.assertEqual(names(mcp_notes.allowed_notes()), DEFAULT)

    def test_archive_inbox_logs_and_health_stay_out_even_with_a_broad_pattern(self):
        served = names(mcp_notes.allowed_notes(NOTES, ["**/*.md", "*/*.md", "archive/*.md",
                                                       "health/profile.md", "logs/*.md"]))
        self.assertEqual(served, ["README.md", *DEFAULT])
        for folder in ("archive/", "inbox/", "logs/", "health/"):
            self.assertFalse([name for name in served if name.startswith(folder)], folder)

    def test_denied_names_with_prefixes_and_accents(self):
        for relative in ("Arquivo antigo/x.md", "_inbox-x/x.md", "Logs e Aprendizados/x.md",
                         "pessoal/saúde-geral.md", "rules/Health notes.md", "01-Archive/x.md",
                         "rules/exame-sangue.md", "notes/lesão-ombro.md", "medical/x.md",
                         "injury-log/x.md", "perfil/x.md"):
            self.assertTrue(mcp_notes.denied(relative), relative)
        for relative in ("rules/progression.md", "current-cycle.md", "rules/catalogue.md"):
            self.assertFalse(mcp_notes.denied(relative), relative)

    def test_only_markdown_inside_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            (root / "rules").mkdir()
            (root / "rules" / "a.md").write_text("# a", encoding="utf-8")
            (root / "rules" / "b.txt").write_text("b", encoding="utf-8")
            (Path(outside) / "secret.md").write_text("fora", encoding="utf-8")
            try:
                (root / "rules" / "link.md").symlink_to(Path(outside) / "secret.md")
            except OSError:
                pass  # Windows sem permissão para symlink: o resto do teste vale
            served = names(mcp_notes.allowed_notes(root, ["rules/*", "../*.md", "/etc/*"]))
            self.assertEqual(served, ["rules/a.md"])

    def test_symlink_into_health_file_or_folder_is_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            health = root / "health"
            health.mkdir()
            (health / "profile.md").write_text("# profile", encoding="utf-8")
            (health / "other.md").write_text("# other", encoding="utf-8")
            (root / "rules").mkdir()
            (root / "rules" / "safe.md").write_text("# safe", encoding="utf-8")
            try:
                (root / "rules" / "x.md").symlink_to(health / "profile.md")
                (root / "rules-health").symlink_to(health, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks not available on this Windows setup")
            served = names(mcp_notes.allowed_notes(
                root, ["rules/*.md", "rules-health/*.md", "health/*.md"]))
            self.assertEqual(served, ["rules/safe.md"])
            note = mcp_notes.Note("rules/x.md", root / "rules" / "x.md")
            with self.assertRaises(PermissionError):
                mcp_notes.read_note(note, root=root)

    def test_missing_folder_serves_nothing(self):
        self.assertEqual(mcp_notes.allowed_notes(Path("/nao/existe"), ["*.md"]), [])

    def test_read_shows_when_the_note_was_updated(self):
        note = mcp_notes.allowed_notes(NOTES, ["current-cycle.md"])[0]
        text = mcp_notes.read_note(note, root=NOTES)
        self.assertIn(f"last updated {note.updated}", text.splitlines()[0])
        self.assertIn("# Current cycle (fictional)", text)


if __name__ == "__main__":
    unittest.main()
