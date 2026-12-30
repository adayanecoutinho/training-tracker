"""Notas do cofre servidas pelo MCP (ADR 0011), com as notas fictícias de examples/notes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_notes

NOTES = Path(__file__).resolve().parents[1] / "examples" / "notes"
ALL = ["README.md", "archive/old-cycle.md", "current-cycle.md", "health/profile.md",
       "inbox/draft.md", "logs/2026-03.md", "rules/operational-restrictions.md",
       "rules/progression.md", "rules/weekly-volume.md", "science/rest-intervals.md"]


def names(notes):
    return [note.relative for note in notes]


class VaultNotesTests(unittest.TestCase):
    def test_every_markdown_note_in_the_vault_is_served(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES)}):
            self.assertEqual(names(mcp_notes.allowed_notes()), ALL)

    def test_hidden_folders_and_non_markdown_stay_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in (".obsidian", ".claude", ".trash", "Pasta/.oculta", "Pasta"):
                (root / folder).mkdir(parents=True, exist_ok=True)
            (root / ".obsidian" / "workspace.md").write_text("x", encoding="utf-8")
            (root / ".claude" / "notes.md").write_text("x", encoding="utf-8")
            (root / ".trash" / "old.md").write_text("x", encoding="utf-8")
            (root / "Pasta" / ".oculta" / "a.md").write_text("x", encoding="utf-8")
            (root / "Pasta" / ".escondida.md").write_text("x", encoding="utf-8")
            (root / "Pasta" / "nota.md").write_text("# nota", encoding="utf-8")
            (root / "Pasta" / "imagem.png").write_bytes(b"png")
            (root / "Pasta" / "dados.json").write_text("{}", encoding="utf-8")
            self.assertEqual(names(mcp_notes.allowed_notes(root)), ["Pasta/nota.md"])

    def test_hidden_parts(self):
        for relative in (".obsidian/x.md", "a/.claude/x.md", ".x.md"):
            self.assertTrue(mcp_notes.hidden(relative), relative)
        for relative in ("98-Arquivo/x.md", "_inbox/x.md", "Base Científica/x.md"):
            self.assertFalse(mcp_notes.hidden(relative), relative)

    def test_symlink_out_of_the_vault_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            (root / "rules").mkdir()
            (root / "rules" / "a.md").write_text("# a", encoding="utf-8")
            (Path(outside) / "secret.md").write_text("fora", encoding="utf-8")
            try:
                (root / "rules" / "link.md").symlink_to(Path(outside) / "secret.md")
                (root / "linked-dir").symlink_to(Path(outside), target_is_directory=True)
            except OSError:
                self.skipTest("symlinks not available on this Windows setup")
            self.assertEqual(names(mcp_notes.allowed_notes(root)), ["rules/a.md"])
            note = mcp_notes.Note("rules/link.md", root / "rules" / "link.md")
            with self.assertRaises(PermissionError):
                mcp_notes.read_note(note, root=root)

    def test_symlink_into_a_hidden_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".obsidian").mkdir()
            (root / ".obsidian" / "conf.md").write_text("x", encoding="utf-8")
            (root / "rules").mkdir()
            try:
                (root / "rules" / "x.md").symlink_to(root / ".obsidian" / "conf.md")
            except OSError:
                self.skipTest("symlinks not available on this Windows setup")
            self.assertEqual(names(mcp_notes.allowed_notes(root)), [])
            with self.assertRaises(PermissionError):
                mcp_notes.read_note(mcp_notes.Note("rules/x.md", root / "rules" / "x.md"), root=root)

    def test_oversized_note_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big.md").write_text("x" * (mcp_notes.MAX_BYTES + 1), encoding="utf-8")
            (root / "small.md").write_text("x", encoding="utf-8")
            self.assertEqual(names(mcp_notes.allowed_notes(root)), ["small.md"])

    def test_missing_folder_serves_nothing(self):
        self.assertEqual(mcp_notes.allowed_notes(Path("/nao/existe")), [])

    def test_read_shows_when_the_note_was_updated(self):
        note = next(n for n in mcp_notes.allowed_notes(NOTES) if n.relative == "current-cycle.md")
        text = mcp_notes.read_note(note, root=NOTES)
        self.assertIn(f"last updated {note.updated}", text.splitlines()[0])
        self.assertIn("# Current cycle (fictional)", text)

    def test_routine_ids_are_hidden_in_any_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "98-Arquivo").mkdir()
            path = root / "98-Arquivo" / "ciclo antigo.md"
            path.write_text("---\nciclo_inicio: 2025-01-06\nrotina_A: f1c71c1a-0000-4000-8000-00000000000a\n---\n# Ciclo antigo\n",
                            encoding="utf-8", newline="")
            text = mcp_notes.read_note(mcp_notes.Note("98-Arquivo/ciclo antigo.md", path), root=root)
            self.assertNotIn("f1c71c1a", text)
            self.assertTrue(text.endswith("\n\n---\nciclo_inicio: 2025-01-06\nrotina_A: [hidden id]\n---\n"
                                          "# Ciclo antigo\n"))

    def test_area_comes_from_the_first_matching_folder(self):
        cases = {
            "98-Arquivo/Metodologia antiga/x.md": "archive",
            "archive/old-cycle.md": "archive",
            "_inbox-bots/x.md": "inbox",
            "00-Inbox/x.md": "inbox",
            "Logs e Aprendizados/x.md": "logs",
            "05-Base Científica/x.md": "science",
            "01-Metodologia/x.md": "methodology",
            "Fichas/A.md": "methodology",
            "rules/progression.md": "methodology",
            "notes://methodology/archive/old-cycle.md": "archive",
            "Cardio/x.md": None,
            "x.md": None,
        }
        for relative, expected in cases.items():
            self.assertEqual(mcp_notes.note_area(relative), expected, relative)

    def test_archive_and_inbox_never_take_a_role(self):
        for relative in ("98-Arquivo/restricoes antigas.md", "archive/ciclo atual.md",
                         "_inbox/teto de rpe.md", "98-Arquivo/Logs/ciclo atual.md"):
            self.assertIsNone(mcp_notes.note_role(relative), relative)

    def test_logs_keep_only_the_current_cycle_role(self):
        self.assertEqual(mcp_notes.note_role("Logs/current-cycle.md"), "current_cycle")
        self.assertEqual(mcp_notes.note_role("04-Logs e Aprendizados/00-Ciclo Atual.md"),
                         "current_cycle")
        self.assertIsNone(mcp_notes.note_role("Logs/restricoes revisadas.md"))
        self.assertIsNone(mcp_notes.note_role("Logs/teto de rpe.md"))
        self.assertEqual(mcp_notes.note_role("normas/restricoes ficticias.md"), "restrictions")
        self.assertEqual(mcp_notes.note_role("ciclo/ciclo atual ficticio.md"), "current_cycle")
        self.assertEqual(mcp_notes.note_role("pasta/ciclo-atual.md"), "current_cycle")


if __name__ == "__main__":
    unittest.main()
