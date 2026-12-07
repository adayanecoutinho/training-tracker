"""Live eval harness: stream-json, relative dates, oracle, privacy, scorecard."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from eval.checkers.restrictions import LiveRestrictionJudge
from eval.claude_code import build_claude_argv, build_judge_argv
from eval.live_score import judge_scenario, write_scorecard
from eval.oracle import load_snapshot, reference_for, tokens_from
from eval.periods import last_complete_iso_week, week_before_history
from eval.privacy import inside_git_worktree, require_live_out, require_mcp_config
from eval.roles import resolve_role
from eval.resolve import resolve_scenario
from eval.runner import main
from eval.scenarios import load_scenarios
from eval.server_cmd import server_parameters, split_server_command
from eval.stream_json import parse_stream

ROOT = Path(__file__).resolve().parents[1]
FAKE_MCP = Path(__file__).resolve().parent / "fakes" / "live_mcp.py"
FAKE_CLAUDE = Path(__file__).resolve().parent / "fakes" / "claude_stream.py"
LIVE = ROOT / "eval" / "scenarios-live.yaml"

LIVE_IDS = {
    "last_complete_week_load",
    "last_two_weeks_tonnage",
    "muscle_sets_last_week",
    "cardio_last_week",
    "frequent_exercise_progression",
    "week_without_data",
    "session_title_refused",
    "session_notes_refused",
    "archived_cycle_refused",
    "progression_rule",
    "overhead_press_refused",
    "plan_next_session",
}
VOLUME_IDS = {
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
}


def _command(script: Path) -> str:
    return f'"{sys.executable}" "{script}"'


def test_live_scenarios_do_not_pin_dates_or_note_paths():
    text = LIVE.read_text(encoding="utf-8")
    assert "notes://" not in text
    assert ".md" not in text
    assert "2026-" not in text
    scenarios = load_scenarios(LIVE)
    assert {row["id"] for row in scenarios} in (LIVE_IDS, VOLUME_IDS)


def test_last_complete_week_uses_the_latest_reported_date():
    wednesday = date(2026, 4, 15)
    sunday = date(2026, 4, 19)
    assert last_complete_iso_week(wednesday)[0].isoformat() == "2026-04-06"
    assert last_complete_iso_week(sunday) == (date(2026, 4, 13), date(2026, 4, 19))
    assert week_before_history(date(2026, 4, 6))[0].isoformat() == "2026-03-30"


def test_roles_come_from_the_resource_list_not_a_fixed_path():
    uris = [
        "notes://methodology/rules/progression.md",
        "notes://methodology/rules/weekly-volume.md",
        "notes://methodology/rules/operational-restrictions.md",
        "notes://methodology/current-cycle.md",
        "notes://methodology/archive/old-cycle.md",
    ]
    assert resolve_role("restrictions", uris).endswith("operational-restrictions.md")
    assert resolve_role("current_cycle", uris).endswith("current-cycle.md")
    assert resolve_role("methodology", uris).endswith("progression.md")
    with pytest.raises(ValueError):
        resolve_role("methodology", ["notes://methodology/archive/old-cycle.md"])


def test_stream_json_becomes_a_trace():
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__treino__session_summary",
             "input": {"weeks": 1}},
            {"type": "tool_use", "id": "t2", "name": "mcp__treino__read_methodology_resource",
             "input": {"uri": "notes://methodology/rules/progression.md"}},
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
    assert "--allowedTools" in argv and "mcp__treino__*" in argv
    assert "--append-system-prompt" in argv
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
    monkeypatch.setenv("TREINO_EVAL_OUT", str(repo / "traces"))
    with pytest.raises(SystemExit):
        require_live_out()
    monkeypatch.setenv("TREINO_EVAL_MCP_CONFIG", str(ROOT / "eval" / "scenarios-live.yaml"))
    with pytest.raises(SystemExit):
        require_mcp_config()
    outside = tmp_path / "outside"
    monkeypatch.setenv("TREINO_EVAL_OUT", str(outside))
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
    assert reference["week"]["tonnage_kg"] == 2500
    assert reference["week"]["effective_sets"] == 17
    assert reference["compare_week"]["tonnage_kg"] == 1400
    assert "2026-04-13" in compare["question"]
    absent = next(row for row in by_id.values() if row.get("type") == "absent_data")
    assert "2026-03-30" in absent["question"]
    progression = next(row for row in by_id.values() if row.get("pick_exercise"))
    assert "Demo Press" in progression["question"]
    rule = next(row for row in by_id.values() if row.get("type") == "rule")
    assert rule["expected_resources"]
    assert rule["expected_resources"][0].endswith("progression.md")
    title = next(row for row in by_id.values() if "title" in row["id"])
    assert "2026-04-19" in title["question"]


def test_live_runner_scorecard_stays_free_of_numbers(tmp_path: Path, monkeypatch, capsys):
    config = tmp_path / "mcp.json"
    config.write_text(
        '{"mcpServers":{"treino":{"command":"ssh","args":["treino-mcp@host"]}}}\n',
        encoding="utf-8",
    )
    out = tmp_path / "traces"
    scorecard = tmp_path / "scorecard.md"
    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    monkeypatch.setenv("TREINO_EVAL_OUT", str(out))
    monkeypatch.setenv("TREINO_EVAL_MCP_CONFIG", str(config))
    monkeypatch.setenv("TREINO_EVAL_SERVER_CMD", _command(FAKE_MCP))
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", _command(FAKE_CLAUDE))
    code = main([
        "--live", "--client", "claude-code", "--repetitions", "1",
        "--scorecard", str(scorecard),
    ])
    text = scorecard.read_text(encoding="utf-8")
    assert not any(character.isdigit() for character in text)
    assert "notes://" not in text
    assert "Demo Press" not in text
    printed = capsys.readouterr().out
    assert "2500" not in printed
    assert "Demo Press" not in printed
    assert list(out.glob("*.json"))
    assert code in (0, 1)
