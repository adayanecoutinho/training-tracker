"""Servidor MCP em memória, com conexão falsa e as notas fictícias. Precisa do extra [mcp]."""

import asyncio
import json
import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

try:
    from mcp.client import Client

    from treino_evolucao import mcp_notes, mcp_server
except ImportError:  # pacote instalado sem o extra [mcp]
    Client = None

NOTES = Path(__file__).resolve().parents[1] / "examples" / "notes"
TOOLS = {"session_summary", "weekly_volume_by_muscle", "exercise_progression", "weekly_cardio",
         "list_exercises", "training_constraints", "cycle_state"}


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        class Result:
            def fetchall(self):
                if "GROUP BY canonical_name" in sql:
                    return [("Agachamento livre", 3, date(2026, 1, 6), date(2026, 3, 2))]
                return [(date(2026, 3, 2), "hevy", Decimal("61.5"), 18, Decimal("5400"), Decimal("7.8"))]

            def fetchone(self):
                return (date(2026, 3, 2),)

        return Result()


def call(coro_fn):
    return asyncio.run(coro_fn())


@unittest.skipIf(Client is None, "SDK mcp não instalado (pip install -e .[mcp])")
class McpServerTests(unittest.TestCase):
    def server(self, connect=FakeConn):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES), "TREINO_NOTES_ALLOW": ""}):
            return mcp_server.build_server(connect=connect)

    def test_tools_are_read_only_and_describe_their_data(self):
        async def run():
            async with Client(self.server()) as client:
                return (await client.list_tools()).tools
        tools = call(run)
        self.assertEqual({tool.name for tool in tools}, TOOLS)
        for tool in tools:
            self.assertTrue(tool.annotations.read_only_hint, tool.name)
            self.assertFalse(tool.annotations.destructive_hint, tool.name)
            if tool.name not in ("list_exercises", "training_constraints"):
                for word in ("Reads `v_", "Source:", "Units:", "data_through"):
                    self.assertIn(word, tool.description, tool.name)
        self.assertFalse([t for t in tools if "health" in t.name or "profile" in t.name])

    def test_no_prompt_and_no_persona(self):
        async def run():
            async with Client(self.server()) as client:
                return (await client.list_prompts()).prompts, client.instructions
        prompts, instructions = call(run)
        self.assertEqual(prompts, [])
        self.assertNotIn("coach", (instructions or "").lower())

    def test_tool_result_has_only_numbers_dates_names_and_states(self):
        async def run():
            async with Client(self.server()) as client:
                return await client.call_tool("session_summary", {"since": "2026-01-01"})
        result = call(run)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["view"], "v_session_summary")
        self.assertEqual(payload["data_through"], "2026-03-02")
        row = payload["rows"][0]
        self.assertEqual(set(row), {"date", "source", "duration_minutes", "effective_sets",
                                    "tonnage_kg", "avg_rpe"})
        self.assertEqual(row["tonnage_kg"], 5400.0)

    def test_errors_never_echo_urls_or_arguments(self):
        def broken():
            raise RuntimeError("postgresql://usuario:senha-secreta@host/db")

        async def run():
            async with Client(self.server(connect=broken)) as client:
                return [await client.call_tool("weekly_cardio", {"weeks": 4}),
                        await client.call_tool("weekly_cardio", {"since": "termo-secreto"})]
        for result in call(run):
            self.assertTrue(result.is_error)
            text = result.content[0].text
            self.assertNotIn("senha-secreta", text)
            self.assertNotIn("termo-secreto", text)

    def test_resources_are_the_allowed_notes_with_update_time(self):
        async def run():
            async with Client(self.server()) as client:
                listed = (await client.list_resources()).resources
                first = await client.read_resource(listed[0].uri)
                return listed, first.contents[0].text
        listed, text = call(run)
        expected = [note.relative for note in mcp_notes.allowed_notes(NOTES, mcp_notes.DEFAULT_ALLOW)]
        self.assertEqual([r.name for r in listed], expected)
        for resource in listed:
            self.assertIn("Updated ", resource.description)
            for folder in ("archive", "inbox", "logs", "health"):
                self.assertNotIn(folder, str(resource.uri))
        self.assertIn("last updated", text.splitlines()[0])


    def test_instructions_fix_key_phrases(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES), "TREINO_NOTES_ALLOW": ""}):
            server = mcp_server.build_server(connect=FakeConn)
        instructions = (server.instructions or "").lower()
        for phrase in (
            "source view and unit exactly",
            "canonical exercise",
            "read and cite the relevant methodology note",
            "read the restrictions and current-cycle notes",
            "workout titles, session notes and archived cycles are unavailable",
        ):
            self.assertIn(phrase, instructions)

    def test_tool_descriptions_carry_data_facts(self):
        async def run():
            async with Client(self.server()) as client:
                return (await client.list_tools()).tools
        tools = call(run)
        by_name = {tool.name: tool.description for tool in tools}
        self.assertIn("moving time", by_name["weekly_cardio"])
        self.assertIn("canonical_name", by_name["exercise_progression"])
        self.assertIn("verbatim", by_name["list_exercises"])

    def test_note_description_role_tokens(self):
        import tempfile
        from pathlib import Path

        cases = [
            ("restricoes-treino.md", "Operational restrictions: read before prescribing."),
            ("Restricoes do treino.md", "Operational restrictions: read before prescribing."),
            ("Restrições do treino.md", "Operational restrictions: read before prescribing."),
            ("restriction-notes.md", "Operational restrictions: read before prescribing."),
            ("ciclo atual - hipertrofia.md", "Current cycle: read before planning."),
            ("ciclo-atual-bloco.md", "Current cycle: read before planning."),
            ("current-cycle.md", "Current cycle: read before planning."),
            ("current cycle.md", "Current cycle: read before planning."),
            ("progressao.md", None),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes = []
            for relative, _expected in cases:
                path = root / relative
                path.write_text("# nota ficticia", encoding="utf-8")
                notes.append(mcp_notes.Note(relative, path))
            with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(root), "TREINO_NOTES_ALLOW": ""}):
                server = mcp_server.build_server(connect=FakeConn, notes=notes)
            async def run():
                async with Client(server) as client:
                    return (await client.list_resources()).resources
            resources = call(run)
            descriptions = {resource.name: resource.description for resource in resources}
            for relative, expected in cases:
                description = descriptions[relative]
                self.assertIn("Archive, inbox, logs and health notes are not served.", description)
                if expected is None:
                    self.assertNotIn("Operational restrictions: read before prescribing.", description)
                    self.assertNotIn("Current cycle: read before planning.", description)
                else:
                    self.assertIn(expected, description)

    def test_training_constraints_returns_only_restriction_and_cycle_roles(self):
        async def run():
            async with Client(self.server()) as client:
                return await client.call_tool("training_constraints", {})
        result = call(run)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertEqual(set(payload), {"restrictions", "current_cycle", "cycle_state", "source"})
        # A nota fictícia não tem bloco: o estado diz que não está configurado e não abre o banco.
        self.assertEqual(payload["cycle_state"]["state"]["status"], "not_configured")
        self.assertEqual(payload["source"], "methodology notes, read-only")
        restriction_text = " ".join(item["text"] for item in payload["restrictions"])
        cycle_text = " ".join(item["text"] for item in payload["current_cycle"])
        self.assertIn("No overhead axial loading", restriction_text)
        self.assertIn("Max RPE 8", restriction_text)
        self.assertIn("hypertrophy", cycle_text)
        for item in payload["restrictions"] + payload["current_cycle"]:
            self.assertIn("uri", item)
            self.assertIn("updated", item)
            self.assertIn("text", item)

    def test_training_constraints_does_not_expose_blocked_notes(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "rules").mkdir()
            (root / "health").mkdir()
            (root / "rules" / "operational-restrictions.md").write_text("# Operational restrictions (fictional)\n- No overhead axial loading.", encoding="utf-8")
            (root / "current-cycle.md").write_text("# Current cycle (fictional)\n- Block: hypertrophy.", encoding="utf-8")
            (root / "health" / "restricoes.md").write_text("# Secret health restriction", encoding="utf-8")
            with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(root), "TREINO_NOTES_ALLOW": "**/*.md"}):
                server = mcp_server.build_server(connect=FakeConn)
                async def run():
                    async with Client(server) as client:
                        return await client.call_tool("training_constraints", {})
                result = call(run)
        payload = json.loads(result.content[0].text)
        joined = " ".join(item["text"] for item in payload["restrictions"] + payload["current_cycle"])
        self.assertNotIn("Secret health", joined)
        self.assertIn("No overhead axial loading", joined)

    def test_instructions_contain_fictional_constraints_and_respect_limit(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES), "TREINO_NOTES_ALLOW": ""}):
            server = mcp_server.build_server(connect=FakeConn)
        instructions = server.instructions or ""
        self.assertIn("No overhead axial loading", instructions)
        self.assertIn("Max RPE 8", instructions)
        self.assertIn("hypertrophy", instructions)
        self.assertLessEqual(len(instructions), len(mcp_server.INSTRUCTIONS) + mcp_server.INSTRUCTIONS_CONSTRAINTS_LIMIT + len(mcp_server.CONSTRAINTS_TRUNCATION_MARKER))

    def test_note_role_distinguishes_cycle_names(self):
        self.assertIsNone(mcp_server.note_role("Regras/Ciclo hormonal.md"))
        self.assertIsNone(mcp_server.note_role("Regras/Ciclo de sono.md"))
        self.assertEqual(mcp_server.note_role("cycles/ciclo-atual-bloco.md"), "current_cycle")
        self.assertEqual(mcp_server.note_role("current-cycle.md"), "current_cycle")
        self.assertEqual(mcp_server.note_role("rules/rpe-teto-geral.md"), "restrictions")

    def test_normalized_note_path_handles_backslash(self):
        self.assertEqual(mcp_server.note_role("rules\\restricoes.md"), "restrictions")

    def test_truncation_keeps_restrictions_and_names_tool(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "rules").mkdir()
            (root / "rules" / "operational-restrictions.md").write_text(
                "# Operational restrictions (fictional)\n- No overhead axial loading.\n- Max RPE 8.",
                encoding="utf-8",
            )
            (root / "current-cycle.md").write_text(
                "# Current cycle (fictional)\n" + ("x" * 5000),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(root), "TREINO_NOTES_ALLOW": ""}):
                original_limit = mcp_server.INSTRUCTIONS_CONSTRAINTS_LIMIT
                mcp_server.INSTRUCTIONS_CONSTRAINTS_LIMIT = 500
                try:
                    server = mcp_server.build_server(connect=FakeConn)
                finally:
                    mcp_server.INSTRUCTIONS_CONSTRAINTS_LIMIT = original_limit
        instructions = server.instructions or ""
        self.assertIn("No overhead axial loading", instructions)
        self.assertIn("Max RPE 8", instructions)
        self.assertIn("training_constraints", instructions)
        self.assertIn(mcp_server.CONSTRAINTS_TRUNCATION_MARKER, instructions)

    def test_instructions_remain_valid_without_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(Path(tmp) / "missing"), "TREINO_NOTES_ALLOW": ""}):
                server = mcp_server.build_server(connect=FakeConn)
        instructions = server.instructions or ""
        self.assertIn("Nothing here can be written.", instructions)
        self.assertNotIn("...[truncated]", instructions)

    def test_resource_descriptions_highlight_role_and_unserved(self):
        async def run():
            async with Client(self.server()) as client:
                return (await client.list_resources()).resources
        resources = call(run)
        descriptions = {resource.name: resource.description for resource in resources}
        for description in descriptions.values():
            self.assertIn("Archive, inbox, logs and health notes are not served.", description)
        self.assertIn(
            "Operational restrictions: read before prescribing.",
            descriptions["rules/operational-restrictions.md"],
        )
        self.assertIn(
            "Current cycle: read before planning.",
            descriptions["current-cycle.md"],
        )

    def test_instructions_require_training_constraints_first(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES), "TREINO_NOTES_ALLOW": ""}):
            server = mcp_server.build_server(connect=FakeConn)
        instructions = server.instructions or ""
        self.assertIn("Before prescribing, planning or adapting a session, call training_constraints first", instructions)
        self.assertIn("even if restriction text appears below", instructions)
        self.assertIn("Snapshot of the operational restrictions", instructions)
        self.assertIn("not a substitute for calling training_constraints", instructions)

    def test_tool_descriptions_require_training_constraints_for_planning(self):
        async def run():
            async with Client(self.server()) as client:
                return (await client.list_tools()).tools
        tools = call(run)
        by_name = {tool.name: tool.description for tool in tools}
        for name in ("session_summary", "exercise_progression"):
            self.assertIn("call training_constraints first", by_name[name])
            self.assertIn("it comes before this tool", by_name[name])
        self.assertIn("Mandatory first step before any prescription, plan, or change of load or RPE", by_name["training_constraints"])
        self.assertIn("even if restriction or cycle text appears in the server instructions", by_name["training_constraints"])

if __name__ == "__main__":
    unittest.main()
