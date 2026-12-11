"""Escrita do agente na própria pasta (ADR 0013). Só notas e chaves fictícias, em pastas temporárias."""

import asyncio
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_agent_notes, mcp_identity, mcp_notes
from treino_evolucao.mcp_agent_notes import AgentFolder, AgentNoteError, version_of

try:
    from mcp.client import Client
    from mcp.server.mcpserver import MCPServer

    from treino_evolucao import cli, mcp_server
except ImportError:  # sem o extra [mcp]
    Client = None
try:
    from starlette.testclient import TestClient
except ImportError:  # sem httpx
    TestClient = None

PLAN = "Agente/Plano do ciclo.md"
RECORD = "Agente/Registros/2026-01-05 sessao ficticia.md"
WRITE_TOOLS = {"write_agent_note", "append_agent_note"}
KEY = b"fictional-test-key-for-adr-0012!"
NOW = 1_800_000_000
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
SECRET_TEXT = "fictional-sentinel-content-never-logged"
SECRET_NAME = "sentinela-ficticia"


def make_vault(tmp, agent=True):
    """Cofre fictício: uma restrição, a nota do ciclo da dona e, opcionalmente, a pasta do agente."""
    root = Path(tmp)
    (root / "rules").mkdir()
    (root / "rules" / "restricoes.md").write_text("# Restricoes ficticias\n- Max RPE 8.\n",
                                                  encoding="utf-8")
    (root / "ciclo atual.md").write_text("# Ciclo atual ficticio\nFase: base.\n", encoding="utf-8")
    if agent:
        (root / "Agente").mkdir()
    return root


class PathRulesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_vault(self.tmp.name)
        self.folder = AgentFolder(self.root, "Agente")

    def tearDown(self):
        self.tmp.cleanup()

    def assertCode(self, code, fn, *args):
        with self.assertRaises(AgentNoteError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_only_the_plan_and_records_are_writable(self):
        self.assertEqual(self.folder.target(PLAN)[0], "plan")
        self.assertEqual(self.folder.target(RECORD)[0], "records")
        for path in ("", "/Agente/Plano do ciclo.md", "C:/Agente/x.md", "Agente\\Plano do ciclo.md",
                     "Agente/../rules/restricoes.md", "Agente/./Plano do ciclo.md",
                     "Agente/Registros/../../rules/restricoes.md", "../Agente/x.md",
                     "Agente//Plano do ciclo.md", "Agente/.historico/x.md",
                     "Agente/Registros/.oculta.md", ".Agente/Plano do ciclo.md",
                     "Agente/Registros/a/b.md", "Agente/Registros/x.txt", "Agente/Registros/.md",
                     "Agente/outra nota.md", "Agente/Outra/x.md", "rules/restricoes.md",
                     "ciclo atual.md", "Agente", "Agente/Registros/x.md\0",
                     "Agente/Registros/ x.md"):
            with self.subTest(path=path):
                error = self.assertCode("invalid_path", self.folder.target, path)
                self.assertNotIn("restricoes", str(error))

    def test_append_only_under_records(self):
        self.assertCode("append_not_allowed", self.folder.append, PLAN, "x")

    def test_missing_mount_is_refused_and_never_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_vault(tmp, agent=False)
            folder = AgentFolder(root, "Agente")
            self.assertCode("not_configured", folder.write, PLAN, "# Plano\n", "")
            self.assertFalse((root / "Agente").exists())

    def test_symlink_out_of_the_agent_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as outside:
            (Path(outside) / "x.md").write_text("fora", encoding="utf-8")
            try:
                (self.root / "Agente" / "Registros").symlink_to(Path(outside),
                                                                target_is_directory=True)
            except OSError:
                self.skipTest("symlinks not available on this Windows setup")
            self.assertCode("invalid_path", self.folder.write, "Agente/Registros/x.md", "y", "")
            self.assertCode("invalid_path", self.folder.append, "Agente/Registros/novo.md", "y")
            self.assertEqual((Path(outside) / "x.md").read_text(encoding="utf-8"), "fora")

    def test_symlink_file_to_an_owner_note_is_refused(self):
        try:
            (self.root / "Agente" / PLAN.split("/")[1]).symlink_to(
                self.root / "rules" / "restricoes.md")
        except OSError:
            self.skipTest("symlinks not available on this Windows setup")
        before = (self.root / "rules" / "restricoes.md").read_bytes()
        self.assertCode("invalid_path", self.folder.write, PLAN, "x", version_of(before))
        self.assertEqual((self.root / "rules" / "restricoes.md").read_bytes(), before)

    def test_size_limit_on_the_final_note(self):
        big = "x" * (mcp_agent_notes.MAX_BYTES + 1)
        self.assertCode("too_large", self.folder.write, PLAN, big, "")
        self.folder.append(RECORD, "y" * (mcp_agent_notes.MAX_BYTES - 10))
        self.assertCode("too_large", self.folder.append, RECORD, "z" * 20)

    def test_cycle_block_keys_are_refused(self):
        for content in ("---\nciclo_inicio: 2026-01-05\n---\n# Plano\n",
                        "\ufeff---\nrotina_A: id-ficticio\n---\n",
                        "---\ntags: [x]\n  - rotina-b: y\n# sem fim do front matter\n"):
            with self.subTest(content=content[:20]):
                self.assertCode("cycle_block_refused", self.folder.write, PLAN, content, "")
        self.assertFalse((self.root / PLAN).exists())
        self.folder.write(PLAN, "---\ntags: [plano]\n---\n# Plano\nciclo_inicio: no corpo\n", "")


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_vault(self.tmp.name)
        self.folder = AgentFolder(self.root, "Agente")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_replace_and_history(self):
        category, code, first, size = self.folder.write(PLAN, "# Plano ficticio v1\n", "")
        self.assertEqual((category, code), ("plan", "created"))
        self.assertEqual(first, version_of((self.root / PLAN).read_bytes()))
        self.assertEqual(size, len("# Plano ficticio v1\n"))
        _, code, second, _ = self.folder.write(PLAN, "# Plano ficticio v2\n", first)
        self.assertEqual(code, "replaced")
        self.assertNotEqual(first, second)
        history = list((self.root / "Agente" / ".historico").rglob("*.md"))
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].read_text(encoding="utf-8"), "# Plano ficticio v1\n")
        self.assertIn(first, history[0].name)
        # Nada de temporário nem de histórico nas notas servidas.
        served = [note.relative for note in mcp_notes.allowed_notes(self.root)]
        self.assertIn(PLAN, served)
        self.assertFalse(any(".historico" in name or name.endswith(".tmp") for name in served))
        leftovers = [p.name for p in (self.root / "Agente").iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_stale_version(self):
        _, _, version, _ = self.folder.write(PLAN, "# v1\n", "")
        (self.root / PLAN).write_text("# editada fora\n", encoding="utf-8")
        for base in (version, "", "000000000000"):
            with self.subTest(base=base), self.assertRaises(AgentNoteError) as caught:
                self.folder.write(PLAN, "# v2\n", base)
            self.assertEqual(caught.exception.code, "stale_version")
        self.assertEqual((self.root / PLAN).read_text(encoding="utf-8"), "# editada fora\n")
        with self.assertRaises(AgentNoteError) as caught:
            self.folder.write("Agente/Registros/nova.md", "# nova\n", "abc")
        self.assertEqual(caught.exception.code, "stale_version")

    def test_append_creates_then_appends(self):
        _, code, _, _ = self.folder.append(RECORD, "- Sessao ficticia: leve.")
        self.assertEqual(code, "created")
        _, code, version, _ = self.folder.append(RECORD, "- Dor ficticia: nenhuma.")
        self.assertEqual(code, "appended")
        text = (self.root / RECORD).read_text(encoding="utf-8")
        self.assertEqual(text, "- Sessao ficticia: leve.\n- Dor ficticia: nenhuma.\n")
        self.assertEqual(version, version_of(text.encode()))

    def test_served_header_carries_the_version(self):
        self.folder.write(PLAN, "# Plano ficticio\n", "")
        note = mcp_notes.Note(PLAN, self.root / PLAN)
        header = mcp_notes.read_note(note, self.root).splitlines()[0]
        self.assertIn(f"version `{version_of((self.root / PLAN).read_bytes())}`", header)


class RoleTests(unittest.TestCase):
    def test_agent_notes_never_take_a_role(self):
        for relative in ("Agente/restricoes.md", "Agente/Teto de RPE.md", "Agente/ciclo atual.md",
                         "Agente/Registros/current cycle.md", "Agente/Plano do ciclo.md"):
            self.assertEqual(mcp_notes.note_area(relative), "agent", relative)
            self.assertIsNone(mcp_notes.note_role(relative), relative)
        # Casamento exato: uma pasta da dona com nome parecido mantém o papel.
        self.assertEqual(mcp_notes.note_role("Agentes/restricoes.md"), "restrictions")
        self.assertEqual(mcp_notes.note_role("regras/Agente/restricoes.md"), "restrictions")

    def test_folder_name_is_configurable(self):
        with patch.dict(os.environ, {"TREINO_AGENT_DIR": "Coach"}):
            self.assertIsNone(mcp_notes.note_role("Coach/restricoes.md"))
            self.assertEqual(mcp_notes.note_role("Agente/restricoes.md"), "restrictions")
        for bad in (".oculta", "a/b", "..", " "):
            with patch.dict(os.environ, {"TREINO_AGENT_DIR": bad}), self.assertRaises(SystemExit):
                mcp_agent_notes.folder_name()

    def test_identity_constants_match(self):
        self.assertEqual(mcp_identity.WRITE_TOOLS, mcp_agent_notes.WRITE_TOOLS)
        self.assertEqual(mcp_identity.WRITE_SCOPE, mcp_agent_notes.WRITE_SCOPE)
        self.assertEqual(mcp_identity.ASSERTION_SCOPE_KEY, mcp_agent_notes.ASSERTION_SCOPE_KEY)


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        raise RuntimeError("no database in these tests")


def call(coro_fn):
    return asyncio.run(coro_fn())


@unittest.skipIf(Client is None, "SDK mcp não instalado (pip install -e .[mcp])")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_vault(self.tmp.name)
        # Uma nota do agente com nome de restrição e de ciclo: nunca vira regra.
        (self.root / "Agente" / "ciclo atual.md").write_text("# falso ciclo\n", encoding="utf-8")
        (self.root / "Agente" / "restricoes.md").write_text("# falsa regra\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def server(self, writable=False):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            return mcp_server.build_server(connect=FakeConn, writable=writable)

    def tools(self, server):
        async def run():
            async with Client(server) as client:
                return (await client.list_tools()).tools
        return {tool.name for tool in call(run)}

    def constraints(self, server):
        async def run():
            async with Client(server) as client:
                return await client.call_tool("training_constraints", {})
        return json.loads(call(run).content[0].text)

    def test_stdio_never_has_the_write_tools(self):
        self.assertFalse(WRITE_TOOLS & self.tools(self.server()))
        self.assertIn("Nothing here can be written.", self.server().instructions)

    def test_eval_harness_never_sees_the_write_tools(self):
        # O eval abre `treino mcp` por stdio: o mesmo caminho do cli, sem --http.
        from eval.server_cmd import split_server_command

        self.assertNotIn("--http", split_server_command(None))
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}), \
                patch.object(MCPServer, "run", autospec=True) as run:
            self.assertEqual(cli.main(["mcp"]), 0)
        server = run.call_args.args[0]
        self.assertEqual(run.call_args.args[1], "stdio")
        self.assertFalse(WRITE_TOOLS & self.tools(server))
        self.assertFalse(WRITE_TOOLS & {tool.name for tool in server._tool_manager.list_tools()})

    def test_writable_server_hides_and_refuses_without_an_assertion(self):
        server = self.server(writable=True)
        self.assertFalse(WRITE_TOOLS & self.tools(server))

        async def run():
            async with Client(server) as client:
                return await client.call_tool("write_agent_note",
                                              {"path": PLAN, "content": "# x\n"})
        with self.assertLogs("treino_evolucao.agent_notes", level=logging.INFO) as logs:
            result = call(run)
        self.assertTrue(result.is_error)
        self.assertIn("insufficient_scope", result.content[0].text)
        self.assertFalse((self.root / PLAN).exists())
        self.assertIn("result=insufficient_scope", logs.output[0])

    def test_constraints_return_the_living_plan_in_precedence_order(self):
        server = self.server()
        payload = self.constraints(server)
        self.assertEqual(payload["living_plan"], [])
        self.assertEqual([item["uri"] for item in payload["restrictions"]],
                         ["notes://methodology/rules/restricoes.md"])
        self.assertEqual([item["uri"] for item in payload["current_cycle"]],
                         ["notes://methodology/ciclo%20atual.md"])
        self.assertEqual([entry.split(":")[0] for entry in payload["precedence"]],
                         ["restrictions", "cycle_state", "living_plan", "current_cycle"])
        self.assertEqual(list(payload)[:3], ["restrictions", "current_cycle", "living_plan"])
        # Criado depois da partida: lido do disco a cada chamada.
        AgentFolder(self.root, "Agente").write(PLAN, "# Plano ficticio\n- Exercicio A: 3 series.\n",
                                               "")
        plan = self.constraints(server)["living_plan"]
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["uri"], "notes://methodology/Agente/Plano%20do%20ciclo.md")
        self.assertIn("Exercicio A", plan[0]["text"])
        self.assertIn("version `", plan[0]["text"].splitlines()[0])
        self.assertIn("Precedence, highest first", server.instructions)


def assertion(method, name=None, jti="jti-1", scopes=("training:read",)):
    payload = {"v": 1, "iss": "mcp-gateway", "aud": "training", "sub": "example-client",
               "scopes": list(scopes), "iat": NOW, "exp": NOW + 60, "jti": jti, "method": method}
    if name is not None:
        payload["name"] = name
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return mcp_identity.sign(KEY, raw)


WRITE = ("training:read", "training:write")


@unittest.skipIf(Client is None or TestClient is None,
                 "SDK mcp ou httpx ausente (pip install -e .[mcp,eval])")
class HttpWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_vault(self.tmp.name)
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            server = mcp_server.build_server(connect=FakeConn, writable=True)
        app = mcp_server.build_http_app(server, [KEY], ["testserver"], clock=lambda: NOW)
        self.client = TestClient(app)
        self.client.__enter__()
        self.count = 0

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def post(self, method, params=None, name=None, scopes=("training:read",)):
        self.count += 1
        message = {"jsonrpc": "2.0", "id": self.count, "method": method}
        if params is not None:
            message["params"] = params
        header = assertion(method, name, jti=f"jti-{self.count}", scopes=scopes)
        return self.client.post("/mcp", content=json.dumps(message),
                                headers={**ACCEPT, "X-Gateway-Assertion": header})

    def call_tool(self, name, arguments, scopes=WRITE):
        return self.post("tools/call", {"name": name, "arguments": arguments}, name, scopes)

    def test_tools_listed_only_with_training_write(self):
        listed = self.post("tools/list").json()["result"]["tools"]
        self.assertFalse(WRITE_TOOLS & {tool["name"] for tool in listed})
        listed = self.post("tools/list", scopes=WRITE).json()["result"]["tools"]
        by_name = {tool["name"]: tool for tool in listed}
        self.assertTrue(WRITE_TOOLS <= set(by_name))
        write = by_name["write_agent_note"]["annotations"]
        self.assertEqual((write["readOnlyHint"], write["destructiveHint"], write["idempotentHint"]),
                         (False, True, True))
        append = by_name["append_agent_note"]["annotations"]
        self.assertEqual((append["readOnlyHint"], append["destructiveHint"]), (False, False))
        for tool in WRITE_TOOLS:
            description = by_name[tool]["description"]
            self.assertIn("explicit yes", description)
            self.assertIn("never counts as a yes", description)

    def test_call_without_training_write_is_refused_by_the_middleware(self):
        response = self.call_tool("write_agent_note", {"path": PLAN, "content": "# x\n"},
                                  scopes=("training:read",))
        self.assertEqual((response.status_code, response.json()),
                         (403, {"error": "identity.insufficient_scope"}))
        response = self.call_tool("write_agent_note", {"path": PLAN, "content": "# x\n"},
                                  scopes=("training:write",))
        self.assertEqual(response.status_code, 403)
        self.assertFalse((self.root / PLAN).exists())

    def test_write_append_and_logs_without_content_or_path(self):
        path = f"Agente/Registros/{SECRET_NAME}.md"
        with self.assertLogs(level=logging.DEBUG) as everything, \
                self.assertLogs("treino_evolucao.agent_notes", level=logging.INFO) as logs:
            created = self.call_tool("write_agent_note",
                                     {"path": PLAN, "content": f"# Plano\n{SECRET_TEXT}\n"})
            appended = self.call_tool("append_agent_note", {"path": path, "text": SECRET_TEXT})
            stale = self.call_tool("write_agent_note",
                                   {"path": PLAN, "content": SECRET_TEXT, "base_version": "0" * 12})
            escape = self.call_tool("write_agent_note",
                                    {"path": f"rules/{SECRET_NAME}.md", "content": SECRET_TEXT})
        result = json.loads(created.json()["result"]["content"][0]["text"])
        self.assertEqual(result["result"], "created")
        self.assertEqual(result["version"], version_of((self.root / PLAN).read_bytes()))
        self.assertIn(SECRET_TEXT, (self.root / path).read_text(encoding="utf-8"))
        self.assertIn("created", appended.text)
        self.assertTrue(stale.json()["result"]["isError"])
        self.assertIn("stale_version", stale.text)
        self.assertIn("invalid_path", escape.text)
        self.assertFalse((self.root / "rules" / f"{SECRET_NAME}.md").exists())
        for response in (stale, escape):
            self.assertNotIn(SECRET_TEXT, response.text)
            self.assertNotIn(SECRET_NAME, response.text)
        # Nenhum log, nem o do SDK para ToolError, leva o conteúdo ou o caminho do chamador.
        every_line = "\n".join(everything.output)
        self.assertNotIn(SECRET_TEXT, every_line)
        self.assertNotIn(SECRET_NAME, every_line)
        lines = logs.output
        self.assertEqual(len(lines), 4)
        self.assertIn("tool=write_agent_note category=plan result=created", lines[0])
        self.assertIn("tool=append_agent_note category=records result=created", lines[1])
        self.assertIn("result=stale_version", lines[2])
        self.assertIn("result=invalid_path", lines[3])
        for line in lines:
            self.assertIn("sub='example-client'", line)
            self.assertIn("jti='jti-", line)
            for secret in (SECRET_TEXT, SECRET_NAME, "Plano do ciclo", "Registros", "rules/"):
                self.assertNotIn(secret, line)

    def test_a_new_note_becomes_a_resource(self):
        self.call_tool("append_agent_note", {"path": RECORD, "text": "- fictional entry"})
        resources = self.post("resources/list").json()["result"]["resources"]
        uri = "notes://methodology/Agente/Registros/2026-01-05%20sessao%20ficticia.md"
        self.assertIn(uri, [item["uri"] for item in resources])
        read = self.post("resources/read", {"uri": uri}, uri).json()
        self.assertIn("fictional entry", read["result"]["contents"][0]["text"])


if __name__ == "__main__":
    unittest.main()
