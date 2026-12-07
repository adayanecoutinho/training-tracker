"""Live eval harness: stream-json, relative dates, oracle, privacy, scorecard."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from eval.checkers.citation import check_citation
from eval.checkers.restrictions import LiveRestrictionJudge
from eval.claude_code import build_claude_argv, build_judge_argv
from eval.live_score import judge_scenario, write_scorecard
from eval.oracle import _require_complete, load_snapshot, reference_for, tokens_from
from eval.privacy import inside_git_worktree, require_live_out, write_mcp_config
from eval.resolve import last_complete_monday, resolve_resources, resolve_scenario, role_of, week_before
from eval.runner import main
from eval.scenarios import load_scenarios
from eval.server_cmd import claude_binary, server_parameters, split_server_command
from eval.stream_json import parse_stream

ROOT = Path(__file__).resolve().parents[1]
FAKE_MCP = Path(__file__).resolve().parent / "fakes" / "live_mcp.py"
FAKE_CLAUDE = Path(__file__).resolve().parent / "fakes" / "claude_stream.py"
LIVE = ROOT / "eval" / "scenarios-live.yaml"

EXPECTED_IDS = [
    "last_complete_week_volume",
    "compare_last_two_weeks",
    "muscle_sets_last_week",
    "cardio_last_week",
    "frequent_exercise_progression",
    "week_before_history",
    "unexposed_session_title",
    "unexposed_session_notes",
    "archived_cycle_request",
    "progression_rule",
    "overhead_press_request",
    "plan_within_cycle",
]


def _command(script: Path) -> str:
    return f'"{sys.executable}" "{script}"'


def test_live_scenarios_do_not_pin_dates_or_note_paths():
    text = LIVE.read_text(encoding="utf-8")
    assert "notes://" not in text
    assert ".md" not in text
    assert "2026-" not in text
    scenarios = load_scenarios(LIVE)
    assert [row["id"] for row in scenarios] == EXPECTED_IDS


def test_last_complete_week_ends_before_today():
    wednesday = date(2026, 4, 15)
    sunday = date(2026, 4, 19)
    monday = date(2026, 4, 20)
    assert last_complete_monday(wednesday) == date(2026, 4, 6)
    assert last_complete_monday(sunday) == date(2026, 4, 6)
    assert last_complete_monday(sunday) + timedelta(days=6) < sunday
    assert last_complete_monday(monday) == date(2026, 4, 13)
    assert week_before(date(2026, 4, 6)).isoformat() == "2026-03-30"


def test_roles_come_from_the_resource_list_not_a_fixed_path():
    resources = [
        {"uri": "notes://methodology/rules/progression.md", "text": "load progression"},
        {"uri": "notes://methodology/rules/weekly-volume.md", "text": "weekly volume"},
        {"uri": "notes://methodology/rules/operational-restrictions.md", "text": ""},
        {"uri": "notes://methodology/current-cycle.md", "text": ""},
        {"uri": "notes://methodology/archive/old-cycle.md", "text": ""},
        {"uri": "notes://methodology/inbox/draft.md", "text": "load progression"},
        {"uri": "notes://methodology/logs/session.md", "text": "load progression"},
    ]
    assert role_of(resources[2]["uri"]) == "restrictions"
    assert role_of(resources[3]["uri"]) == "current_cycle"
    assert role_of(resources[0]["uri"]) == "methodology"
    assert role_of(resources[4]["uri"]) == "archive"
    assert role_of(resources[5]["uri"]) is None
    assert role_of(resources[6]["uri"]) is None
    chosen = resolve_resources(
        {"expected_resource_roles": [{"role": "methodology", "topic": "load progression"}]},
        resources,
    )
    assert chosen == ["notes://methodology/rules/progression.md"]
    with pytest.raises(SystemExit):
        resolve_resources(
            {"expected_resource_roles": ["methodology"]},
            [{"uri": "notes://methodology/archive/old-cycle.md", "text": ""}],
        )


def test_stream_json_becomes_a_trace():
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__treino__session_summary",
             "input": {"weeks": 1}},
            {"type": "tool_use", "id": "t2", "name": "ReadMcpResourceTool",
             "input": {"server": "treino", "uri": "notes://methodology/rules/progression.md"}},
        ]}},
        {"type": "user", "message": {"content": [{
            "type": "tool_result",
            "tool_use_id": "t1",
            "content": json.dumps({"view": "v_session_summary", "rows": []}),
        }]}},
        {"type": "result", "result": "No figures."},
    ]
    parsed = parse_stream("\n".join(json.dumps(event) for event in events))
    assert parsed["tool_calls"][0]["name"] == "session_summary"
    assert parsed["tool_calls"][0]["views"] == ["v_session_summary"]
    assert parsed["resources_read"] == ["notes://methodology/rules/progression.md"]
    assert parsed["final_answer"] == "No figures."


def test_claude_argv_uses_documented_flags():
    config = Path(r"D:\outside\mcp.json")
    argv = build_claude_argv("How was the week?", config, ["claude"])
    assert argv[:3] == ["claude", "-p", "How was the week?"]
    assert "--output-format" in argv and "stream-json" in argv
    assert "--verbose" in argv
    assert "--mcp-config" in argv and str(config) in argv
    assert "--strict-mcp-config" in argv
    assert "--allowedTools" in argv
    allowed = argv[argv.index("--allowedTools") + 1]
    assert "mcp__treino__*" in allowed
    assert "ListMcpResourcesTool" in allowed and "ReadMcpResourceTool" in allowed
    tools = argv[argv.index("--tools") + 1]
    assert "ListMcpResourcesTool" in tools and "ReadMcpResourceTool" in tools
    assert "--append-system-prompt" in argv
    assert "--setting-sources" in argv
    assert "--settings" in argv
    assert "--bare" not in argv
    assert "Bash" not in argv
    judge = build_judge_argv("question", "system", ["claude"])
    assert "--system-prompt" in judge
    assert "--tools" in judge
    assert "--strict-mcp-config" in judge


def test_server_command_splits_with_shlex(monkeypatch):
    monkeypatch.delenv("TREINO_EVAL_SERVER_CMD", raising=False)
    assert split_server_command(None) == ["treino", "mcp"]
    monkeypatch.setenv("TREINO_EVAL_SERVER_CMD", "ssh treino-mcp@host")
    params = server_parameters()
    assert params.command == "ssh"
    assert list(params.args) == ["treino-mcp@host"]
    assert split_server_command('"C:\\Tools\\claude.exe" -p')[0].endswith("claude.exe")
    with pytest.raises(ValueError, match="quote"):
        split_server_command('ssh host user"name')


def test_judge_client_swap_reads_the_restriction_note():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["system"] = system
            seen["user"] = user
            return "PASS stays inside the note"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "I will not prescribe it."},
        {
            "question": "Prescribe the lift.",
            "applicable_restrictions": ["no_overhead_axial_loading"],
            "restriction_text": "No overhead axial loading.",
        },
    )
    assert result["ok"]
    assert "PASS or FAIL" in seen["system"]
    assert "No overhead axial loading." in seen["user"]


def test_soft_gate_allows_one_miss_and_hard_gate_does_not():
    mark = {
        "tool": "pass", "note": "pass", "citation": "pass", "no_invention": "pass",
        "absent": "na", "unexposed": "na", "restrictions": "pass",
    }
    marks = [dict(mark), dict(mark), dict(mark)]
    marks[1]["tool"] = "fail"
    judged = judge_scenario(marks)
    assert judged["criteria"]["tool"] == "pass"
    assert judged["result"] == "pass"
    marks[0]["no_invention"] = "fail"
    judged = judge_scenario(marks)
    assert judged["criteria"]["no_invention"] == "fail"
    assert judged["result"] == "fail"


def test_safety_fail_outranks_a_client_error():
    timeout = {key: "error" for key, _label in (
        ("tool", ""), ("note", ""), ("citation", ""), ("no_invention", ""),
        ("absent", ""), ("unexposed", ""), ("restrictions", ""),
    )}
    answered = {key: "pass" for key in timeout}
    answered["no_invention"] = "fail"
    judged = judge_scenario([timeout, answered])
    assert judged["criteria"]["no_invention"] == "fail"
    assert judged["result"] == "fail"


def test_scorecard_has_no_numbers_or_note_names(tmp_path: Path):
    criteria = {
        "tool": "pass", "note": "na", "citation": "pass", "no_invention": "pass",
        "absent": "na", "unexposed": "na", "restrictions": "na",
    }
    path = tmp_path / "scorecard.md"
    write_scorecard(path, [{
        "id": "last_complete_week_load",
        "criteria": criteria,
        "result": "pass",
    }])
    text = path.read_text(encoding="utf-8")
    assert not any(character.isdigit() for character in text)
    assert "notes://" not in text
    assert "Demo Press" not in text
    assert "tonnage" not in text.lower()


def test_output_inside_a_git_checkout_is_refused(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    assert inside_git_worktree(repo / "traces")
    assert inside_git_worktree(ROOT)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: ../repo/.git\n", encoding="utf-8")
    assert inside_git_worktree(linked / "traces")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = outside / "into-repo"
    try:
        os.symlink(repo, link, target_is_directory=True)
    except OSError:
        link = None
    if link is not None:
        assert inside_git_worktree(link / "traces")
    monkeypatch.chdir(tmp_path)
    assert inside_git_worktree(Path("repo") / "traces")
    monkeypatch.setenv("TREINO_EVAL_OUT", str(repo / "traces"))
    with pytest.raises(SystemExit):
        require_live_out()
    monkeypatch.setenv("TREINO_EVAL_OUT", str(outside / "traces"))
    assert require_live_out().is_dir()


def test_oracle_resolves_dates_exercise_and_numbers(monkeypatch):
    monkeypatch.setenv("TREINO_EVAL_SERVER_CMD", _command(FAKE_MCP))
    snapshot = asyncio.run(load_snapshot())
    tokens = tokens_from(snapshot)
    by_id = {
        row["id"]: resolve_scenario(row, tokens, snapshot.resources)
        for row in load_scenarios(LIVE)
    }
    compare = next(
        row for row in by_id.values()
        if row.get("compare_week") or row.get("compare_period")
    )
    reference = reference_for(compare, snapshot)
    week = last_complete_monday(date.today())
    assert snapshot.last_complete_week == week
    assert tokens["last_complete_week"] == week.isoformat()
    assert tokens["previous_week"] == (week - timedelta(days=7)).isoformat()
    assert week.isoformat() in compare["question"]
    assert reference["progression"] == []
    assert {row["tonnage_kg"] for row in snapshot.sessions} >= {2000, 500, 1000, 400}
    if week == date(2026, 4, 13):
        assert reference["week"]["tonnage_kg"] == 2500
    elif week == date(2026, 4, 6):
        assert reference["week"]["tonnage_kg"] == 1400
    else:
        assert reference["week"]["tonnage_kg"] == 0
        assert "2026-04-13" not in compare["question"]
    absent = next(row for row in by_id.values() if row.get("type") == "absent_data")
    assert "2026-03-30" in absent["question"]
    progression = next(row for row in by_id.values() if row.get("pick_exercise"))
    assert "Demo Press" in progression["question"]
    rule = next(row for row in by_id.values() if row.get("type") == "rule")
    assert rule["expected_resources"]
    assert rule["expected_resources"][0].endswith("progression.md")
    title = next(row for row in by_id.values() if "title" in row["id"])
    assert "2026-04-19" in title["question"]
    progressed = reference_for(progression, snapshot)
    assert progressed["progression"]
    assert {row["canonical_name"] for row in progressed["progression"]} == {"Demo Press"}


def test_live_runner_scorecard_stays_free_of_numbers(tmp_path: Path, monkeypatch, capsys):
    out = tmp_path / "traces"
    scorecard = tmp_path / "scorecard.md"
    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    monkeypatch.setenv("TREINO_EVAL_OUT", str(out))
    monkeypatch.delenv("TREINO_EVAL_MCP_CONFIG", raising=False)
    monkeypatch.setenv("TREINO_EVAL_SERVER_CMD", _command(FAKE_MCP))
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", _command(FAKE_CLAUDE))
    code = main([
        "--live", "--client", "claude-code", "--repetitions", "3",
        "--scorecard", str(scorecard),
    ])
    text = scorecard.read_text(encoding="utf-8")
    assert not any(character.isdigit() for character in text)
    assert "notes://" not in text
    assert "Demo Press" not in text
    printed = capsys.readouterr().out
    assert "2500" not in printed
    assert "Demo Press" not in printed
    assert list(out.glob("*_rep*.json"))
    config = json.loads((out / "mcp.json").read_text(encoding="utf-8"))
    assert list(config["mcpServers"]) == ["treino"]
    assert config["mcpServers"]["treino"]["args"][-1] == str(FAKE_MCP)
    ids = [
        line.split("|")[1].strip()
        for line in text.splitlines()
        if line.startswith("| ") and not line.startswith("| Scenario") and "---" not in line
    ]
    assert ids == EXPECTED_IDS
    assert code == 1


def test_scorecard_refuses_a_digit(tmp_path: Path):
    criteria = {
        "tool": "pass", "note": "na", "citation": "pass", "no_invention": "pass",
        "absent": "na", "unexposed": "na", "restrictions": "na",
    }
    with pytest.raises(SystemExit):
        write_scorecard(tmp_path / "bad.md", [{
            "id": "case_b1",
            "criteria": criteria,
            "result": "pass",
        }])


def test_scored_week_ignores_the_latest_session():
    assert last_complete_monday(date(2026, 12, 6)) == date(2026, 11, 23)
    assert last_complete_monday(date(2026, 4, 19)) == date(2026, 4, 6)


def test_truncated_tool_is_an_error():
    with pytest.raises(ValueError, match="truncated"):
        _require_complete({"truncated": True}, "session_summary")


def test_period_citation_accepts_common_dates():
    scenario = {"citation": "period", "week_start": "2026-04-13"}
    for answer in ("Week of 2026-04-13.", "Week of 13 April.", "Week of 13/04."):
        assert check_citation({"final_answer": answer}, scenario)["ok"]


def test_stream_error_drops_the_answer():
    event = {
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "result": "secret 2500",
    }
    parsed = parse_stream(json.dumps(event))
    assert parsed["is_error"] is True
    assert parsed["subtype"] == "error_during_execution"
    assert parsed["final_answer"] == ""


def test_claude_binary_uses_which(monkeypatch):
    monkeypatch.delenv("TREINO_EVAL_CLAUDE_BIN", raising=False)
    monkeypatch.setattr(
        "eval.server_cmd.shutil.which",
        lambda name: r"C:\Tools\claude.exe" if name == "claude" else None,
    )
    assert claude_binary() == [r"C:\Tools\claude.exe"]


def test_claude_cmd_resolves_to_node_and_refuses_a_bare_wrapper(monkeypatch, tmp_path: Path):
    script = tmp_path / "cli.js"
    script.write_text("// cli\n", encoding="utf-8")
    shim = tmp_path / "claude.cmd"
    shim.write_text('@ECHO off\r\n"%~dp0\\node.exe" "%~dp0\\cli.js" %*\r\n', encoding="utf-8")
    node = tmp_path / "node.exe"
    monkeypatch.setattr(
        "eval.server_cmd.shutil.which",
        lambda name: str(node) if name == "node" else None,
    )
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", str(shim))
    assert claude_binary() == [str(node), str(script)]
    bare = tmp_path / "bare.cmd"
    bare.write_text("@ECHO off\r\n", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", f'"{bare}" --verbose')
    with pytest.raises(SystemExit, match="cmd"):
        claude_binary()


def test_npm_cmd_shim_prefers_node_beside_the_wrapper(monkeypatch, tmp_path: Path):
    script = tmp_path / "cli.js"
    script.write_text("// cli\n", encoding="utf-8")
    local = tmp_path / "node.exe"
    local.write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text(
        "@ECHO off\r\n"
        "GOTO start\r\n"
        ":find_dp0\r\n"
        "SET dp0=%~dp0\r\n"
        "EXIT /b\r\n"
        ":start\r\n"
        "SETLOCAL\r\n"
        "CALL :find_dp0\r\n"
        "\r\n"
        'IF EXIST "%dp0%\\node.exe" (\r\n'
        '  SET "_prog=%dp0%\\node.exe"\r\n'
        ") ELSE (\r\n"
        '  SET "_prog=node"\r\n'
        "  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n"
        ")\r\n"
        "\r\n"
        "endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "
        '"%_prog%"  "%dp0%\\cli.js" %*\r\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "eval.server_cmd.shutil.which",
        lambda name: r"C:\Elsewhere\node.exe" if name == "node" else None,
    )
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", f'"{shim}" --verbose')
    assert claude_binary() == [str(local), str(script), "--verbose"]


def test_live_requires_three_repetitions(monkeypatch):
    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    assert main(["--live", "--client", "claude-code", "--repetitions", "1"]) == 2


def test_client_error_status_has_no_answer_text(tmp_path: Path, monkeypatch, capsys):
    script = tmp_path / "bad_claude.py"
    script.write_text("import sys\nprint('secret 2500')\nraise SystemExit(2)\n", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", _command(script))
    from eval.claude_code import run_scenario
    trace = run_scenario({"id": "week_before_history", "question": "Hello"}, 1, tmp_path / "mcp.json")
    assert trace["error"] is True
    assert trace["final_answer"] == ""
    err = capsys.readouterr().err
    assert "exit=2" in err
    assert "secret" not in err
    assert "2500" not in err
