"""CLI única: subcomandos, despacho e códigos de saída, sem rede e sem banco."""

import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import cli, job

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_subcommands_from_next_steps(self):
        expected = ["dump", "import-hevy", "sync-hevy", "import-obsidian", "sync-strava",
                    "verify", "report", "load-steps"]
        for command in expected:
            self.assertEqual(self.parse(command).command, command)
        self.assertEqual(self.parse("aliases", "apply").action, "apply")
        self.assertEqual(self.parse("setup", "strava").source, "strava")
        self.assertEqual(self.parse("job", "sync").name, "sync")
        self.assertEqual(self.parse("mcp").command, "mcp")
        self.assertEqual(self.parse("setup", "mcp-role").source, "mcp-role")

    def test_setup_mcp_role_never_prints_a_short_password(self):
        err = io.StringIO()
        with patch.dict("os.environ", {"TREINO_MCP_PASSWORD": "curta"}), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["setup", "mcp-role"]), 1)
        self.assertNotIn("curta", err.getvalue())

    def test_setup_painel_role_never_prints_a_short_password(self):
        err = io.StringIO()
        with patch.dict("os.environ", {"TREINO_PAINEL_PASSWORD": "curta"}), \
                contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["setup", "painel-role"]), 1)
        self.assertIn("TREINO_PAINEL_PASSWORD", err.getvalue())
        self.assertNotIn("curta", err.getvalue())

    def test_setup_sync_role_never_prints_a_short_password(self):
        err = io.StringIO()
        with patch.dict("os.environ", {"TREINO_SYNC_PASSWORD": "curta"}), \
                contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["setup", "sync-role"]), 1)
        self.assertIn("TREINO_SYNC_PASSWORD", err.getvalue())
        self.assertNotIn("curta", err.getvalue())

    def test_report_keeps_the_old_arguments(self):
        args = self.parse("report", "--weeks", "8")
        self.assertEqual((args.weeks, args.since, args.all_history), (8, None, False))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("report", "--weeks", "8", "--all")

    def test_job_runs_the_same_steps_as_job_py(self):
        with patch.object(job, "run", return_value=0) as run:
            self.assertEqual(cli.main(["job", "relatorio"]), 0)
        run.assert_called_once_with("relatorio")

    def test_dispatch_to_module_main(self):
        with patch("treino_evolucao.verify.main", return_value=None) as main:
            self.assertEqual(cli.main(["verify"]), 0)
        main.assert_called_once_with()
        with patch("treino_evolucao.apply_aliases.main", return_value=0) as main:
            self.assertEqual(cli.main(["aliases", "apply"]), 0)
        main.assert_called_once_with()

    def test_errors_become_exit_code_1_without_traceback(self):
        err = io.StringIO()
        with patch("treino_evolucao.verify.main", side_effect=RuntimeError("banco fora")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["verify"]), 1)
        self.assertIn("RuntimeError: banco fora", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        with patch("treino_evolucao.verify.main", side_effect=SystemExit("Preencha X")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["verify"]), 1)

    def test_invalid_usage_exits_2(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cli.main(["nao-existe"])
        self.assertEqual(raised.exception.code, 2)


class WrapperTests(unittest.TestCase):
    """Os scripts antigos da raiz continuam funcionando durante a transição."""

    def run_root(self, *args):
        return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True)

    def test_old_scripts_still_parse_their_arguments(self):
        for script in ("report.py", "load_steps.py"):
            result = self.run_root(script, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_job_py_usage_unchanged(self):
        result = self.run_root("job.py", "outra")
        self.assertEqual(result.returncode, 2)
        self.assertIn("uso: python job.py", result.stderr)

    def test_root_modules_are_the_package_modules(self):
        code = ("import db, hevy, strava_client, job; import treino_evolucao.job as j; "
                "assert job is j; print(hevy.ROOT)")
        result = self.run_root("-c", code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), ROOT)


if __name__ == "__main__":
    unittest.main()
