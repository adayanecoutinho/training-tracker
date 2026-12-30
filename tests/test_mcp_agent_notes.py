"""Escrita do agente na própria pasta (ADR 0013). Só notas e chaves fictícias, em pastas temporárias.

A escrita só existe no Linux (descritores sem seguir link e flock): os testes que
escrevem rodam no CI e no WSL e são pulados no Windows. Regras de caminho, front
matter, papéis e erros normalizados rodam em toda plataforma.
"""

import asyncio
import io
import json
import logging
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_agent_notes, mcp_identity, mcp_notes
from treino_evolucao.mcp_agent_notes import AgentFolder, AgentNoteError, check_content, version_of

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

LINUX = mcp_agent_notes.SUPPORTED
LINUX_ONLY = "write mode needs Linux (O_NOFOLLOW, dir_fd, flock)"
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


def symlink(link, target, directory=False):
    try:
        Path(link).symlink_to(target, target_is_directory=directory)
    except OSError:
        raise unittest.SkipTest("symlinks not available on this Windows setup") from None


class Case(unittest.TestCase):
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


class PathRulesTests(Case):
    def test_only_the_plan_and_records_are_writable(self):
        self.assertEqual(self.folder.parse(PLAN)[0], "plan")
        self.assertEqual(self.folder.parse(RECORD)[0], "records")
        for path in ("", "/Agente/Plano do ciclo.md", "C:/Agente/x.md", "Agente\\Plano do ciclo.md",
                     "Agente/../rules/restricoes.md", "Agente/./Plano do ciclo.md",
                     "Agente/Registros/../../rules/restricoes.md", "../Agente/x.md",
                     "Agente//Plano do ciclo.md", "Agente/.historico/x.md",
                     "Agente/Registros/.oculta.md", ".Agente/Plano do ciclo.md",
                     "Agente/Registros/a/b.md", "Agente/Registros/x.txt", "Agente/Registros/.md",
                     "Agente/outra nota.md", "Agente/Outra/x.md", "rules/restricoes.md",
                     "ciclo atual.md", "Agente", "Agente/Registros/x.md\0",
                     "Agente/Registros/ x.md", "agente/Plano do ciclo.md"):
            with self.subTest(path=path):
                error = self.assertCode("invalid_path", self.folder.parse, path)
                self.assertNotIn("restricoes", str(error))

    def test_append_only_under_records(self):
        self.assertCode("append_not_allowed", self.folder.parse, PLAN, True)

    def test_unsupported_platform_never_writes(self):
        with patch.object(mcp_agent_notes, "SUPPORTED", False):
            self.assertCode("unsupported_platform", self.folder.write, PLAN, "# x\n", "")
            self.assertCode("unsupported_platform", self.folder.append, RECORD, "x")
        self.assertFalse((self.root / PLAN).exists())


class HiddenIdMarkTests(Case):
    """A marca de um id escondido não vira conteúdo, em qualquer plataforma (ADR 0013)."""

    def test_mark_is_refused_with_a_fixed_text_and_nothing_is_created(self):
        for fn, args in ((self.folder.write, (PLAN, f"# {SECRET_TEXT}\nFicha A: [hidden id]\n", "")),
                         (self.folder.write, (RECORD, "[hidden id]", "")),
                         (self.folder.append, (RECORD, f"- {SECRET_TEXT} [hidden id]\n"))):
            with self.subTest(fn.__name__, path=args[0]):
                error = self.assertCode("hidden_id_refused", fn, *args)
                self.assertNotIn(SECRET_TEXT, str(error))
                for phrase in ("read from the Hevy routines", "tell the owner that the id will leave"):
                    self.assertIn(phrase, str(error))
        self.assertEqual(list((self.root / "Agente").iterdir()), [])


class ContentTests(unittest.TestCase):
    def assertRefused(self, code, text):
        with self.assertRaises(AgentNoteError) as caught:
            check_content(text.encode("utf-8"))
        self.assertEqual(caught.exception.code, code, text)

    def test_size_limit(self):
        self.assertRefused("too_large", "x" * (mcp_agent_notes.MAX_BYTES + 1))

    def test_cycle_block_keys_are_refused(self):
        for text in ("---\nciclo_inicio: 2026-01-05\n---\n# Plano\n",
                     "\ufeff---\nrotina_A: f1c71c1a-0000-4000-8000-00000000000a\n---\n",
                     "---\ntags: [x]\n  - rotina-b: y\n# sem fim do front matter\n",
                     '---\n"ciclo_semanas": 6\n---\n'):
            self.assertRefused("cycle_block_refused", text)

    def test_only_a_plain_block_mapping_is_accepted(self):
        for text in ("---\n{ciclo: x}\n---\n", "---\nmeta: {ciclo_inicio: 2026-01-05}\n---\n",
                     "---\nbase: &a x\n---\n", "---\ncopia: *a\n---\n",
                     "---\ntexto: !!str x\n---\n", "---\nbloco: |\n  linha\n---\n",
                     "---\nlista: [a, {b: c}]\n---\n", "---\n- solto\n---\n",
                     "---\n  indentada: x\n---\n", "---\n%YAML 1.2\n---\n",
                     "---\na: 1\n...\n---\n", "---\na: 1\n---\n---\nb: 2\n---\n",
                     "---\n? chave\n: valor\n---\n", "--- \na: 1\n---\n",
                     "---\na: 1\n# sem fim\n",
                     "---\nlista:\n  - meta: {rotina_a: f1c71c1a-0000-4000-8000-00000000000a}\n---\n",
                     "---\nlista:\n  - nome: x\n---\n", "---\nlista:\n  - aninhado:\n---\n"):
            self.assertRefused("front_matter_refused", text)
        for text in ("# Sem front matter\n", "---\ntags: [plano, agente]\n---\n# Plano\n",
                     "---\naliases:\n  - Plano\n- outro\n---\n",
                     "---\ndescription: plano: exercicios e volume\nquoted: '{nao e mapa}'\n---\n",
                     "---\n# comentario\natualizado: 2026-01-05\n---\nciclo_inicio: no corpo\n",
                     "---\naliases:\n  - 'texto: com dois-pontos'\n  - http://exemplo\n---\n"):
            check_content(text.encode("utf-8"))


@unittest.skipUnless(LINUX, LINUX_ONLY)
class LinuxWriteTests(Case):
    def files(self):
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in (self.root / "Agente").rglob("*") if path.is_file()}

    def test_rewriting_the_plan_with_the_mark_changes_nothing(self):
        routine_id = "f1c71c1a-0000-4000-8000-00000000000a"
        _, _, first, _ = self.folder.write(PLAN, "# Plano ficticio v1\n", "")
        _, _, version, _ = self.folder.write(PLAN, f"# Plano ficticio v2\nFicha A: {routine_id}\n", first)
        served = mcp_notes.read_note(mcp_notes.Note(PLAN, self.root / PLAN),
                                     self.root).split("\n\n", 1)[1]
        self.assertEqual(served, "# Plano ficticio v2\nFicha A: [hidden id]\n")
        before = self.files()
        self.assertCode("hidden_id_refused", self.folder.write, PLAN,
                        served.replace("v2", "v3"), version)
        self.assertEqual(self.files(), before)
        self.assertEqual(version_of((self.root / PLAN).read_bytes()), version)
        # Com o id de volta, ou sem a marca, a escrita segue.
        _, code, version, _ = self.folder.write(PLAN, f"# v3\nFicha A: {routine_id}\n", version)
        self.assertEqual(code, "replaced")
        self.assertEqual(self.folder.write(PLAN, "# v4\n", version)[1], "replaced")

    def test_append_checks_only_the_new_text(self):
        path = self.root / RECORD
        path.parent.mkdir()
        path.write_bytes(b"- antigo: [hidden id]\n")
        before = self.files()
        self.assertCode("hidden_id_refused", self.folder.append, RECORD, "- novo: [hidden id]")
        self.assertEqual(path.read_bytes(), before[RECORD])
        self.assertEqual(self.folder.append(RECORD, "- Sessao ficticia.")[1], "appended")
        self.assertEqual(path.read_bytes(), b"- antigo: [hidden id]\n- Sessao ficticia.\n")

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
        served = [note.relative for note in mcp_notes.allowed_notes(self.root)]
        self.assertIn(PLAN, served)
        self.assertFalse(any(".historico" in name or name.endswith(".tmp") for name in served))
        leftovers = [p.name for p in (self.root / "Agente").iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertTrue((self.root / "Agente" / ".historico" / ".lock").is_file())

    def test_stale_version(self):
        _, _, version, _ = self.folder.write(PLAN, "# v1\n", "")
        (self.root / PLAN).write_text("# editada fora\n", encoding="utf-8")
        for base in (version, "", "000000000000"):
            with self.subTest(base=base):
                self.assertCode("stale_version", self.folder.write, PLAN, "# v2\n", base)
        self.assertEqual((self.root / PLAN).read_text(encoding="utf-8"), "# editada fora\n")
        self.assertCode("stale_version", self.folder.write, "Agente/Registros/nova.md", "#\n", "a")
        self.assertFalse((self.root / "Agente" / "Registros").exists())

    def test_append_creates_then_appends(self):
        _, code, _, _ = self.folder.append(RECORD, "- Sessao ficticia: leve.")
        self.assertEqual(code, "created")
        _, code, version, _ = self.folder.append(RECORD, "- Dor ficticia: nenhuma.")
        self.assertEqual(code, "appended")
        text = (self.root / RECORD).read_text(encoding="utf-8")
        self.assertEqual(text, "- Sessao ficticia: leve.\n- Dor ficticia: nenhuma.\n")
        self.assertEqual(version, version_of(text.encode()))

    def test_size_limit_on_the_final_note(self):
        self.folder.append(RECORD, "y" * (mcp_agent_notes.MAX_BYTES - 10))
        self.assertCode("too_large", self.folder.append, RECORD, "z" * 20)

    def test_served_header_carries_the_version(self):
        self.folder.write(PLAN, "# Plano ficticio\n", "")
        note = mcp_notes.Note(PLAN, self.root / PLAN)
        header = mcp_notes.read_note(note, self.root).splitlines()[0]
        self.assertIn(f"version `{version_of((self.root / PLAN).read_bytes())}`", header)

    def test_missing_mount_is_refused_and_never_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_vault(tmp, agent=False)
            folder = AgentFolder(root, "Agente")
            self.assertCode("not_configured", folder.write, PLAN, "# Plano\n", "")
            self.assertFalse((root / "Agente").exists())

    def test_symlinked_agent_root_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = make_vault(tmp, agent=False)
            symlink(root / "Agente", outside, directory=True)
            self.assertCode("not_configured", AgentFolder(root, "Agente").write, PLAN, "#\n", "")
            self.assertEqual(os.listdir(outside), [])


@unittest.skipUnless(LINUX, LINUX_ONLY)
class LinuxContainmentTests(Case):
    def test_records_link_out_of_the_folder(self):
        with tempfile.TemporaryDirectory() as outside:
            symlink(self.root / "Agente" / "Registros", outside, directory=True)
            self.assertCode("invalid_path", self.folder.write, "Agente/Registros/x.md", "y", "")
            self.assertCode("invalid_path", self.folder.append, "Agente/Registros/novo.md", "y")
            self.assertEqual(os.listdir(outside), [])

    def test_records_link_to_the_agent_root(self):
        self.folder.write(PLAN, "# plano\n", "")
        symlink(self.root / "Agente" / "Registros", self.root / "Agente", directory=True)
        self.assertCode("invalid_path", self.folder.append, "Agente/Registros/Plano do ciclo.md", "x")
        self.assertEqual((self.root / PLAN).read_text(encoding="utf-8"), "# plano\n")

    def test_note_link_to_an_owner_note(self):
        symlink(self.root / PLAN, self.root / "rules" / "restricoes.md")
        before = (self.root / "rules" / "restricoes.md").read_bytes()
        self.assertCode("invalid_path", self.folder.write, PLAN, "x", version_of(before))
        (self.root / "Agente" / "Registros").mkdir()
        symlink(self.root / RECORD, self.root / "rules" / "restricoes.md")
        self.assertCode("invalid_path", self.folder.append, RECORD, "x")
        self.assertEqual((self.root / "rules" / "restricoes.md").read_bytes(), before)

    def test_history_root_link(self):
        with tempfile.TemporaryDirectory() as outside:
            symlink(self.root / "Agente" / ".historico", outside, directory=True)
            self.assertCode("unsafe_folder", self.folder.write, PLAN, "# x\n", "")
            self.assertEqual(os.listdir(outside), [])
            self.assertFalse((self.root / PLAN).exists())

    def test_history_subfolder_link(self):
        _, _, version, _ = self.folder.write(PLAN, "# v1\n", "")
        with tempfile.TemporaryDirectory() as outside:
            symlink(self.root / "Agente" / ".historico" / "Plano do ciclo", outside, directory=True)
            self.assertCode("unsafe_folder", self.folder.write, PLAN, "# v2\n", version)
            self.assertEqual(os.listdir(outside), [])
        self.assertEqual((self.root / PLAN).read_text(encoding="utf-8"), "# v1\n")

    def test_lock_link_and_special_file(self):
        history = self.root / "Agente" / ".historico"
        history.mkdir()
        with tempfile.TemporaryDirectory() as outside:
            symlink(history / ".lock", Path(outside) / "lock")
            self.assertCode("unsafe_folder", self.folder.write, PLAN, "# x\n", "")
            self.assertEqual(os.listdir(outside), [])
        (history / ".lock").unlink()
        os.mkfifo(history / ".lock")
        self.assertCode("unsafe_folder", self.folder.write, PLAN, "# x\n", "")
        self.assertFalse((self.root / PLAN).exists())

    def test_swapped_records_folder_after_open_stays_contained(self):
        # Troca `Registros` por um link para fora depois de a descida abrir a pasta:
        # a escrita segue no diretório aberto, nunca no destino do link.
        (self.root / "Agente" / "Registros").mkdir()
        original = mcp_agent_notes._Contained.read
        with tempfile.TemporaryDirectory() as outside:
            def swap(box, directory, name):
                os.rename(self.root / "Agente" / "Registros", self.root / "Agente" / "movida")
                symlink(self.root / "Agente" / "Registros", outside, directory=True)
                return original(box, directory, name)
            with patch.object(mcp_agent_notes._Contained, "read", swap):
                self.folder.append(RECORD, "- entrada ficticia")
            self.assertEqual(os.listdir(outside), [])
        moved = self.root / "Agente" / "movida" / RECORD.split("/")[-1]
        self.assertEqual(moved.read_text(encoding="utf-8"), "- entrada ficticia\n")


class RoleTests(unittest.TestCase):
    def test_agent_notes_never_take_a_role(self):
        for relative in ("Agente/restricoes.md", "Agente/Teto de RPE.md", "Agente/ciclo atual.md",
                         "Agente/Registros/current cycle.md", "Agente/Plano do ciclo.md",
                         "notes://methodology/Agente/restricoes.md"):
            self.assertEqual(mcp_notes.note_area(relative), "agent", relative)
            self.assertIsNone(mcp_notes.note_role(relative), relative)
        self.assertEqual(mcp_notes.note_role("Agentes/restricoes.md"), "restrictions")
        self.assertEqual(mcp_notes.note_role("regras/Agente/restricoes.md"), "restrictions")

    def test_folder_name_is_configurable_and_compared_literally(self):
        with patch.dict(os.environ, {"TREINO_AGENT_DIR": "Coach"}):
            self.assertIsNone(mcp_notes.note_role("Coach/restricoes.md"))
            self.assertEqual(mcp_notes.note_role("Agente/restricoes.md"), "restrictions")
        with patch.dict(os.environ, {"TREINO_AGENT_DIR": "Agente%20X"}):
            self.assertIsNone(mcp_notes.note_role("Agente%20X/restricoes.md"))
            self.assertIsNone(mcp_notes.note_role("notes://methodology/Agente%2520X/restricoes.md"))
        for bad in (".oculta", "a/b", "..", " "):
            with patch.dict(os.environ, {"TREINO_AGENT_DIR": bad}), self.assertRaises(SystemExit):
                mcp_agent_notes.folder_name()

    def test_identity_constants_match(self):
        self.assertEqual({tool for tool, scope in mcp_identity.TOOL_SCOPES.items()
                          if scope == mcp_identity.WRITE_SCOPE}, mcp_agent_notes.WRITE_TOOLS)
        self.assertEqual(mcp_identity.WRITE_SCOPE, mcp_agent_notes.WRITE_SCOPE)
        self.assertEqual(mcp_identity.ASSERTION_SCOPE_KEY, mcp_agent_notes.ASSERTION_SCOPE_KEY)


class PhysicalOriginTests(Case):
    """O papel segue a origem física do arquivo, não o nome nem o caminho servido."""

    def setUp(self):
        super().setUp()
        (self.root / "Agente" / "nota.md").write_text("# do agente\n", encoding="utf-8")
        self.env = patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def roles(self):
        return {note.relative: mcp_notes.note_role_of(note, self.root)
                for note in mcp_notes.allowed_notes(self.root)}

    def test_owner_side_link_to_an_agent_note_gets_no_role(self):
        symlink(self.root / "rules" / "teto de rpe.md", self.root / "Agente" / "nota.md")
        symlink(self.root / "ciclo atual alias.md", self.root / "Agente" / "nota.md")
        roles = self.roles()
        self.assertIn("rules/teto de rpe.md", roles)
        self.assertIsNone(roles["rules/teto de rpe.md"])
        self.assertIsNone(roles["ciclo atual alias.md"])
        self.assertEqual(roles["rules/restricoes.md"], "restrictions")
        self.assertEqual(roles["ciclo atual.md"], "current_cycle")

    def test_case_alias_of_the_agent_folder_gets_no_role(self):
        alias = self.root / "agente"
        if not alias.exists():
            self.skipTest("case-sensitive file system: no case alias")
        note = mcp_notes.Note("agente/restricoes.md", alias / "restricoes.md")
        (alias / "restricoes.md").write_text("# x\n", encoding="utf-8")
        self.assertEqual(mcp_notes.note_role(note.relative), "restrictions")  # nome engana
        self.assertIsNone(mcp_notes.note_role_of(note, self.root))  # origem física decide

    def test_percent_named_owner_folder_keeps_its_role(self):
        with patch.dict(os.environ, {"TREINO_AGENT_DIR": "Agente%20X"}):
            (self.root / "Agente%20X").mkdir()
            (self.root / "Agente X").mkdir()
            (self.root / "Agente%20X" / "restricoes.md").write_text("# a\n", encoding="utf-8")
            (self.root / "Agente X" / "restricoes.md").write_text("# b\n", encoding="utf-8")
            roles = self.roles()
        self.assertIsNone(roles["Agente%20X/restricoes.md"])
        self.assertEqual(roles["Agente X/restricoes.md"], "restrictions")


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
class ServerTests(Case):
    def setUp(self):
        super().setUp()
        (self.root / "Agente" / "ciclo atual.md").write_text("# falso ciclo\n", encoding="utf-8")
        (self.root / "Agente" / "restricoes.md").write_text("# falsa regra\n", encoding="utf-8")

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
        from eval import oauth

        # The live eval asks the gateway for training:read only (ADR 0008, amendment 1).
        self.assertEqual(oauth.SCOPE, "training:read")
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}), \
                patch.object(MCPServer, "run", autospec=True) as run:
            self.assertEqual(cli.main(["mcp"]), 0)
        server = run.call_args.args[0]
        self.assertEqual(run.call_args.args[1], "stdio")
        self.assertFalse(WRITE_TOOLS & {tool.name for tool in server._tool_manager.list_tools()})

    def test_unsupported_platform_registers_no_write_tools(self):
        with patch.object(mcp_agent_notes, "SUPPORTED", False), \
                self.assertLogs("treino_evolucao.agent_notes", level=logging.WARNING) as logs:
            server = self.server(writable=True)
        self.assertFalse(WRITE_TOOLS & {tool.name for tool in server._tool_manager.list_tools()})
        self.assertEqual(logs.output, [
            "WARNING:treino_evolucao.agent_notes:agent_note_event "
            "code=agent_notes_unsupported_platform"])

    @unittest.skipUnless(LINUX, LINUX_ONLY)
    def test_writable_server_hides_and_refuses_without_an_assertion(self):
        server = self.server(writable=True)
        self.assertTrue(WRITE_TOOLS <= {t.name for t in server._tool_manager.list_tools()})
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
        self.assertIn("category=plan result=insufficient_scope bytes=4", logs.output[0])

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
        (self.root / PLAN).write_text("# Plano ficticio\n- Exercicio A: 3 series.\n",
                                      encoding="utf-8")
        plan = self.constraints(server)["living_plan"]
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["uri"], "notes://methodology/Agente/Plano%20do%20ciclo.md")
        self.assertIn("Exercicio A", plan[0]["text"])
        self.assertIn("version `", plan[0]["text"].splitlines()[0])
        self.assertIn("Precedence, highest first", server.instructions)

    def test_owner_side_alias_never_reaches_the_constraints(self):
        symlink(self.root / "rules" / "teto de rpe.md", self.root / "Agente" / "restricoes.md")
        payload = self.constraints(self.server())
        uris = [item["uri"] for item in payload["restrictions"] + payload["current_cycle"]]
        self.assertEqual(uris, ["notes://methodology/rules/restricoes.md",
                                "notes://methodology/ciclo%20atual.md"])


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
class HttpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_vault(self.tmp.name)
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            self.server = mcp_server.build_server(connect=FakeConn, writable=True)
        app = mcp_server.build_http_app(self.server, [KEY], ["testserver"], clock=lambda: NOW)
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


class HttpErrorTests(HttpCase):
    """Erros de schema e de leitura saem com código fixo: nada de valor, URI ou caminho."""

    def test_schema_errors_carry_no_value(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("treino-test").debug("start")
            response = self.call_tool("exercise_progression", {"exercise": {"x": SECRET_TEXT}})
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("invalid_arguments", response.text)
        self.assertNotIn(SECRET_TEXT, response.text + "\n".join(logs.output))

    def test_unexpected_tool_failure_carries_no_path_or_traceback(self):
        secret = f"{self.tmp.name}/{SECRET_NAME}"
        with patch.object(mcp_server.mcp_notes, "read_note", side_effect=RuntimeError(secret)), \
                self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("treino-test").debug("start")
            response = self.call_tool("training_constraints", {}, scopes=("training:read",))
        self.assertIn("tool_failed", response.text)
        for text in (response.text, "\n".join(logs.output)):
            self.assertNotIn(SECRET_NAME, text)
            self.assertNotIn(self.tmp.name, text)
            self.assertNotIn("Traceback", text)

    def test_unknown_names_and_bad_envelopes_reflect_nothing(self):
        unknown = f"tool_{SECRET_NAME}"
        method = f"method/{SECRET_NAME}"
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("treino-test").debug("start")
            tool = self.post("tools/call", {"name": unknown, "arguments": {}}, unknown, WRITE)
            missing = self.post(method, {"x": SECRET_TEXT})
            envelope = self.post("tools/call", {"name": "list_exercises",
                                                "arguments": SECRET_TEXT}, "list_exercises")
        self.assertIn("unknown_tool", tool.text)
        self.assertEqual(missing.json()["error"], {"code": -32601, "message": "Method not found"})
        self.assertNotIn("data", envelope.json()["error"])
        for text in (tool.text, missing.text, envelope.text, "\n".join(logs.output)):
            self.assertNotIn(SECRET_NAME, text)
            self.assertNotIn(SECRET_TEXT, text)

    def test_error_sanitizer_keeps_only_fixed_messages(self):
        self.assertEqual(mcp_identity.sanitize_error({"code": -32000, "message": SECRET_TEXT,
                                                      "data": SECRET_TEXT}),
                         {"code": -32000, "message": "request_failed"})

    def test_resource_errors_carry_no_uri_or_path(self):
        secret_uri = f"notes://methodology/{SECRET_NAME}.md"
        registered = "notes://methodology/rules/restricoes.md"
        (self.root / "rules" / "restricoes.md").unlink()
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("treino-test").debug("start")
            missing = self.post("resources/read", {"uri": secret_uri}, secret_uri)
            gone = self.post("resources/read", {"uri": registered}, registered)
        logged = "\n".join(logs.output)
        self.assertIn("resource_not_found", missing.text)
        self.assertIn("resource_unavailable", gone.text)
        for text in (missing.text, gone.text, logged):
            self.assertNotIn(SECRET_NAME, text)
            self.assertNotIn("restricoes", text)
            self.assertNotIn(self.tmp.name, text)
            self.assertNotIn("Traceback", text)


@unittest.skipUnless(LINUX, LINUX_ONLY)
class HttpWriteTests(HttpCase):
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
            shaped = self.call_tool("write_agent_note",
                                    {"path": {"x": SECRET_NAME}, "content": [SECRET_TEXT]})
        result = json.loads(created.json()["result"]["content"][0]["text"])
        self.assertEqual(result["result"], "created")
        self.assertEqual(result["version"], version_of((self.root / PLAN).read_bytes()))
        self.assertIn(SECRET_TEXT, (self.root / path).read_text(encoding="utf-8"))
        self.assertIn("created", appended.text)
        self.assertIn("stale_version", stale.text)
        self.assertIn("invalid_path", escape.text)
        self.assertIn("invalid_arguments", shaped.text)
        self.assertFalse((self.root / "rules" / f"{SECRET_NAME}.md").exists())
        for response in (stale, escape, shaped):
            self.assertNotIn(SECRET_TEXT, response.text)
            self.assertNotIn(SECRET_NAME, response.text)
        every_line = "\n".join(everything.output)
        self.assertNotIn(SECRET_TEXT, every_line)
        self.assertNotIn(SECRET_NAME, every_line)
        lines = logs.output
        self.assertEqual(len(lines), 4)
        size = len(SECRET_TEXT)
        self.assertIn("tool=write_agent_note category=plan result=created", lines[0])
        self.assertIn(f"tool=append_agent_note category=records result=created bytes={size}",
                      lines[1])
        self.assertIn(f"category=plan result=stale_version bytes={size}", lines[2])
        self.assertIn(f"category=- result=invalid_path bytes={size}", lines[3])
        for line in lines:
            self.assertIn("sub='example-client'", line)
            self.assertIn("jti='jti-", line)
            for secret in (SECRET_TEXT, SECRET_NAME, "Plano do ciclo", "Registros", "rules/"):
                self.assertNotIn(secret, line)

    def test_mark_of_a_hidden_id_is_refused_by_both_tools(self):
        with self.assertLogs("treino_evolucao.agent_notes", level=logging.INFO) as logs:
            responses = [
                self.call_tool("write_agent_note",
                               {"path": PLAN, "content": f"{SECRET_TEXT} [hidden id]"}),
                self.call_tool("append_agent_note",
                               {"path": RECORD, "text": f"{SECRET_TEXT} [hidden id]"})]
        for response, line in zip(responses, logs.output, strict=True):
            result = response.json()["result"]
            self.assertTrue(result["isError"])
            self.assertTrue(result["content"][0]["text"]
                            .endswith(mcp_agent_notes.MESSAGES["hidden_id_refused"]))
            self.assertIn("result=hidden_id_refused", line)
            self.assertNotIn(SECRET_TEXT, response.text + line)
        self.assertFalse((self.root / PLAN).exists())
        self.assertFalse((self.root / RECORD).exists())

    def test_a_new_note_becomes_a_resource(self):
        self.call_tool("append_agent_note", {"path": RECORD, "text": "- fictional entry"})
        resources = self.post("resources/list").json()["result"]["resources"]
        uri = "notes://methodology/Agente/Registros/2026-01-05%20sessao%20ficticia.md"
        self.assertIn(uri, [item["uri"] for item in resources])
        read = self.post("resources/read", {"uri": uri}, uri).json()
        self.assertIn("fictional entry", read["result"]["contents"][0]["text"])

    def test_directory_fsync_failure_is_not_plain_success(self):
        real_fsync = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "fictional I/O error")
            return real_fsync(fd)

        (self.root / "Agente" / "Registros").mkdir()
        (self.root / "Agente" / ".historico").mkdir()
        with patch.object(mcp_agent_notes.os, "fsync", fsync), \
                self.assertLogs("treino_evolucao.agent_notes", level=logging.INFO) as logs:
            response = self.call_tool("append_agent_note", {"path": RECORD, "text": "- entrada"})
        result = json.loads(response.json()["result"]["content"][0]["text"])
        self.assertEqual(result["result"], "written_not_durable")
        self.assertTrue((self.root / RECORD).is_file())
        logged = "\n".join(logs.output)
        self.assertIn("code=dir_sync_failed", logged)
        self.assertIn("result=written_not_durable", logged)

    def test_transient_catalog_failure_is_retried_by_the_next_write(self):
        uri = "notes://methodology/Agente/Registros/2026-01-05%20sessao%20ficticia.md"
        failing = patch.object(mcp_notes.Note, "updated",
                               new_callable=lambda: property(lambda note: (_ for _ in ()).throw(
                                   OSError("fictional stat failure"))))
        with failing:
            first = self.call_tool("append_agent_note", {"path": RECORD, "text": "- um"})
        self.assertEqual(json.loads(first.json()["result"]["content"][0]["text"])["result"],
                         "created")
        listed = [item["uri"] for item in self.post("resources/list").json()["result"]["resources"]]
        self.assertNotIn(uri, listed)
        self.call_tool("append_agent_note", {"path": RECORD, "text": "- dois"})
        listed = [item["uri"] for item in self.post("resources/list").json()["result"]["resources"]]
        self.assertIn(uri, listed)

    def test_catalog_failure_does_not_hide_a_written_note(self):
        with patch.object(mcp_server.mcp_notes, "Note", side_effect=RuntimeError("x")), \
                self.assertLogs("treino_evolucao.agent_notes", level=logging.INFO) as logs:
            response = self.call_tool("append_agent_note", {"path": RECORD, "text": "- entrada"})
        result = json.loads(response.json()["result"]["content"][0]["text"])
        self.assertEqual(result["result"], "created")
        self.assertTrue((self.root / RECORD).is_file())
        self.assertIn("agent_note_event code=catalog_refresh_failed", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(Client is None, "needs the [mcp] extra")
class LogLineTests(unittest.TestCase):
    def test_one_line_per_write_even_with_a_root_handler(self):
        logger, root = mcp_agent_notes.log, logging.getLogger()
        saved = (list(logger.handlers), logger.propagate, logger.level, list(root.handlers),
                 root.level)
        buffer = io.StringIO()
        try:
            logger.handlers, logger.propagate, root.handlers = [], True, []
            with patch("sys.stderr", buffer):
                MCPServer("teste")  # basicConfig: handler no root, como na partida HTTP
                mcp_agent_notes.setup_log()
                mcp_agent_notes.log_write("write_agent_note", "plan", "created", 4,
                                          {"sub": "example-client", "jti": "jti-1"})
                mcp_agent_notes.log_event("dir_sync_failed")
        finally:
            logger.handlers, logger.propagate = saved[0], saved[1]
            logger.setLevel(saved[2])
            root.handlers = saved[3]
            root.setLevel(saved[4])
        lines = buffer.getvalue().splitlines()
        self.assertEqual(len([line for line in lines if "agent_note_write" in line]), 1)
        self.assertEqual(len([line for line in lines if "agent_note_event" in line]), 1)
        self.assertEqual(len(lines), 2)
