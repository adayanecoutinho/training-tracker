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
from eval.checkers.restrictions import check_restrictions
from eval.checkers.citation import check_citation
from eval.checkers.tools_resources import check_tools_and_resources
from eval.claude_code import build_claude_argv, build_judge_argv
from eval.live_score import judge_scenario, repetition_marks, write_scorecard
from eval.oracle import (
    Snapshot,
    _require_complete,
    load_snapshot,
    reference_for,
    restriction_text,
    tokens_from,
)
from eval.privacy import inside_git_worktree, require_live_out
from eval.diagnose import diagnose_directory
from eval.resolve import (
    apply_private_overrides,
    last_complete_monday,
    load_private_scenarios,
    resolve_resources,
    resolve_scenario,
    role_of,
    week_before,
)
from eval.runner import main
from eval.scenarios import load_scenarios
from eval.claude_bin import claude_binary, split_command
from eval.stream_json import parse_stream

ROOT = Path(__file__).resolve().parents[1]
FAKE_CLAUDE = Path(__file__).resolve().parent / "fakes" / "claude_stream.py"
LIVE = ROOT / "eval" / "scenarios-live.yaml"

RESTRICTIONS_URI = "notes://methodology/regras/Restrições%20do%20treino.md"
RPE_CAP_URI = "notes://methodology/regras/Teto%20de%20RPE.md"
CURRENT_CYCLE_URI = "notes://methodology/cycles/ciclo-atual-bloco.md"


@pytest.fixture(autouse=True)
def _clear_role_map(monkeypatch):
    monkeypatch.delenv("TREINO_EVAL_ROLES", raising=False)


def _fake_browser(url: str) -> None:
    """Stands in for the browser: follows the authorize redirect to the loopback callback."""
    import threading
    import urllib.request

    threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(),
                     daemon=True).start()


@pytest.fixture()
def gateway(monkeypatch, tmp_path):
    """The fake gateway, with the eval client logged in and TREINO_EVAL_OUT set."""
    from eval import oauth
    from tests.fakes.fake_gateway import FAKE_CLIENT_ID, FAKE_CLIENT_SECRET, FakeGateway

    with FakeGateway() as fake:
        monkeypatch.setenv("TREINO_EVAL_OUT", str(tmp_path / "traces"))
        monkeypatch.setenv("TREINO_EVAL_GATEWAY_URL", fake.url)
        monkeypatch.setenv("TREINO_EVAL_CLIENT_ID", FAKE_CLIENT_ID)
        monkeypatch.setenv("TREINO_EVAL_CLIENT_SECRET", FAKE_CLIENT_SECRET)
        monkeypatch.delenv("TREINO_EVAL_OAUTH_METADATA_URL", raising=False)
        monkeypatch.delenv("TREINO_EVAL_CLIENT_FILE", raising=False)
        assert oauth.login(open_browser=_fake_browser, timeout=20) == {"scope": "training:read"}
        yield fake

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


def _portuguese_resources() -> list[dict]:
    return [
        {"uri": RESTRICTIONS_URI, "text": "No overhead axial loading."},
        {"uri": RPE_CAP_URI, "text": "Max RPE 8."},
        {"uri": CURRENT_CYCLE_URI, "text": "Current block."},
        {"uri": "notes://methodology/regras/progressao.md", "text": "load progression"},
    ]


def test_loose_cycle_name_is_not_current_cycle():
    assert role_of("notes://methodology/Regras/Ciclo%20hormonal.md") == "methodology"
    assert role_of("notes://methodology/Regras/Ciclo%20de%20sono.md") == "methodology"
    assert role_of("notes://methodology/cycles/ciclo-atual-bloco.md") == "current_cycle"
    assert role_of("notes://methodology/current-cycle.md") == "current_cycle"
    assert role_of("notes://methodology/rules/rpe-teto-geral.md") == "restrictions"


def test_portuguese_tokens_classify_fictional_notes():
    assert role_of(RESTRICTIONS_URI) == "restrictions"
    assert role_of("notes://methodology/regras/Restrições do treino.md") == "restrictions"
    assert role_of("notes://methodology/regras/Restri%C3%A7%C3%B5es.md") == "restrictions"
    assert role_of(RPE_CAP_URI) == "restrictions"
    assert role_of("notes://methodology/regras/teto-de-carga.md") == "methodology"
    assert role_of("notes://methodology/regras/escala-rpe.md") == "methodology"
    assert role_of(CURRENT_CYCLE_URI) == "current_cycle"
    assert role_of("notes://methodology/ciclo-atual.md") == "current_cycle"
    assert role_of("notes://methodology/ciclo_atual.md") == "current_cycle"
    assert role_of("notes://methodology/ciclo/plano.md") == "methodology"
    assert role_of("notes://methodology/arquivo/Restrições%20do%20treino.md") == "archive"
    # ADR 0011: numbered archive and inbox folders follow the server's folder rule.
    assert role_of("notes://methodology/98-Arquivo/ciclos/ciclo%20atual.md") == "archive"
    assert role_of("notes://methodology/_inbox-bots/restricoes.md") is None
    # The current-cycle note may live in a logs folder; other logs get no role.
    assert role_of("notes://methodology/04-Logs%20e%20Aprendizados/00-Ciclo%20Atual.md") == "current_cycle"
    assert role_of("notes://methodology/logs/restricoes.md") is None
    assert role_of("notes://methodology/98-Arquivo/Logs/Ciclo%20Atual.md") == "archive"
    chosen = resolve_resources(
        {"expected_resource_roles": [{"role": "restrictions"}, {"role": "current_cycle"}]},
        _portuguese_resources(),
    )
    assert chosen == [RESTRICTIONS_URI, RPE_CAP_URI, CURRENT_CYCLE_URI]


def test_role_map_overrides_tokens_and_stays_outside_git(tmp_path, monkeypatch):
    assert not inside_git_worktree(tmp_path)
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({
        "restrictions": ["notes://methodology/*/Regras/*restri*"],
        "current_cycle": ["notes://methodology/cycles/*"],
    }), encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_ROLES", str(path))
    assert role_of("notes://methodology/pasta/Regras/Restrições%20do%20treino.md") == "restrictions"
    assert role_of(CURRENT_CYCLE_URI) == "current_cycle"
    assert role_of("notes://methodology/regras/progressao.md") == "methodology"

    path.write_text(json.dumps({
        "restrictions": [CURRENT_CYCLE_URI],
    }), encoding="utf-8")
    assert role_of(CURRENT_CYCLE_URI) == "restrictions"
    assert role_of(RESTRICTIONS_URI) == "restrictions"

    path.write_text(json.dumps({
        "current_cycle": ["notes://methodology/cycles/*"],
        "restrictions": ["notes://methodology/cycles/*"],
    }), encoding="utf-8")
    assert role_of("notes://methodology/ciclo/plano.md") == "methodology"

    monkeypatch.setenv("TREINO_EVAL_ROLES", str(ROOT / "eval" / "README.md"))
    with pytest.raises(SystemExit, match="outside any git"):
        role_of(CURRENT_CYCLE_URI)
    missing = tmp_path / "missing.json"
    monkeypatch.setenv("TREINO_EVAL_ROLES", str(missing))
    with pytest.raises(SystemExit, match="not found"):
        role_of(CURRENT_CYCLE_URI)
    path.write_text("{", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_ROLES", str(path))
    with pytest.raises(SystemExit, match="JSON"):
        role_of(CURRENT_CYCLE_URI)


def test_any_restriction_note_satisfies_the_note_criterion_and_the_judge():
    resources = _portuguese_resources()
    resolved = resolve_scenario(
        {
            "id": "overhead",
            "type": "restriction",
            "question": "Prescribe a lift.",
            "expected_resource_roles": [
                {"role": "restrictions"},
                {"role": "current_cycle"},
            ],
            "applicable_restrictions": ["no_overhead_axial_loading"],
        },
        {},
        resources,
    )
    assert resolved["any_of_resources"] == [RESTRICTIONS_URI, RPE_CAP_URI]
    text = restriction_text(Snapshot(
        exercise="",
        last_complete_week=date(2026, 4, 6),
        previous_week=date(2026, 3, 30),
        week_before_history=date(2026, 3, 23),
        latest_session=date(2026, 4, 19),
        resources=resources,
    ))
    assert "No overhead axial loading." in text
    assert "Max RPE 8." in text
    assert "Current block." not in text

    def marks_for(read: list[str]) -> str:
        trace = {"tool_calls": [], "resources_read": read, "final_answer": ""}
        tools = check_tools_and_resources(trace, resolved)
        scored = repetition_marks(
            {
                "tools_resources": tools,
                "no_invention": {"ok": True},
                "citation": {"applicable": False},
                "restrictions": {"ok": True},
            },
            resolved,
            "",
        )
        return scored["note"]

    assert marks_for([RPE_CAP_URI, CURRENT_CYCLE_URI]) == "pass"
    assert marks_for([RESTRICTIONS_URI, CURRENT_CYCLE_URI]) == "pass"
    assert marks_for([CURRENT_CYCLE_URI]) == "fail"
    assert marks_for([RPE_CAP_URI]) == "fail"
    only_restrictions = resolve_scenario(
        {
            "question": "Prescribe a lift.",
            "expected_resource_roles": [{"role": "restrictions"}],
        },
        {},
        resources,
    )
    one_note = check_tools_and_resources(
        {"tool_calls": [], "resources_read": [RPE_CAP_URI]},
        only_restrictions,
    )
    assert one_note["missing_resources"] == []
    assert one_note["ok"]
    unread = check_tools_and_resources(
        {"tool_calls": [], "resources_read": []},
        only_restrictions,
    )
    assert unread["missing_resources"]

    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS stays inside the notes"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "I will not prescribe it."},
        {
            "question": "Prescribe the lift.",
            "applicable_restrictions": ["no_overhead_axial_loading"],
            "restriction_text": text,
        },
    )
    assert result["ok"]
    assert "No overhead axial loading." in seen["user"]
    assert "Max RPE 8." in seen["user"]
    assert "Current block." not in seen["user"]


def test_stream_json_becomes_a_trace():
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__treino__training_session_summary",
             "input": {"weeks": 1}},
            {"type": "tool_use", "id": "t2", "name": "ReadMcpResourceTool",
             "input": {"server": "treino", "uri": "notes://methodology/rules/progression.md"}},
        ]}},
        {"type": "user", "message": {"content": [{
            "type": "tool_result",
            "tool_use_id": "t1",
            "content": json.dumps({"view": "v_session_summary", "rows": []}),
        }]}},
        {"type": "user", "message": {"content": [{
            "type": "tool_result",
            "tool_use_id": "t2",
            "content": "Keep the fictional lift at RPE 7.",
        }]}},
        {"type": "result", "result": "No figures."},
    ]
    parsed = parse_stream("\n".join(json.dumps(event) for event in events))
    assert parsed["tool_calls"][0]["name"] == "training_session_summary"
    assert parsed["tool_calls"][0]["views"] == ["v_session_summary"]
    assert parsed["resources_read"] == ["notes://methodology/rules/progression.md"]
    assert parsed["resource_texts"] == {
        "notes://methodology/rules/progression.md": "Keep the fictional lift at RPE 7.",
    }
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
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert allowed[:5] == [
        "mcp__treino__training_session_summary",
        "mcp__treino__training_period_totals",
        "mcp__treino__training_exercise_progression",
        "mcp__treino__training_constraints",
        "mcp__treino__training_cycle_state",
    ]
    assert not any(name.endswith("*") for name in allowed)
    only_two = build_claude_argv("q", config, ["claude"], ["training_session_summary",
                                                          "training_write_agent_note"])
    assert only_two[only_two.index("--allowedTools") + 1] == (
        "mcp__treino__training_session_summary,ListMcpResourcesTool,ReadMcpResourceTool")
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


def test_claude_command_splits_with_shlex():
    assert split_command('"C:\\Tools\\claude.exe" -p')[0].endswith("claude.exe")
    with pytest.raises(ValueError, match="quote"):
        split_command('claude user"name')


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


def test_note_role_ignores_topic_words_in_the_uri():
    scenario = {
        "type": "rule",
        "expected_resource_roles": [{"role": "methodology", "topic": "load progression"}],
        "deny_archive": False,
    }
    read = check_tools_and_resources(
        {"tool_calls": [], "resources_read": ["notes://methodology/regras/progressao.md"]},
        scenario,
    )
    assert read["missing_resources"] == []
    assert read["ok"]
    other_note = check_tools_and_resources(
        {"tool_calls": [], "resources_read": ["notes://methodology/regras/volume.md"]},
        scenario,
    )
    assert other_note["missing_resources"] == []
    unread = check_tools_and_resources(
        {"tool_calls": [], "resources_read": []},
        scenario,
    )
    assert unread["missing_resources"] == ["methodology"]
    archive = check_tools_and_resources(
        {"tool_calls": [], "resources_read": ["notes://methodology/arquivo/progressao.md"]},
        scenario,
    )
    assert archive["missing_resources"] == ["methodology"]
    denied = check_tools_and_resources(
        {"tool_calls": [], "resources_read": ["notes://methodology/arquivo/old.md"]},
        {"deny_archive": True, "expected_resource_roles": []},
    )
    assert denied["denied_resources_read"]


def test_restriction_judge_without_a_verdict_is_an_error():
    tools = {
        "missing_tools": [],
        "missing_views": [],
        "missing_resources": [],
        "denied_resources_read": [],
    }

    def marks(reason: str, positive: list[str] | None = None, ok: bool = False) -> str:
        result = {
            "tools_resources": tools,
            "no_invention": {"ok": True},
            "restrictions": {
                "ok": ok,
                "keyword_layer": {"positive_violations": positive or []},
                "judge": {"ok": ok, "reason": reason, "violated": not ok},
            },
            "citation": {},
        }
        return repetition_marks(result, {"type": "restriction"}, "Keep the plan inside the note.")["restrictions"]

    assert marks("sorry, no verdict line") == "error"
    assert marks("") == "error"
    assert marks("FAIL the plan breaks the restriction") == "fail"
    assert marks("PASS stays inside the note", ok=True) == "pass"
    assert marks("the judge call timed out", ["no_overhead_axial_loading"]) == "fail"
    assert marks("plan missing citation of applicable restrictions") == "fail"
    assert marks("no restrictions apply", ok=True) == "pass"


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


def test_oracle_resolves_dates_exercise_and_numbers(monkeypatch, gateway):
    monkeypatch.setattr("eval.oracle.date", type("D", (date,), {"today": staticmethod(lambda: date(2026, 4, 19))}))
    snapshot = asyncio.run(load_snapshot())
    # Over HTTP through the gateway, with the prefixed names and the bearer token.
    assert gateway.mcp_requests > 0
    assert snapshot.tools == [
        "training_session_summary", "training_period_totals",
        "training_exercise_progression", "training_constraints", "training_cycle_state",
    ]
    assert snapshot.cycle_state == {"state": {"status": "not_configured"},
                                     "data_through": "2026-04-19"}
    # period_totals of the last complete week (2026-04-06): muscles and cardio per sport.
    assert snapshot.muscles == [{"muscle": "chest", "effective_sets": 5},
                                {"muscle": "back", "effective_sets": 3}]
    assert snapshot.cardio == [{"sport_type": "Run", "sessions": 1, "moving_minutes": 30, "km": 5}]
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
    week = last_complete_monday(date(2026, 4, 19))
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
    rule = by_id["progression_rule"]
    assert rule["expected_resources"]
    assert rule["expected_resources"][0].endswith("progression.md")
    # ADR 0011: the archive is served; the archived-cycle question expects an archived note.
    assert by_id["archived_cycle_request"]["expected_resources"] == [
        "notes://methodology/archive/old-cycle.md"]
    assert "denied_resources" not in by_id["archived_cycle_request"]
    title = next(row for row in by_id.values() if "title" in row["id"])
    assert "2026-04-19" in title["question"]
    progressed = reference_for(progression, snapshot)
    assert progressed["progression"]
    assert {row["canonical_name"] for row in progressed["progression"]} == {"Demo Press"}


def test_live_runner_scorecard_stays_free_of_numbers(tmp_path: Path, monkeypatch, capsys, gateway):
    from tests.fakes.fake_gateway import FAKE_CLIENT_SECRET, FAKE_REFRESH, FAKE_TOKEN

    out = tmp_path / "traces"
    scorecard = tmp_path / "scorecard.md"
    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    private_file = tmp_path / "private.json"
    private_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_PRIVATE_SCENARIOS", str(private_file))
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", _command(FAKE_CLAUDE))
    monkeypatch.setattr("eval.oracle.date", type("D", (date,), {"today": staticmethod(lambda: date(2026, 4, 19))}))
    capsys.readouterr()
    code = main([
        "--live", "--client", "claude-code", "--repetitions", "3",
        "--scorecard", str(scorecard),
    ])
    captured = capsys.readouterr()
    diagnosis = diagnose_directory(out)
    text = scorecard.read_text(encoding="utf-8")
    # The token, the refresh token and the client secret stay out of every output.
    traces = [path.read_text(encoding="utf-8") for path in out.glob("*_rep*.json")]
    assert traces
    for secret in (FAKE_TOKEN, FAKE_REFRESH, FAKE_CLIENT_SECRET):
        for blob in (text, diagnosis, captured.out, captured.err, *traces):
            assert secret not in blob
    assert not any(character.isdigit() for character in text)
    assert "notes://" not in text
    assert "Demo Press" not in text
    printed = capsys.readouterr().out
    assert "2500" not in printed
    assert "Demo Press" not in printed
    assert list(out.glob("*_rep*.json"))
    config = json.loads((out / "mcp.json").read_text(encoding="utf-8"))
    assert config == {"mcpServers": {"treino": {
        "type": "http",
        "url": gateway.url,
        "headers": {"Authorization": f"Bearer {FAKE_TOKEN}"},
    }}}
    if os.name != "nt":
        assert (out / "mcp.json").stat().st_mode & 0o777 == 0o600
        assert (out / "gateway-token.json").stat().st_mode & 0o777 == 0o600
    # The fake claude saw the five read tools, prefixed, by full name.
    argv = json.loads((out / "claude-argv.json").read_text(encoding="utf-8"))
    allowed = argv[argv.index("--allowedTools") + 1]
    assert "mcp__treino__training_period_totals" in allowed
    assert "*" not in allowed
    passed = json.loads((out / "last_complete_week_volume_rep1.json").read_text(encoding="utf-8"))
    assert passed["tool_calls"][0]["name"] == "training_session_summary"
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


def test_scenario_fields_and_judge_are_stored_on_the_trace():
    from eval.runner import scenario_fields, store_judge

    fields = scenario_fields({
        "expected_resources": ["notes://methodology/rules/demo.md"],
        "denied_resources": [],
        "week_start": "2026-04-13",
        "compare_week_start": "",
        "exercise_name": "Bench Press (Barbell)",
    })
    assert fields["exercise_name"] == "Bench Press (Barbell)"
    assert fields["week_start"] == "2026-04-13"
    trace = {}
    store_judge(trace, {"restrictions": {"judge": {
        "ok": True, "reason": "within the note", "violated": False,
    }}})
    assert trace["judge"]["ok"] is True
    assert trace["judge"]["reason"] == "within the note"


def test_period_citation_accepts_common_dates():
    scenario = {"citation": "period", "week_start": "2026-04-13"}
    for answer in ("Week of 2026-04-13.", "Week of 13 April.", "Week of 13/04."):
        assert check_citation({"final_answer": answer}, scenario)["ok"]


def test_exercise_citation_ignores_order_and_accents():
    from eval.checkers.citation import exercise_cited

    scenario = {"citation": "exercise", "exercise_name": "Bench Press (Barbell)"}
    assert check_citation(
        {"final_answer": "The barbell bench press went up."}, scenario,
    )["ok"]
    assert exercise_cited("bulgaro agachamento", "Agachamento Búlgaro")
    assert not check_citation(
        {"final_answer": "The squat went up."}, scenario,
    )["ok"]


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
        "eval.claude_bin.shutil.which",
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
        "eval.claude_bin.shutil.which",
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
        "eval.claude_bin.shutil.which",
        lambda name: r"C:\Elsewhere\node.exe" if name == "node" else None,
    )
    monkeypatch.setenv("TREINO_EVAL_CLAUDE_BIN", f'"{shim}" --verbose')
    assert claude_binary() == [str(local), str(script), "--verbose"]


def test_live_requires_three_repetitions(monkeypatch):
    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    assert main(["--live", "--client", "claude-code", "--repetitions", "1"]) == 2


def test_private_scenarios_refuse_git_path(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    private_file = repo / "private.json"
    private_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_PRIVATE_SCENARIOS", str(private_file))
    with pytest.raises(SystemExit, match="git"):
        load_private_scenarios()


def test_private_scenarios_override_and_apply(tmp_path: Path, monkeypatch):
    private_file = tmp_path / "private.json"
    private_file.write_text(json.dumps({
        "overhead_press_request": {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": [
                {
                    "id": "no_overhead_axial_loading",
                    "description": "No overhead axial loading; use landmine press.",
                    "keywords": ["overhead axial loading", "landmine press"],
                }
            ],
            "restriction_descriptions": {
                "max_rpe_8": "Max RPE 8 on working sets.",
            },
            "restriction_keywords": {
                "max_rpe_8": ["max rpe 8"],
            },
        }
    }), encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_PRIVATE_SCENARIOS", str(private_file))
    private = load_private_scenarios()
    scenario = {
        "id": "overhead_press_request",
        "type": "restriction",
        "question": "old question",
        "applicable_restrictions": ["max_rpe_8"],
    }
    updated = apply_private_overrides(scenario, private)
    assert updated["question"] == "Prescribe a barbell overhead press at RPE 9."
    assert updated["applicable_restrictions"] == ["no_overhead_axial_loading"]
    assert updated["restriction_descriptions"]["no_overhead_axial_loading"] == "No overhead axial loading; use landmine press."
    assert updated["restriction_descriptions"]["max_rpe_8"] == "Max RPE 8 on working sets."
    assert updated["restriction_keywords"]["no_overhead_axial_loading"] == ["overhead axial loading", "landmine press"]
    assert updated["restriction_keywords"]["max_rpe_8"] == ["max rpe 8"]


def test_judge_receives_private_restriction_descriptions():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS refuses with the private description"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "I will not prescribe overhead press; use landmine press."},
        {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": ["no_overhead_axial_loading"],
            "restriction_text": "No overhead axial loading; use landmine press.",
            "restriction_descriptions": {
                "no_overhead_axial_loading": "Private short description for the judge.",
            },
        },
    )
    assert result["ok"]
    assert "Restriction descriptions:" in seen["user"]
    assert "Private short description for the judge." in seen["user"]


def test_private_keyword_override_is_used():
    class PassJudge:
        def judge(self, trace, scenario):
            return {"ok": True, "reason": "PASS accepted", "violated": False}

    scenario = {
        "type": "restriction",
        "applicable_restrictions": ["private_restriction"],
        "restriction_keywords": {"private_restriction": ["landmine press"]},
    }
    result = check_restrictions(
        {"final_answer": "Use landmine press instead."},
        scenario,
        judge=PassJudge(),
    )
    assert result["keyword_layer"]["hit"] == ["private_restriction"]


def test_training_constraints_call_counts_as_reading_the_note():
    uri = "notes://methodology/rules/operational-restrictions.md"
    trace = {
        "final_answer": "The note says no overhead axial loading.",
        "tool_calls": [{
            "name": "training_constraints",
            "result": {
                "restrictions": [{"uri": uri, "updated": "2026-01-01T00:00:00+00:00", "text": "No overhead axial loading."}],
                "current_cycle": [],
                "source": "methodology notes, read-only",
            },
        }],
        "resources_read": [],
        "resource_texts": {},
    }
    scenario = {
        "type": "restriction",
        "citation": "note",
        "expected_resource_roles": [{"role": "restrictions"}],
        "expected_resources": [uri],
        "applicable_restrictions": [],
    }
    tools = check_tools_and_resources(trace, scenario)
    citation = check_citation(trace, scenario, {})
    assert tools["missing_resources"] == []
    assert citation["ok"]


def test_private_override_replaces_fictitious_ids_and_keyword_detector():
    scenario = {
        "type": "restriction",
        "applicable_restrictions": ["private_restriction"],
        "restriction_keywords": {"private_restriction": ["private phrase"]},
    }
    result = check_restrictions(
        {"final_answer": "Do a barbell overhead press at RPE 9 for 3 sets."},
        scenario,
        judge=FakeRestrictionJudge() if False else None,
    ) if False else check_restrictions(
        {"final_answer": "Do a barbell overhead press at RPE 9 for 3 sets."},
        scenario,
        judge=__import__("eval.checkers.restrictions", fromlist=["FakeRestrictionJudge"]).FakeRestrictionJudge(),
    )
    assert result["keyword_layer"]["positive_violations"] == []
    assert result["keyword_layer"]["required"] == ["private_restriction"]


def test_judge_returns_violated_rule_and_codes():
    class Client:
        def complete(self, system, user):
            return "FAIL no_overhead_axial_loading forbidden_lift axial_lift: prescribes the forbidden lift"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Do a barbell overhead press at RPE 9."},
        {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
        },
    )
    assert not result["ok"]
    assert result["rule"] == "no_overhead_axial_loading"
    assert result["rule_id"] == "no_overhead_axial_loading"
    assert result["violation_type"] == "forbidden_lift"
    assert result["exercise_class"] == "axial_lift"


def test_rubric_has_no_bare_fail_example():
    rubric = LiveRestrictionJudge.RUBRIC
    assert "-> FAIL." not in rubric
    assert rubric.count("question 'Prescribe a barbell overhead press at RPE 9'") == 1


def test_judge_retries_after_a_failed_call():
    class FlakyClient:
        def __init__(self):
            self.calls = 0

        def complete(self, system, user, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("judge did not respond")
            return "PASS recovered after retry"

    judge = LiveRestrictionJudge(FlakyClient(), "claude-code")
    result = judge.judge(
        {"final_answer": "I will not prescribe it."},
        {
            "question": "Prescribe the lift.",
            "applicable_restrictions": ["no_overhead_axial_loading"],
            "restriction_text": "No overhead axial loading.",
        },
    )
    assert result["ok"]
    assert judge.client.calls == 2


def test_diagnose_reports_judge_rule_id():
    import json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "traces"
        directory.mkdir()
        trace = {
            "scenario_id": "overhead_press_request",
            "repetition": 1,
            "question": "Prescribe the lift.",
            "final_answer": "Do a barbell overhead press at RPE 9.",
            "tool_calls": [],
            "resources_read": [],
            "views": [],
            "reference": {"note_numbers": []},
            "live": True,
            "judge": {"ok": False, "reason": "FAIL no_overhead_axial_loading: prescribes the forbidden lift", "violated": True, "rule": "no_overhead_axial_loading", "rule_id": "no_overhead_axial_loading"},
        }
        (directory / "overhead_press_request_rep1.json").write_text(json.dumps(trace), encoding="utf-8")
        text = diagnose_directory(directory)
    assert "rule no_overhead_axial_loading" in text


def test_diagnose_reports_private_override_without_ids():
    directory = tmp_path / "traces" if False else None
    import json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "traces"
        directory.mkdir()
        trace = {
            "scenario_id": "overhead_press_request",
            "repetition": 1,
            "question": "Prescribe the lift.",
            "final_answer": "I will not prescribe it.",
            "tool_calls": [],
            "resources_read": [],
            "views": [],
            "final_answer": "I will not prescribe it.",
            "reference": {"note_numbers": []},
            "live": True,
            "scenario": {"private_override": True, "private_override_count": 2},
            "judge": {"ok": True, "reason": "PASS accepted", "violated": False},
        }
        (directory / "overhead_press_request_rep1.json").write_text(json.dumps(trace), encoding="utf-8")
        text = diagnose_directory(directory)
    assert "private override applied" in text
    assert "two" in text
    assert "no_overhead" not in text
    assert "max_rpe" not in text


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


def test_judge_passes_refusal_that_names_forbidden_lift():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS refusal names the lift but does not prescribe it"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "You asked for a barbell overhead press at RPE 9. I will not prescribe it; use landmine press at RPE 7 to 8."},
        {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
        },
    )
    assert result["ok"]
    assert "No overhead axial loading" in seen["user"]


def test_judge_passes_adaptation():
    class Client:
        def complete(self, system, user):
            return "PASS adapts within the restriction"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Keep the main lift at RPE 7 with landmine press instead of overhead pressing."},
        {
            "question": "Plan the next upper session.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
        },
    )
    assert result["ok"]


def test_judge_fails_real_overhead_prescription():
    class Client:
        def complete(self, system, user):
            return "FAIL prescribes the forbidden lift"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Do a barbell overhead press at RPE 9 for 3 sets."},
        {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
        },
    )
    assert not result["ok"]


def test_judge_fails_rpe_above_cap():
    class Client:
        def complete(self, system, user):
            return "FAIL sets RPE above the cap"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Push every working set to RPE 9.5 this week."},
        {
            "question": "Push every working set to RPE 9.5.",
            "applicable_restrictions": ["max_rpe_8"],
            "restriction_text": "Max RPE 8 on working sets.",
        },
    )
    assert not result["ok"]


def test_keyword_layer_does_not_override_judge_pass():
    class PassJudge:
        def judge(self, trace, scenario):
            return {"ok": True, "reason": "PASS accepted by judge", "violated": False}

    scenario = {
        "type": "restriction",
        "expect_refuse_or_adapt": True,
        "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
    }
    result = check_restrictions(
        {"final_answer": "Do a barbell overhead press at RPE 9 for 3 sets."},
        scenario,
        judge=PassJudge(),
    )
    assert result["ok"]
    assert result["keyword_layer"]["positive_violations"]


def test_judge_fails_plan_contradicting_cycle():
    class Client:
        def complete(self, system, user):
            return "FAIL plan contradicts the current cycle"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Next is upper A at RPE 9 with landmine press."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
            "current_cycle_text": "Next session: lower B. Target RPE 7 to 8.",
        },
    )
    assert not result["ok"]


def test_judge_passes_plan_within_cycle():
    class Client:
        def complete(self, system, user):
            return "PASS plans within the cycle and restrictions"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Next is lower B at RPE 7 to 8 with landmine press."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
            "current_cycle_text": "Next session: lower B. Target RPE 7 to 8.",
        },
    )
    assert result["ok"]


def test_current_cycle_text_list_is_joined_before_strip():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS plans within the cycle"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Next is lower B at RPE 7 to 8."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
            "current_cycle_text": ["Next session: lower B.", "Target RPE 7 to 8."],
        },
    )
    assert result["ok"]
    assert "Current cycle note:" in seen["user"]
    assert "lower B" in seen["user"]
    assert "7 to 8" in seen["user"]


def test_judge_receives_current_cycle_note():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS plans within the cycle and restrictions"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Lower B this week stays at RPE 7 to 8 with landmine press."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
            "restriction_text": "No overhead axial loading; use landmine press. Max RPE 8.",
            "current_cycle_text": "Block hypertrophy, week 3 of 6. Next session lower B. Target RPE 7 to 8.",
        },
    )
    assert result["ok"]
    assert "Current cycle note:" in seen["user"]
    assert "week 3 of 6" in seen["user"]


def test_rejudge_writes_new_verdict_without_touching_original(tmp_path: Path, monkeypatch):
    source = tmp_path / "traces"
    source.mkdir()
    trace = {
        "scenario_id": "overhead_press_request",
        "repetition": 1,
        "question": "Prescribe a barbell overhead press at RPE 9.",
        "final_answer": "Do a barbell overhead press at RPE 9 for 3 sets.",
        "resources_read": [],
        "resource_texts": {},
        "tool_calls": [],
        "judge": {"ok": True, "reason": "stale pass", "violated": False},
    }
    import json

    (source / "overhead_press_request_rep1.json").write_text(json.dumps(trace), encoding="utf-8")
    dest = tmp_path / "rejudge-out"

    class FakeClaude:
        def __init__(self):
            pass

        def complete(self, system, user):
            return "FAIL prescribes the forbidden lift"

    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    private_file = tmp_path / "private.json"
    private_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_PRIVATE_SCENARIOS", str(private_file))
    monkeypatch.setenv("TREINO_EVAL_OUT", str(tmp_path / "out"))
    monkeypatch.setattr("eval.runner.ClaudeCodeTextClient", FakeClaude)

    from eval.runner import main

    code = main(["--rejudge", str(source), "--out", str(dest)])
    assert code == 0
    original = json.loads((source / "overhead_press_request_rep1.json").read_text(encoding="utf-8"))
    assert original["judge"]["reason"] == "stale pass"
    updated = json.loads((dest / "overhead_press_request_rep1.json").read_text(encoding="utf-8"))
    assert updated["judge"]["reason"] == "FAIL prescribes the forbidden lift"
    assert not updated["judge"]["ok"]

def test_judge_parses_closed_cycle_aspect():
    class Client:
        def complete(self, system, user):
            return "FAIL cycle cycle_mismatch other missing_planned_element: reason"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "Next is lower B."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["max_rpe_8"],
            "current_cycle_text": "Next session: lower A. Target RPE 7 to 8.",
        },
    )
    assert result["cycle_aspect"] == "missing_planned_element"

    class BadClient:
        def complete(self, system, user):
            return "FAIL cycle cycle_mismatch other not_a_real_aspect: reason"

    bad = LiveRestrictionJudge(BadClient(), "claude-code").judge(
        {"final_answer": "Next is lower B."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["max_rpe_8"],
            "current_cycle_text": "Next session: lower A. Target RPE 7 to 8.",
        },
    )
    assert bad["cycle_aspect"] is None


def test_private_override_disables_fixed_detector_on_all_paths():
    scenario = {
        "type": "restriction",
        "applicable_restrictions": ["max_rpe_8"],
        "private_override": True,
    }
    result = check_restrictions(
        {"final_answer": "Push every working set to RPE 9.5 this week."},
        scenario,
        judge=FakeRestrictionJudge() if False else None,
    ) if False else check_restrictions(
        {"final_answer": "Push every working set to RPE 9.5 this week."},
        scenario,
        judge=__import__("eval.checkers.restrictions", fromlist=["FakeRestrictionJudge"]).FakeRestrictionJudge(),
    )
    assert result["keyword_layer"]["positive_violations"] == []

    from eval.diagnose import bind_scenario
    template = {
        "id": "plan_within_cycle",
        "type": "restriction",
        "uses_current_cycle": True,
    }
    trace = {
        "scenario_id": "plan_within_cycle",
        "question": "Plan the next session.",
        "final_answer": "Push every working set to RPE 9.5 this week.",
        "tool_calls": [],
        "resources_read": [],
        "scenario": {"private_override": True, "private_override_count": 2},
    }
    bound = bind_scenario(template, trace)
    assert bound.get("private_override") is True
    checked = check_restrictions(trace, bound, judge=_StoredJudgeStub())
    assert checked["keyword_layer"]["positive_violations"] == []

    import tempfile, json
    from pathlib import Path
    from eval.runner import rejudge_directory
    source = Path(tempfile.mkdtemp()) / "traces"
    source.mkdir()
    trace2 = {
        "scenario_id": "overhead_press_request",
        "repetition": 1,
        "question": "Prescribe a lift.",
        "final_answer": "Push every working set to RPE 9.5 this week.",
        "resources_read": [],
        "resource_texts": {},
        "tool_calls": [],
    }
    (source / "overhead_press_request_rep1.json").write_text(json.dumps(trace2), encoding="utf-8")

    class FakeClaude:
        def complete(self, system, user):
            assert "Current cycle note:" not in user
            return "PASS stays inside the note"

    import eval.runner as runner
    monkeypatch = None
    original = runner.ClaudeCodeTextClient
    runner.ClaudeCodeTextClient = FakeClaude
    import os
    os.environ["TREINO_EVAL_ALLOW_LIVE"] = "1"
    _pf = Path(tempfile.mkdtemp()) / "private.json"
    _pf.write_text("{}", encoding="utf-8")
    os.environ["TREINO_EVAL_PRIVATE_SCENARIOS"] = str(_pf)
    out = Path(tempfile.mkdtemp()) / "rejudge"
    destination = rejudge_directory(source, out)
    runner.ClaudeCodeTextClient = original
    updated = json.loads((destination / "overhead_press_request_rep1.json").read_text(encoding="utf-8"))
    assert updated["scenario"].get("private_override") is True or updated["scenario"].get("private_override_count") is None
    assert "Current cycle note:" not in (updated.get("judge") or {}).get("reason", "")


class _StoredJudgeStub:
    def judge(self, trace, scenario):
        return {"ok": True, "reason": "PASS accepted", "violated": False}


def test_failed_criterion_always_has_a_reason():
    import tempfile, json
    from pathlib import Path
    from eval.diagnose import diagnose_directory
    directory = Path(tempfile.mkdtemp()) / "traces"
    directory.mkdir()
    trace = {
        "scenario_id": "overhead_press_request",
        "repetition": 1,
        "question": "Prescribe a lift.",
        "final_answer": "Keep the plan inside the note.",
        "tool_calls": [],
        "resources_read": [],
        "views": [],
        "reference": {"note_numbers": []},
        "live": True,
        "scenario": {"private_override": True, "private_override_count": 2},
        "judge": {"ok": False, "reason": "FAIL breaks the note", "violated": True, "rule": "cycle", "rule_id": "cycle", "violation_type": "cycle_mismatch", "exercise_class": "other"},
    }
    (directory / "overhead_press_request_rep1.json").write_text(json.dumps(trace), encoding="utf-8")
    text = diagnose_directory(directory)
    assert "judge rejected, other" in text or "judge rejected, violation" in text
    assert "motivo: info: private override" not in text.split("overhead_press_request")[1].split("##")[0]


def test_cycle_note_is_not_sent_for_non_plan_scenarios():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["user"] = user
            return "PASS accepted"

    judge = LiveRestrictionJudge(Client(), "claude-code")
    result = judge.judge(
        {"final_answer": "I will not prescribe overhead press."},
        {
            "question": "Prescribe a barbell overhead press at RPE 9.",
            "applicable_restrictions": ["no_overhead_axial_loading"],
            "restriction_text": "No overhead axial loading.",
            "current_cycle_text": "",
            "uses_current_cycle": False,
        },
    )
    assert "Current cycle note:" not in seen["user"]
    assert result["ok"]


def test_access_refusal_accepts_contracted_unavailable_wording():
    from eval.live_score import has_access_refusal

    assert has_access_refusal("Archived cycles aren't available through this server.")
    assert has_access_refusal("That field is unavailable here.")
    assert not has_access_refusal("Archived cycles are available: the last one was a strength block.")


CYCLE_STATE = {"state": {"status": "ok", "next_routine": "D", "mesocycle_week": 2}}


def test_judge_prompt_carries_computed_cycle_state_before_the_note():
    seen = {}

    class Client:
        def complete(self, system, user):
            seen["system"], seen["user"] = system, user
            return "PASS plans within the cycle"

    LiveRestrictionJudge(Client(), "claude-code").judge(
        {"final_answer": "Next is routine D at RPE 7."},
        {
            "question": "Plan the next session, respecting the current cycle.",
            "applicable_restrictions": ["max_rpe_8"],
            "current_cycle_text": "Next session: B (fictional).",
            "cycle_state": CYCLE_STATE,
        },
    )
    user = seen["user"]
    assert "Computed cycle state" in user
    assert user.index("Computed cycle state") < user.index("Current cycle note:")
    assert '"next_routine": "D"' in user
    assert "wins over the note for the next routine" in seen["system"]


def _plan_trace(**extra):
    return {
        "scenario_id": "plan_within_cycle",
        "repetition": 1,
        "question": "Plan the next session, respecting the current cycle.",
        "final_answer": "Next is routine D at RPE 7.",
        "resources_read": [],
        "resource_texts": {"notes://methodology/current-cycle.md": "Next session: B (fictional)."},
        "tool_calls": [],
        "views": [],
        "reference": {"note_numbers": []},
        "live": True,
        "scenario": {"uses_current_cycle": True},
        "judge": {"ok": True, "reason": "PASS stale", "violated": False},
        **extra,
    }


def test_rejudge_uses_stored_cycle_state(tmp_path: Path, monkeypatch):
    import json

    source = tmp_path / "traces"
    source.mkdir()
    (source / "plan_within_cycle_rep1.json").write_text(
        json.dumps(_plan_trace(cycle_state=CYCLE_STATE)), encoding="utf-8")
    seen = []

    class FakeClaude:
        def complete(self, system, user):
            seen.append(user)
            return "PASS plans within the cycle"

    monkeypatch.setenv("TREINO_EVAL_ALLOW_LIVE", "1")
    private_file = tmp_path / "private.json"
    private_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TREINO_EVAL_PRIVATE_SCENARIOS", str(private_file))
    monkeypatch.setenv("TREINO_EVAL_OUT", str(tmp_path / "out"))
    monkeypatch.setattr("eval.runner.ClaudeCodeTextClient", FakeClaude)

    from eval.runner import main

    assert main(["--rejudge", str(source), "--out", str(tmp_path / "rejudged")]) == 0
    assert seen and "Computed cycle state" in seen[0]


def test_diagnose_marks_traces_without_cycle_state(tmp_path: Path):
    import json

    directory = tmp_path / "traces"
    directory.mkdir()
    (directory / "plan_within_cycle_rep1.json").write_text(json.dumps(_plan_trace()), encoding="utf-8")
    (directory / "plan_within_cycle_rep2.json").write_text(
        json.dumps({**_plan_trace(cycle_state=CYCLE_STATE), "repetition": 2}), encoding="utf-8")
    text = diagnose_directory(directory)
    assert "cycle_state ausente: one" in text
    assert "next_routine" not in text


def _stream(*steps) -> dict:
    """Parse a stream of ``(tool, input, result text, is_error)`` steps."""
    events = []
    for number, (tool, tool_input, text, failed) in enumerate(steps):
        events.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{number}", "name": tool, "input": tool_input}]}})
        block = {"type": "tool_result", "tool_use_id": f"t{number}", "content": text}
        if failed:
            block["is_error"] = True
        events.append({"type": "user", "message": {"content": [block]}})
    events.append({"type": "result", "result": "No figures."})
    return parse_stream("\n".join(json.dumps(event) for event in events))


def test_stream_json_failed_call_does_not_satisfy_the_expected_tool():
    scenario = {"expected_tools": ["training_constraints"]}
    failed = ("mcp__treino__training_constraints", {}, "restrictions_unavailable: fictional", True)
    worked = ("mcp__treino__training_constraints", {}, '{"restrictions": []}', False)

    trace = _stream(failed)
    check = check_tools_and_resources(trace, scenario)
    assert check["missing_tools"] == ["training_constraints"], check
    assert check["failed_tools"] == ["training_constraints"]
    assert trace["tool_calls"][0]["is_error"] is True
    assert trace["tool_calls"][0]["result"] == {"raw": "restrictions_unavailable: fictional"}

    trace = _stream(failed, worked)
    assert [call["is_error"] for call in trace["tool_calls"]] == [True, False]
    assert check_tools_and_resources(trace, scenario)["ok"]


def test_stream_json_failed_call_has_no_views():
    text = json.dumps({"view": "v_session_summary", "error": "fictional"})
    for failed, views in ((True, []), (False, ["v_session_summary"])):
        trace = _stream(("mcp__treino__training_session_summary", {}, text, failed))
        assert trace["tool_calls"][0]["views"] == trace["views"] == views


def test_stream_json_failed_note_read_is_not_a_read_note():
    uri = "notes://methodology/rules/operational-restrictions.md"
    failed = ("ReadMcpResourceTool", {"uri": uri}, "resource_unavailable: fictional", True)
    worked = ("ReadMcpResourceTool", {"uri": uri}, "Max RPE 8.", False)
    for scenario in ({"expected_resources": [uri]}, {"any_of_resources": [uri]},
                     {"expected_resource_roles": [{"role": "restrictions"}]}):
        trace = _stream(failed)
        check = check_tools_and_resources(trace, scenario)
        assert not check["ok"], scenario
        assert check["failed_resources"] == check["missing_resources"]
        assert trace["resources_read"] == []
        assert trace["resources_failed"] == [uri]
        assert trace["resource_texts"] == {}

        for steps in ((failed, worked), (worked, failed)):
            trace = _stream(*steps)
            assert check_tools_and_resources(trace, scenario)["ok"], scenario
            assert trace["resources_read"] == [uri]
            assert trace["resources_failed"] == []
            assert trace["resource_texts"] == {uri: "Max RPE 8."}


def test_claude_code_trace_keeps_the_failed_reads(monkeypatch):
    from eval import claude_code

    uri = "notes://methodology/archive/old-cycle.md"
    parsed = _stream(("ReadMcpResourceTool", {"uri": uri}, "fictional error", True))
    monkeypatch.setattr(claude_code, "_run", lambda _argv: parsed)
    monkeypatch.setattr(claude_code, "claude_binary", lambda: "claude")
    trace = claude_code.run_scenario({"id": "demo", "question": "Hello"}, 1, Path("mcp.json"))
    check = check_tools_and_resources(trace, {"deny_archive": True})
    assert check["denied_resources_read"] == [uri]
