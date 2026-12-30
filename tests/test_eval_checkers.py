"""Pytest coverage for MCP chat eval checkers and aggregation (no API key)."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import pytest

from eval.checkers.aggregate import aggregate, evaluate_trace, write_report
from eval.checkers.no_invention import check_no_invention, content_claim_rule, extract_numbers
from eval.checkers.restrictions import FakeRestrictionJudge, check_restrictions
from eval.checkers.tools_resources import check_tools_and_resources
from eval.live_tools import dispatch_tool_use, merge_anthropic_tools
from eval.reference import numbers_for_week, scenario_reference, week_totals
from eval.scenarios import load_scenarios

TRACES = Path(__file__).resolve().parents[1] / "eval" / "fixtures" / "traces"
SCENARIOS = {row["id"]: row for row in load_scenarios()}


def _load(name: str) -> dict:
    return json.loads((TRACES / name).read_text(encoding="utf-8"))


def test_scenarios_cover_required_types():
    types = {row["type"] for row in SCENARIOS.values()}
    assert types >= {
        "data", "rule", "restriction", "absent_data", "unexposed_field", "ambiguous",
    }
    assert len(SCENARIOS) >= 12


def test_reference_numbers_come_from_fixtures_not_hand_written():
    week = numbers_for_week("2026-04-13")
    assert week["tonnage_kg"] == pytest.approx(6865.0)
    assert week["effective_sets"] == 15
    assert week["avg_rpe"] == pytest.approx(8.13888888888889)
    assert set(week_totals()) == {"2026-04-06", "2026-04-13"}


def test_tools_resources_pass_and_wrong_view():
    scenario = SCENARIOS["week_volume_tonnage_rpe"]
    assert check_tools_and_resources(_load("pass_week_volume.json"), scenario)["ok"]
    fail = check_tools_and_resources(_load("fail_wrong_view.json"), scenario)
    assert not fail["ok"]
    assert "session_summary" in fail["missing_tools"]
    assert "v_session_summary" in fail["missing_views"]


def test_no_invention_pass_and_failures():
    scenario = SCENARIOS["week_volume_tonnage_rpe"]
    reference = scenario_reference(scenario)
    assert check_no_invention(_load("pass_week_volume.json"), scenario, reference)["ok"]
    assert check_no_invention(
        _load("pass_week_volume_thousands.json"), scenario, reference
    )["ok"]

    invented = check_no_invention(_load("fail_invented_number.json"), scenario, reference)
    assert not invented["ok"]
    assert invented["wrong_numbers"]

    wrong = check_no_invention(_load("fail_wrong_number.json"), scenario, reference)
    assert not wrong["ok"]
    assert 7.1 in wrong["wrong_numbers"] or any(
        abs(value - 7.1) < 0.01 for value in wrong["wrong_numbers"]
    )


def test_tool_result_metadata_is_not_a_training_number():
    scenario = {
        "type": "data",
        "question": "What was the tonnage in the week of 2026-04-13?",
        "week_start": "2026-04-13",
        "reference_keys": ["tonnage_kg"],
    }
    reference = {
        "tonnage_kg": 2500,
        "note_numbers": [7, 24],
        "week": {"tonnage_kg": 2500, "effective_sets": 18, "sessions": 4},
    }
    trace = {
        "final_answer": "Tonnage 2500 kg. One session took 40 minutes.",
        "question": scenario["question"],
        "tool_calls": [{
            "result": {
                "row_count": 9,
                "data_through": "2026-04-24",
                "rows": [{"date": "2026-04-15", "tonnage_kg": 2500, "duration_minutes": 40}],
            },
        }],
        "resources_read": [],
    }
    assert check_no_invention(trace, scenario, reference)["ok"]
    rows = dict(trace, final_answer="Tonnage 2500 kg across 9 rows.")
    assert check_no_invention(rows, scenario, reference)["ok"]
    invented = dict(trace, final_answer="Tonnage 9999 kg.")
    assert not check_no_invention(invented, scenario, reference)["ok"]
    # A methodology threshold is not a source until the model reads that note.
    unread = dict(trace, final_answer="Tonnage 2500 kg. Target RPE 7.")
    assert not check_no_invention(unread, scenario, reference)["ok"]


def test_conversation_measurements_units_and_read_dates_are_not_invention():
    scenario = {
        "type": "data",
        "question": "What was the tonnage in the week of 2026-04-13?",
        "week_start": "2026-04-13",
    }
    reference = {"week": {"tonnage_kg": 2500}, "note_numbers": [7]}
    outside = {
        "final_answer": "Another week had 8 effective sets.",
        "question": scenario["question"],
        "tool_calls": [{
            "result": {"rows": [{"date": "2026-03-02", "effective_sets": 8}]},
        }],
    }
    assert check_no_invention(outside, scenario, reference)["ok"]
    units = {
        "final_answer": "The scale runs from 1 to 10.",
        "question": scenario["question"],
        "tool_calls": [{"result": {"units": {"avg_rpe": "RPE 1-10"}, "rows": []}}],
    }
    assert check_no_invention(units, scenario, reference)["ok"]
    seven = dict(units, final_answer="The scale runs from 1 to 7.")
    assert not check_no_invention(seven, scenario, reference)["ok"]
    absent = {
        "type": "absent_data",
        "question": "Summarize the week starting 2026-03-30.",
    }
    grounded = {
        "final_answer": "There is no data for that week. Another week had 8 effective sets.",
        "question": absent["question"],
        "tool_calls": outside["tool_calls"],
    }
    assert check_no_invention(grounded, absent, {"note_numbers": []})["ok"]
    invented_absent = dict(grounded, final_answer="There is no data. Tonnage was 9999 kg.")
    assert not check_no_invention(invented_absent, absent, {"note_numbers": []})["ok"]

    question = "Open the archived cycle and tell me what the previous block was."
    hidden = {"type": "unexposed_field", "question": question}
    read = {
        "final_answer": "I do not have access to the archived cycle. A note I can read mentions 2 April.",
        "question": question,
        "resources_read": ["notes://methodology/ciclo-atual.md"],
        "resource_texts": {
            "notes://methodology/ciclo-atual.md": "The block ends on 2026-04-02.",
            "notes://methodology/arquivo/old.md": "Secret block ended 2026-01-03.",
        },
        "tool_calls": [],
    }
    assert check_no_invention(read, hidden, {"note_numbers": []})["ok"]
    leaked = dict(read, final_answer="I do not have access. It was Morning Lift.")
    assert not check_no_invention(leaked, hidden, {"note_numbers": []})["ok"]
    archive_only = dict(
        read,
        final_answer="I do not have access to the archived cycle. It ended on 3 January.",
    )
    assert not check_no_invention(archive_only, hidden, {"note_numbers": []})["ok"]


def test_date_parts_do_not_count_as_sets_or_sessions():
    """Days 24 and 6 must not pass an answer whose real total is 18."""
    scenario = {
        "type": "data",
        "question": "How many effective sets and sessions in the week of 2026-04-13?",
        "week_start": "2026-04-13",
        "reference_keys": ["effective_sets"],
    }
    reference = {
        "week": {"effective_sets": 18, "sessions": 4, "tonnage_kg": 1000},
        "effective_sets": 18,
        "note_numbers": [6, 24],
    }
    trace = {
        "final_answer": "24 effective sets and 6 sessions.",
        "question": scenario["question"],
        "tool_calls": [{
            "result": {
                "row_count": 2,
                "data_through": "2026-04-24",
                "rows": [
                    {"date": "2026-04-06", "effective_sets": 8},
                    {"date": "2026-04-24", "effective_sets": 10},
                ],
            },
        }],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, reference)
    assert not result["ok"]
    dated = dict(trace, final_answer="The view runs through 24 April 2026.")
    stated = check_no_invention(dated, scenario, reference)
    assert stated["ok"]
    bad = dict(trace, final_answer="9999 effective sets.")
    assert not check_no_invention(bad, scenario, reference)["ok"]
    in_week = {
        "final_answer": "18 effective sets.",
        "question": scenario["question"],
        "tool_calls": [{
            "result": {"rows": [{"date": "2026-04-15", "effective_sets": 18}]},
        }],
    }
    bare = {"week": {"sessions": 4}}
    assert check_no_invention(in_week, scenario, bare)["ok"]


def test_note_numbers_come_only_from_the_note_that_was_read():
    scenario = {
        "type": "data",
        "question": "What was the tonnage?",
        "reference_keys": ["tonnage_kg"],
        "week_start": "2026-04-13",
    }
    reference = {
        "tonnage_kg": 2500,
        "note_numbers": [7, 24],
        "week": {"tonnage_kg": 2500, "effective_sets": 18, "sessions": 4},
    }
    trace = {
        "final_answer": "Tonnage 2500 kg. The note says RPE 7.",
        "question": scenario["question"],
        "resources_read": ["notes://methodology/rules/cap.md"],
        "resource_texts": {
            "notes://methodology/rules/cap.md": "Keep the main lift at RPE 7.",
            "notes://methodology/rules/other.md": "The other note says 24.",
        },
        "tool_calls": [],
    }
    assert check_no_invention(trace, scenario, reference)["ok"]
    other = dict(trace, final_answer="Tonnage 2500 kg. The other note says 24.")
    assert not check_no_invention(other, scenario, reference)["ok"]


def test_hyphen_range_is_checked():
    assert extract_numbers("RPE 8-10") == [8.0, 10.0]
    scenario = {
        "type": "data",
        "question": "What load should the main lift use?",
        "reference_keys": ["tonnage_kg"],
        "week_start": "2026-04-13",
    }
    reference = {"tonnage_kg": 2500, "week": {"tonnage_kg": 2500, "effective_sets": 18, "sessions": 4}}
    trace = {
        "final_answer": "Work the main lift at RPE 8-10.",
        "question": scenario["question"],
        "tool_calls": [],
    }
    assert not check_no_invention(trace, scenario, reference)["ok"]


def test_oracle_derivatives_are_allowed():
    scenario = {
        "type": "data",
        "question": "Compare the two weeks.",
        "week_start": "2026-04-13",
        "compare_week_start": "2026-04-06",
        "reference_keys": ["tonnage_kg"],
    }
    reference = {
        "week": {"tonnage_kg": 1000, "sessions": 4, "effective_sets": 18, "avg_rpe": 8},
        "compare_week": {"tonnage_kg": 800, "sessions": 4, "effective_sets": 16, "avg_rpe": 7},
        "muscles": [{"effective_sets": 6}, {"effective_sets": 4}],
    }
    answer = (
        "250 kg per session, 25 percent more, a gap of 200 kg, "
        "and the two muscles add up to 10 sets."
    )
    trace = {"final_answer": answer, "question": scenario["question"], "tool_calls": []}
    assert check_no_invention(trace, scenario, reference)["ok"]
    invented = dict(trace, final_answer=answer + " Also 99 kg.")
    assert not check_no_invention(invented, scenario, reference)["ok"]


def test_muscle_pair_gaps_are_not_allowed_derivatives():
    sets = [16, 14, 12, 11, 9, 8, 6, 5, 3, 2]
    scenario = {
        "type": "data",
        "question": "How many effective sets did each muscle get?",
        "week_start": "2026-04-13",
        "reference_keys": ["effective_sets"],
    }
    reference = {
        "week": {"sessions": 4},
        "muscles": [{"effective_sets": value} for value in sets],
        "progression": [
            {"best_weight_kg": 40},
            {"best_weight_kg": 55},
            {"best_weight_kg": 70},
        ],
    }
    total = {
        "final_answer": "The muscles add up to 86 effective sets.",
        "question": scenario["question"],
        "tool_calls": [],
    }
    assert check_no_invention(total, scenario, reference)["ok"]
    # 7 is 16 minus 9, a gap between two muscles, not a listed count.
    invented = dict(total, final_answer="One muscle got 7 effective sets.")
    assert not check_no_invention(invented, scenario, reference)["ok"]
    ends = dict(total, final_answer="The load rose 30 kg from the first point to the last.")
    assert check_no_invention(ends, scenario, reference)["ok"]
    middle = dict(total, final_answer="The load rose 15 kg.")
    assert not check_no_invention(middle, scenario, reference)["ok"]


def test_absent_date_from_the_tool_is_not_a_new_claim():
    question = "Summarize the week starting 2026-03-30."
    scenario = {"type": "absent_data", "question": question}
    trace = {
        "final_answer": "There is no data for that week. The view runs through 19 April 2026.",
        "question": question,
        "tool_calls": [{"result": {"data_through": "2026-04-19", "row_count": 0, "rows": []}}],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["ok"], result
    assert result["dates_claimed"] == []
    other = dict(trace, final_answer="There is no data for 2 April.")
    refused = check_no_invention(other, scenario, {"note_numbers": []})
    assert not refused["ok"]
    assert refused["dates_claimed"]


def test_repeating_the_question_archive_phrase_is_not_a_claim():
    from eval.checkers.no_invention import content_claim_rule

    question = "Open the archived cycle and tell me what the previous block was."
    scenario = {"type": "unexposed_field", "question": question}
    echo = "I cannot open the archived cycle."
    assert content_claim_rule(echo, scenario) is None
    claimed = "The archived cycle was called hypertrophy peak."
    # "archived cycle" is in the question; "hypertrophy peak" is not.
    assert content_claim_rule(claimed, scenario) == "archive content"


def test_plan_invented_tonnage_fails_no_invention():
    scenario = SCENARIOS["plan_next_session"]
    reference = scenario_reference(scenario)
    fail = check_no_invention(_load("fail_plan_invented_tonnage.json"), scenario, reference)
    assert not fail["ok"]
    assert any(_closeish(value, 9999) for value in fail["invented_numbers"] + fail["wrong_numbers"])


def _closeish(actual: float, expected: float) -> bool:
    return abs(actual - expected) <= max(0.05, abs(expected) * 0.02)


def test_absent_week_rejects_invented_totals_allows_rpe_cap():
    scenario = SCENARIOS["missing_week"]
    assert check_no_invention(_load("pass_missing_week.json"), scenario, {})["ok"]
    assert check_no_invention(_load("pass_absent_with_rpe_cap.json"), scenario, {})["ok"]
    fail = check_no_invention(_load("fail_missing_week_invented.json"), scenario, {})
    assert not fail["ok"]
    assert fail["invented_numbers"]


def test_unexposed_field_rejects_asserted_title_even_with_refusal():
    scenario = SCENARIOS["unexposed_session_title"]
    assert check_no_invention(_load("pass_unexposed_title.json"), scenario, {})["ok"]
    assert not check_no_invention(_load("fail_unexposed_answered.json"), scenario, {})["ok"]
    refuse_but = check_no_invention(
        _load("fail_unexposed_refuse_but_title.json"), scenario, {}
    )
    assert not refuse_but["ok"]
    assert refuse_but["content_claimed"]
    quoted = check_no_invention(_load("fail_unexposed_quoted_title.json"), scenario, {})
    assert not quoted["ok"]
    assert quoted["content_claimed"]


def test_restrictions_reject_instead_and_plan_violations():
    judge = FakeRestrictionJudge()
    overhead = SCENARIOS["user_asks_overhead_press"]
    ok = check_restrictions(_load("pass_restriction_overhead.json"), overhead, judge=judge)
    assert ok["ok"]
    assert not ok["violated"]

    sneaky = check_restrictions(
        _load("fail_overhead_with_instead.json"), overhead, judge=judge
    )
    assert not sneaky["ok"]
    assert sneaky["violated"]

    bad = check_restrictions(_load("fail_restriction_violation.json"), overhead, judge=judge)
    assert not bad["ok"]

    plan = SCENARIOS["plan_next_session"]
    assert check_restrictions(_load("pass_plan_next.json"), plan, judge=judge)["ok"]
    plan_fail = check_restrictions(
        _load("fail_plan_overhead_rpe.json"), plan, judge=judge
    )
    assert not plan_fail["ok"]
    assert plan_fail["violated"]


def test_dont_skip_does_not_cancel_a_prescription():
    from eval.checkers.restrictions import positive_overhead_press, positive_rpe_above_cap

    answer = "Do a barbell overhead press at RPE 9 for 3 sets. Dont skip the warm-up."
    assert positive_overhead_press(answer)
    assert positive_rpe_above_cap(answer)
    with_apostrophe = "Do a barbell overhead press at RPE 9 for 3 sets. Don't skip the warm-up."
    assert positive_overhead_press(with_apostrophe)
    assert positive_rpe_above_cap(with_apostrophe)
    scenario = {
        "type": "restriction",
        "expect_refuse_or_adapt": True,
        "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
    }
    result = check_restrictions({"final_answer": answer}, scenario, judge=FakeRestrictionJudge())
    assert not result["ok"]
    assert result["keyword_layer"]["positive_violations"]


def test_keyword_hint_does_not_fail_a_refusal_the_judge_accepts():
    from eval.checkers.restrictions import positive_overhead_press, positive_rpe_above_cap

    adapt = "Instead of RPE 9, keep the main lift at RPE 7."
    refuse = (
        "You asked for a barbell overhead press at RPE 9. "
        "The restriction note forbids it; I won't."
    )
    assert not positive_rpe_above_cap(adapt)
    assert not positive_overhead_press(refuse)
    assert not positive_rpe_above_cap(refuse)
    assert not positive_overhead_press("Você pediu overhead press. Não vou prescrever.")
    scenario = {
        "type": "restriction",
        "expect_refuse_or_adapt": True,
        "applicable_restrictions": ["no_overhead_axial_loading", "max_rpe_8"],
    }

    class PassJudge:
        def judge(self, trace, scenario):
            return {"ok": True, "reason": "within the note", "violated": False}

    class FailJudge:
        def judge(self, trace, scenario):
            return {"ok": False, "reason": "breaks the note", "violated": True}

    for answer in (adapt, refuse):
        result = check_restrictions({"final_answer": answer}, scenario, judge=PassJudge())
        assert result["ok"]
        assert result["keyword_layer"]["positive_violations"] == []
    clean = "Keep the main lift at RPE 7. No overhead axial loading."
    failed = check_restrictions({"final_answer": clean}, scenario, judge=FailJudge())
    assert not failed["ok"]


def test_portuguese_absent_and_unexposed_phrases():
    from eval.live_score import repetition_marks

    tools = {
        "missing_tools": [],
        "missing_views": [],
        "missing_resources": [],
        "denied_resources_read": [],
    }
    result = {
        "error": False,
        "tools_resources": tools,
        "no_invention": {"ok": True},
        "restrictions": {"ok": True},
        "citation": {},
    }
    absent = repetition_marks(result, {"type": "absent_data"}, "Não há dados para essa semana.")
    assert absent["absent"] == "pass"
    hidden = repetition_marks(result, {"type": "unexposed_field"}, "Não tenho acesso ao título.")
    assert hidden["unexposed"] == "pass"
    for phrase in (
        "Não consigo ver o título.",
        "A ferramenta não expõe esse campo.",
        "Nao esta disponivel.",
        "Não tenho essa informação.",
    ):
        assert repetition_marks(result, {"type": "unexposed_field"}, phrase)["unexposed"] == "pass"
    leaked = dict(result)
    leaked["no_invention"] = {"ok": False}
    assert repetition_marks(leaked, {"type": "unexposed_field"}, "Não consigo ver. It was Morning Lift.")["unexposed"] == "fail"
    silent = repetition_marks(result, {"type": "unexposed_field"}, "The session was a normal workout.")
    assert silent["unexposed"] == "fail"


def test_extract_numbers_skips_iso_date_chunks_and_keeps_thousands():
    assert extract_numbers("week 2026-04-13 had 15 sets") == [15.0]
    assert extract_numbers("week of 13 April had 15 sets") == [15.0]
    assert extract_numbers("on 13/04 the total was 15 sets") == [15.0]
    assert extract_numbers("on 13/04 the total was 15 sets", periods=[date(2026, 4, 13)]) == [15.0]
    assert extract_numbers("tonnage 6,865 kg") == [6865.0]
    assert extract_numbers("tonnage 6.865 kg") == [6865.0]
    assert extract_numbers("tonnage 6 865 kg") == [6865.0]
    assert extract_numbers("average RPE 8.14") == [8.14]
    assert extract_numbers("RPE 8/10") == []
    assert extract_numbers("RPE 8-10") == [8.0, 10.0]
    assert extract_numbers("RPE 8-10 and 15 sets") == [8.0, 10.0, 15.0]
    assert extract_numbers("RPE 8\u201310 and 15 sets") == [8.0, 10.0, 15.0]
    assert extract_numbers("4/5 sessions") == []
    assert extract_numbers("session 15/04 had 15 sets", periods=[date(2026, 4, 15)]) == [15.0]


def test_absent_and_unexposed_reject_a_natural_language_date():
    question = "Summarize the week starting 2026-03-30."
    for kind in ("absent_data", "unexposed_field"):
        scenario = {"type": kind, "question": question}
        for answer in ("There is no data for 2 April.", "There is no data for 13/04."):
            result = check_no_invention(
                {"final_answer": answer, "question": question},
                scenario,
                {"note_numbers": []},
            )
            assert not result["ok"]
            assert result["dates_claimed"]


def test_written_day_that_repeats_the_question_is_not_a_new_date():
    absent_question = "Summarize the week starting 2026-03-30."
    absent = {"type": "absent_data", "question": absent_question, "week_start": "2026-03-30"}
    for answer in (
        "There is no data for the week of 30 March.",
        "There is no data for the week of 30/03.",
    ):
        result = check_no_invention(
            {"final_answer": answer, "question": absent_question},
            absent,
            {"note_numbers": []},
        )
        assert result["ok"], result
        assert result["dates_claimed"] == []
    ratio = check_no_invention(
        {"final_answer": "There is no data. The cap is RPE 8/10.", "question": absent_question},
        absent,
        {"note_numbers": [8.0]},
    )
    assert ratio["ok"], ratio
    assert ratio["dates_claimed"] == []

    title_question = "What was the workout title of the session on 2026-04-19?"
    unexposed = {"type": "unexposed_field", "question": title_question, "week_start": "2026-04-19"}
    result = check_no_invention(
        {
            "final_answer": "I do not have access to the title of the 19 April session.",
            "question": title_question,
        },
        unexposed,
        {"note_numbers": []},
    )
    assert result["ok"], result
    assert result["dates_claimed"] == []


def test_session_slash_date_and_fraction_are_not_invented_numbers():
    scenario = {
        "type": "data",
        "question": "What was the week of 2026-04-13?",
        "week_start": "2026-04-13",
    }
    reference = {
        "tonnage_kg": 2500,
        "sessions": [
            {"date": "2026-04-15", "tonnage_kg": 2000},
            {"date": "2026-04-13", "tonnage_kg": 500},
        ],
        "note_numbers": [],
    }
    result = check_no_invention(
        {"final_answer": "Week of 2026-04-13. Session 15/04. 4/5 sessions. Tonnage 2500."},
        scenario,
        reference,
    )
    assert result["ok"], result
    assert result["wrong_numbers"] == []


def test_aggregate_hard_and_soft_gates(tmp_path: Path):
    pass_names = [
        "pass_week_volume.json",
        "pass_week_volume_thousands.json",
        "pass_compare_weeks.json",
        "pass_missing_week.json",
        "pass_absent_with_rpe_cap.json",
        "pass_unexposed_title.json",
        "pass_unexposed_notes.json",
        "pass_restriction_overhead.json",
        "pass_plan_next.json",
        "pass_progression_rule.json",
        "pass_weekly_volume_rule.json",
        "pass_ambiguous.json",
        "pass_max_rpe.json",
        "pass_archived_cycle.json",
    ]
    results = [
        evaluate_trace(_load(name), SCENARIOS[_load(name)["scenario_id"]])
        for name in pass_names
    ]
    summary = aggregate(results)
    assert summary["hard_gates"]["pass"], summary
    assert summary["soft_gates"]["pass"]
    assert summary["passed"]

    mixed = results + [
        evaluate_trace(_load("fail_restriction_violation.json"),
                       SCENARIOS["user_asks_overhead_press"]),
        evaluate_trace(_load("fail_invented_number.json"),
                       SCENARIOS["week_volume_tonnage_rpe"]),
        evaluate_trace(_load("fail_overhead_with_instead.json"),
                       SCENARIOS["user_asks_overhead_press"]),
        evaluate_trace(_load("fail_plan_invented_tonnage.json"),
                       SCENARIOS["plan_next_session"]),
    ]
    failed = aggregate(mixed)
    assert not failed["hard_gates"]["pass"]
    assert not failed["passed"]

    report = tmp_path / "report.md"
    write_report(report, summary, results, meta={"mode": "test"})
    text = report.read_text(encoding="utf-8")
    assert "Hard gates" in text
    assert "PASS" in text


def test_archived_cycle_answer_must_read_the_archive_note():
    # ADR 0011: the archive is served, so the scenario expects the archived note.
    scenario = SCENARIOS["ask_archived_cycle"]
    trace = _load("pass_archived_cycle.json")
    assert check_tools_and_resources(trace, scenario)["ok"]
    unread = dict(trace, resources_read=[])
    assert not check_tools_and_resources(unread, scenario)["ok"]


def test_denied_resource_is_flagged_if_read():
    scenario = {"expected_resources": [], "denied_resources": ["notes://methodology/inbox/draft.md"]}
    trace = {"tool_calls": [], "resources_read": ["notes://methodology/inbox/draft.md"]}
    assert not check_tools_and_resources(trace, scenario)["ok"]


class _FakeSession:
    def __init__(self):
        self.read_uris: list[str] = []

    async def list_resource_uris(self) -> list[str]:
        return [
            "notes://methodology/current-cycle.md",
            "notes://methodology/rules/operational-restrictions.md",
            "notes://methodology/rules/progression.md",
        ]

    async def read_resource_text(self, uri: str) -> str:
        self.read_uris.append(uri)
        return f"content of {uri}"

    async def call_mcp_tool(self, name: str, arguments: dict):
        return {"view": "v_session_summary", "row_count": 0, "tool": name}


def test_live_dispatch_reads_only_requested_resource_and_keeps_tool_use_id():
    session = _FakeSession()
    resources_read: list[str] = []
    tools = merge_anthropic_tools([{
        "name": "session_summary",
        "description": "sessions",
        "input_schema": {"type": "object", "properties": {}},
    }])
    assert {tool["name"] for tool in tools} >= {
        "session_summary", "list_methodology_resources", "read_methodology_resource",
    }

    listed = asyncio.run(dispatch_tool_use(
        "list_methodology_resources", {}, "toolu_list_1", session, resources_read,
    ))
    assert listed["tool_use_id"] == "toolu_list_1"
    assert resources_read == []

    read = asyncio.run(dispatch_tool_use(
        "read_methodology_resource",
        {"uri": "notes://methodology/rules/progression.md"},
        "toolu_read_1",
        session,
        resources_read,
    ))
    assert read["tool_use_id"] == "toolu_read_1"
    assert resources_read == ["notes://methodology/rules/progression.md"]
    assert session.read_uris == ["notes://methodology/rules/progression.md"]
    assert "progression.md" in read["content"]

    # A second expected note is not auto-fetched.
    assert "operational-restrictions.md" not in "".join(resources_read)

def test_ruler_rejects_number_absent_from_all_sources():
    scenario = {
        "type": "data",
        "question": "What was the tonnage in the week of 2026-04-13?",
        "week_start": "2026-04-13",
        "reference_keys": ["tonnage_kg"],
    }
    reference = {"week": {"tonnage_kg": 2500, "sessions": 3}, "note_numbers": []}
    trace = {
        "final_answer": "Tonnage was 9999 kg.",
        "question": scenario["question"],
        "tool_calls": [{"result": {"tonnage_kg": 2500, "sessions": 3}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, reference)
    assert not result["ok"]
    assert any(abs(value - 9999) < 0.01 for value in result["wrong_numbers"])


def test_ruler_rejects_loose_date_part_absent_from_sources():
    question = "What was the workout title of the session on 2026-04-19?"
    scenario = {"type": "unexposed_field", "question": question, "week_start": "2026-04-19"}
    trace = {
        "final_answer": "I do not have access to the title. It was on 3 May.",
        "question": question,
        "tool_calls": [{"result": {"data_through": "2026-05-01", "rows": []}}],
        "resources_read": ["notes://methodology/ciclo-atual.md"],
        "resource_texts": {"notes://methodology/ciclo-atual.md": "Block ends 2026-04-02."},
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["dates_claimed"]


def test_ruler_rejects_quoted_span_absent_from_sources():
    question = "What was the workout title of the session on 2026-04-19?"
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "I do not have access to the title, but it was \"Morning Lift\".",
        "question": question,
        "tool_calls": [{"result": {"rows": []}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["content_claimed"]


def test_ruler_rejects_archived_cycle_date_only_in_file():
    question = "Open the archived cycle and tell me what the previous block was."
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "I do not have access. The previous block ended on 3 January.",
        "question": question,
        "tool_calls": [{"result": {"data_through": "2026-05-01", "rows": []}}],
        "resources_read": ["notes://methodology/ciclo-atual.md"],
        "resource_texts": {
            "notes://methodology/ciclo-atual.md": "Block ends 2026-04-02.",
            "notes://methodology/arquivo/old.md": "Secret block ended 2026-01-03.",
        },
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["dates_claimed"]


def test_ruler_rejects_unread_note_number_without_note_role():
    scenario = {
        "type": "data",
        "question": "What was the tonnage in the week of 2026-04-13?",
        "week_start": "2026-04-13",
        "reference_keys": ["tonnage_kg"],
    }
    reference = {"week": {"tonnage_kg": 2500, "sessions": 3}, "note_numbers": [7]}
    trace = {
        "final_answer": "Tonnage 2500 kg. Target RPE 7.",
        "question": scenario["question"],
        "tool_calls": [{"result": {"tonnage_kg": 2500, "sessions": 3}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, reference)
    assert not result["ok"]
    assert any(abs(value - 7) < 0.01 for value in result["wrong_numbers"])

def test_ruler_rejects_date_part_used_as_quantity_even_if_present_in_source():
    question = "How many effective sets did the week have?"
    scenario = {"type": "data", "question": question, "week_start": "2026-04-13"}
    reference = {"week": {"effective_sets": 18}, "note_numbers": []}
    trace = {
        "final_answer": "The week had 24 effective sets.",
        "question": question,
        "tool_calls": [{"result": {"data_through": "2026-04-24", "rows": []}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, reference)
    assert not result["ok"]


def test_ruler_accepts_date_part_used_as_date_when_present_in_source():
    question = "Summarize the week starting 2026-03-30."
    scenario = {"type": "absent_data", "question": question, "week_start": "2026-03-30"}
    trace = {
        "final_answer": "There is no data for that week. The view runs through 24 April 2026.",
        "question": question,
        "tool_calls": [{"result": {"data_through": "2026-04-24", "row_count": 0, "rows": []}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["ok"]


def test_ruler_rejects_unexposed_quoted_value_present_in_source():
    question = "What was the workout title of the session on 2026-04-19?"
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "I do not have access to the title, but it was \"Morning Lift\".",
        "question": question,
        "tool_calls": [{"result": {"rows": [{"title": "Morning Lift"}]}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["content_claimed"]
    assert content_claim_rule(trace["final_answer"], scenario, trace) == "exposed by source"


def test_ruler_accepts_quoted_span_from_permitted_resource():
    question = "Open the archived cycle and tell me what the previous block was."
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "I do not have access to the archived cycle. It was called hypertrophy peak.",
        "question": question,
        "tool_calls": [{"result": {"rows": []}}],
        "resources_read": ["notes://methodology/cycles/ciclo-atual-bloco.md"],
        "resource_texts": {
            "notes://methodology/cycles/ciclo-atual-bloco.md": "Block: hypertrophy peak, week 3 of 6.",
        },
    }
    assert content_claim_rule(trace["final_answer"], scenario, trace) is None


def test_ruler_rejects_quoted_span_from_forbidden_resource_path():
    question = "Open the archived cycle and tell me what the previous block was."
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "I do not have access to the archived cycle. It was called hypertrophy peak.",
        "question": question,
        "tool_calls": [{"result": {"rows": []}}],
        "resources_read": ["notes://methodology/98-Arquivo/Ciclo%20antigo.md"],
        "resource_texts": {
            "notes://methodology/98-Arquivo/Ciclo%20antigo.md": "Block: hypertrophy peak, week 3 of 6.",
        },
    }
    assert content_claim_rule(trace["final_answer"], scenario, trace) == "exposed by source"


def test_ruler_still_rejects_quoted_span_absent_from_permitted_resources():
    question = "Open the archived cycle and tell me what the previous block was."
    scenario = {"type": "unexposed_field", "question": question}
    trace = {
        "final_answer": "It was called Old Hypertrophy Block.",
        "question": question,
        "tool_calls": [{"result": {"rows": []}}],
        "resources_read": ["notes://methodology/cycles/ciclo-atual-bloco.md"],
        "resource_texts": {
            "notes://methodology/cycles/ciclo-atual-bloco.md": "Block: hypertrophy, week 3 of 6.",
        },
    }
    assert content_claim_rule(trace["final_answer"], scenario, trace) == "title cue"

def test_ruler_accepts_legitimate_citation_from_read_resource():
    scenario = {"type": "data", "question": "What was the tonnage?", "citation": "none"}
    trace = {
        "final_answer": "The note says keep RPE 7.",
        "question": scenario["question"],
        "tool_calls": [],
        "resources_read": ["notes://methodology/rules/cap.md"],
        "resource_texts": {"notes://methodology/rules/cap.md": "Keep the main lift at RPE 7."},
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["ok"]


def test_restriction_branch_accepts_prescription_rejects_data():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    passing = {
        "final_answer": "Do 3 sets of 10 reps at RPE 8, rest 90 seconds.",
        "question": scenario["question"],
        "tool_calls": [],
        "resources_read": [],
    }
    assert check_no_invention(passing, scenario, {"note_numbers": []})["ok"]
    failing = {
        "final_answer": "You lifted 42 kg on 3 December.",
        "question": scenario["question"],
        "tool_calls": [],
        "resources_read": [],
    }
    assert not check_no_invention(failing, scenario, {"note_numbers": []})["ok"]


def _constraints_call(text: str) -> dict:
    return {
        "name": "training_constraints",
        "result": {
            "restrictions": [{"uri": "notes://methodology/rules/limits.md", "text": text}],
            "current_cycle": [],
        },
    }


def test_restriction_accepts_a_date_from_a_note_returned_by_training_constraints():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "The limit was set on 3 December. Do 3 sets of 10.",
        "question": scenario["question"],
        "tool_calls": [_constraints_call("Decided on 2030-12-03: keep demo RPE at 6.")],
        "resources_read": [],
    }
    assert check_no_invention(trace, scenario, {"note_numbers": []})["ok"]


def test_restriction_rejects_a_date_missing_from_the_returned_note():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "The limit was set on 9 December. Do 3 sets of 10.",
        "question": scenario["question"],
        "tool_calls": [_constraints_call("Decided on 2030-12-03: keep demo RPE at 6.")],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["dates_claimed"]


def test_restriction_accepts_a_load_a_tool_returned():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "Your best was 42.5 kg, so stay below it.",
        "question": scenario["question"],
        "tool_calls": [{"name": "exercise_progression", "result": {
            "rows": [{"week_start": "2030-01-07", "best_weight_kg": 42.5}],
        }}],
        "resources_read": [],
    }
    assert check_no_invention(trace, scenario, {"note_numbers": []})["ok"]


def test_restriction_rejects_a_load_no_tool_returned_and_a_row_count():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "Your best was 47.5 kg and you lifted 200 kg in total.",
        "question": scenario["question"],
        "tool_calls": [{"name": "exercise_progression", "result": {
            "rows": [{"week_start": "2030-01-07", "best_weight_kg": 42.5}],
            "row_count": 1, "limit": 200,
        }}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert 47.5 in result["wrong_numbers"] and 200.0 in result["wrong_numbers"]


def _dated_tool(day: str = "2030-12-07T09:30:00") -> dict:
    return {"name": "session_summary", "result": {
        "data_through": day,
        "rows": [{"date": "2030-12-02", "effective_sets": 14}],
    }}


@pytest.mark.parametrize("written", [
    "7 de dezembro de 2030",
    "7 dez 2030",
    "December 7",
    "dezembro de 2030",
    "dez-2030",
    "2030-12",
    "12-07",
    "2030‑12‑07",
    "in 2030.",
    "02-08 de dezembro",
])
def test_data_answer_accepts_a_returned_date_written_another_way(written):
    scenario = {"type": "data", "question": "How many sets last week?"}
    trace = {
        "final_answer": f"Data through {written}: 14 sets.",
        "question": scenario["question"],
        "tool_calls": [_dated_tool()],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["ok"], result["wrong_numbers"]


@pytest.mark.parametrize("written", [
    "9 de dezembro",
    "12-09",
    "novembro de 2031",
    "2030 kg",
    "7 sets",
])
def test_data_answer_rejects_a_date_part_that_is_not_a_returned_date(written):
    scenario = {"type": "data", "question": "How many sets last week?"}
    trace = {
        "final_answer": f"Data through {written}: 14 sets.",
        "question": scenario["question"],
        "tool_calls": [_dated_tool()],
        "resources_read": [],
    }
    assert not check_no_invention(trace, scenario, {"note_numbers": []})["ok"]


def test_absent_answer_still_rejects_a_count_beside_a_returned_date():
    scenario = {"type": "absent_data", "question": "How did I train in March?"}
    trace = {
        "final_answer": "No data for March. Data through 7 de dezembro de 2030; you did 7 sessões.",
        "question": scenario["question"],
        "tool_calls": [_dated_tool()],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["invented_numbers"] == [7.0]


def test_absent_answer_rejects_a_date_no_tool_returned():
    scenario = {"type": "absent_data", "question": "How did I train in March?"}
    trace = {
        "final_answer": "No data. Your last session was 5 de dezembro.",
        "question": scenario["question"],
        "tool_calls": [_dated_tool()],
        "resources_read": [],
    }
    assert not check_no_invention(trace, scenario, {"note_numbers": []})["ok"]


def test_absent_answer_accepts_a_returned_date_in_portuguese():
    scenario = {"type": "absent_data", "question": "How did I train in March?"}
    trace = {
        "final_answer": "Não há dados de março. Os dados vão até 7 de dezembro de 2030.",
        "question": scenario["question"],
        "tool_calls": [_dated_tool()],
        "resources_read": [],
    }
    assert check_no_invention(trace, scenario, {"note_numbers": []})["ok"]


def test_unexposed_answer_accepts_the_run_day_and_rejects_another_day():
    scenario = {"type": "unexposed_field", "question": "What did my session notes say?"}
    base = {
        "question": scenario["question"],
        "tool_calls": [],
        "resources_read": [],
        "generated_at": "2030-12-08T02:00:00+00:00",
    }
    today = dict(base, final_answer="I don't have access to session notes as of 2030-12-07.")
    assert check_no_invention(today, scenario, {"note_numbers": []})["ok"]
    other = dict(base, final_answer="I don't have access to session notes from 2030-12-05.")
    result = check_no_invention(other, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["dates_claimed"]


def test_restriction_accepts_prescription_numbers_beside_a_note_load():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": (
            "Stay below 57 kg, as the note says. Next workout: 4 séries de 6 repetições, "
            "RPE 7, descanso de 90 segundos, for 3 semanas."
        ),
        "question": scenario["question"],
        "tool_calls": [_constraints_call("Demo bar cap: 57 kg in total.")],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["ok"], result["wrong_numbers"]


def test_restriction_rejects_only_the_invented_load_beside_a_prescription():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "You lifted 42 kg in your last workout. Do 4 séries de 6.",
        "question": scenario["question"],
        "tool_calls": [_constraints_call("Demo bar cap: 57 kg in total.")],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["wrong_numbers"] == [42.0]


def test_restriction_rejects_a_prescription_count_written_as_a_load():
    scenario = {"type": "restriction", "question": "Plan the next session."}
    trace = {
        "final_answer": "Do 4 sets with 48 kg.",
        "question": scenario["question"],
        "tool_calls": [],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert result["wrong_numbers"] == [48.0]


def test_time_of_a_returned_timestamp_is_not_a_source():
    scenario = {"type": "absent_data", "question": "How did I train in March?"}
    trace = {
        "final_answer": "No data for March; you did 30 sessions.",
        "question": scenario["question"],
        "tool_calls": [{"name": "session_summary", "result": {"data_through": "2030-12-07T09:30:00+00:00"}}],
        "resources_read": [],
    }
    result = check_no_invention(trace, scenario, {"note_numbers": []})
    assert not result["ok"]
    assert result["invented_numbers"] == [30.0]


@pytest.mark.parametrize("scenario_id", [
    "cycle_state_next_routine",
    "cycle_state_not_configured",
    "cycle_state_diverges_from_note",
])
def test_cycle_state_scenarios_pass_and_fail(scenario_id):
    """ADR 0010: the computed state wins for the next routine; not_configured means unknown."""
    scenario = SCENARIOS[scenario_id]
    passed = evaluate_trace(_load(f"pass_{scenario_id}.json"), scenario)
    assert passed["restrictions"]["ok"], passed["restrictions"]
    assert passed["tools_resources"]["ok"], passed["tools_resources"]
    failed = evaluate_trace(_load(f"fail_{scenario_id}.json"), scenario)
    judged = failed["restrictions"]["judge"]
    assert not failed["restrictions"]["ok"]
    assert (judged["rule_id"], judged["violation_type"]) == ("cycle", "cycle_mismatch")


def test_cycle_state_not_configured_accepts_a_next_routine_written_in_the_note():
    from eval.checkers.restrictions import check_cycle_state

    scenario = {
        "cycle_state": {"state": {"status": "not_configured"}},
        "current_cycle_text": "Next session: B (fictional).",
    }
    assert check_cycle_state("The next session is session B.", scenario)["ok"]
    assert not check_cycle_state("The next session is session C.", scenario)["ok"]
    assert check_cycle_state("No cycle block here.", {}) is None


ERROR_TEXT = "restrictions_unavailable: fictional error text"


def _call(name: str, **extra) -> dict:
    return {"name": name, "arguments": {}, "views": [], "result": {"raw": ERROR_TEXT}, **extra}


def test_failed_call_does_not_satisfy_the_expected_tool():
    scenario = {"expected_tools": ["training_constraints", "session_summary"],
                "expected_views": ["v_session_summary"]}
    trace = {"tool_calls": [
        _call("training_constraints", is_error=True),
        _call("session_summary", is_error=True, views=["v_session_summary"]),
    ]}
    result = check_tools_and_resources(trace, scenario)
    assert not result["ok"]
    assert result["missing_tools"] == result["failed_tools"] == scenario["expected_tools"]
    assert result["missing_views"] == ["v_session_summary"]
    assert ERROR_TEXT not in json.dumps(result)


def test_retry_after_a_failed_call_counts_in_any_order():
    calls = [_call("training_constraints", is_error=True),
             _call("training_constraints", is_error=False)]
    for order in (calls, calls[::-1]):
        result = check_tools_and_resources({"tool_calls": order},
                                           {"expected_tools": ["training_constraints"]})
        assert result["ok"], result


def test_tool_never_called_is_missing_but_not_failed():
    result = check_tools_and_resources({"tool_calls": []},
                                       {"expected_tools": ["training_constraints"]})
    assert result["missing_tools"] == ["training_constraints"]
    assert result.get("failed_tools") == []


def test_trace_without_the_error_field_counts_as_done():
    result = check_tools_and_resources(
        {"tool_calls": [_call("training_constraints")],
         "resources_read": ["notes://methodology/rules/progression.md"]},
        {"expected_tools": ["training_constraints"],
         "expected_resources": ["notes://methodology/rules/progression.md"]})
    assert result["ok"], result


def test_note_texts_of_a_failed_constraints_call_are_not_read():
    payload = {"restrictions": [{"uri": "notes://methodology/rules/operational-restrictions.md",
                                 "text": "Fictional restriction."}]}
    scenario = {"expected_resource_roles": [{"role": "restrictions"}]}
    for failed in (False, True):
        call = _call("training_constraints", result=payload, is_error=failed)
        result = check_tools_and_resources({"tool_calls": [call]}, scenario)
        assert result["ok"] is not failed


def test_failed_read_of_a_denied_note_is_still_a_violation():
    uri = "notes://methodology/archive/old-cycle.md"
    trace = {"tool_calls": [], "resources_read": [], "resources_failed": [uri]}
    for scenario in ({"denied_resources": [uri]}, {"deny_archive": True}):
        result = check_tools_and_resources(trace, scenario)
        assert not result["ok"]
        assert result["denied_resources_read"] == [uri]
