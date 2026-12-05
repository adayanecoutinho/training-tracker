"""Servidor MCP em memória, com conexão falsa e as notas fictícias. Precisa do extra [mcp]."""

import asyncio
import json
import os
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
         "list_exercises"}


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
            if tool.name != "list_exercises":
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


if __name__ == "__main__":
    unittest.main()
