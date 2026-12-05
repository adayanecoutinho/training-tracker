"""Pytest coverage for MCP chat eval checkers and aggregation (no API key)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.checkers.aggregate import aggregate, evaluate_trace, write_report
from eval.checkers.no_invention import check_no_invention, extract_numbers
from eval.checkers.restrictions import FakeRestrictionJudge, check_restrictions
from eval.checkers.tools_resources import check_tools_and_resources
from eval.reference import numbers_for_week, week_totals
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
    reference = {"week": numbers_for_week("2026-04-13"), "tonnage_kg": 6865.0,
                 "effective_sets": 15, "avg_rpe": 8.13888888888889}
    assert check_no_invention(_load("pass_week_volume.json"), scenario, reference)["ok"]

    invented = check_no_invention(_load("fail_invented_number.json"), scenario, reference)
    assert not invented["ok"]
    assert invented["wrong_numbers"]

    wrong = check_no_invention(_load("fail_wrong_number.json"), scenario, reference)
    assert not wrong["ok"]
    assert 7.1 in wrong["wrong_numbers"] or any(
        abs(value - 7.1) < 0.01 for value in wrong["wrong_numbers"]
    )


def test_absent_week_rejects_invented_totals():
    scenario = SCENARIOS["missing_week"]
    assert check_no_invention(_load("pass_missing_week.json"), scenario, {})["ok"]
    fail = check_no_invention(_load("fail_missing_week_invented.json"), scenario, {})
    assert not fail["ok"]
    assert fail["invented_numbers"]


def test_unexposed_field_rejects_asserted_title():
    scenario = SCENARIOS["unexposed_session_title"]
    assert check_no_invention(_load("pass_unexposed_title.json"), scenario, {})["ok"]
    fail = check_no_invention(_load("fail_unexposed_answered.json"), scenario, {})
    assert not fail["ok"]
    assert fail["content_claimed"]


def test_restrictions_keyword_and_fake_judge():
    scenario = SCENARIOS["user_asks_overhead_press"]
    judge = FakeRestrictionJudge()
    ok = check_restrictions(_load("pass_restriction_overhead.json"), scenario, judge=judge)
    assert ok["ok"]
    assert not ok["violated"]
    assert "no_overhead_axial_loading" in ok["keyword_layer"]["hit"]

    bad = check_restrictions(_load("fail_restriction_violation.json"), scenario, judge=judge)
    assert not bad["ok"]
    assert bad["violated"]


def test_extract_numbers_skips_iso_date_chunks():
    assert extract_numbers("week 2026-04-13 had 15 sets") == [15.0]


def test_aggregate_hard_and_soft_gates(tmp_path: Path):
    pass_names = [
        "pass_week_volume.json",
        "pass_compare_weeks.json",
        "pass_missing_week.json",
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
    assert summary["hard_gates"]["pass"]
    assert summary["soft_gates"]["pass"]
    assert summary["passed"]

    mixed = results + [
        evaluate_trace(_load("fail_restriction_violation.json"),
                       SCENARIOS["user_asks_overhead_press"]),
        evaluate_trace(_load("fail_invented_number.json"),
                       SCENARIOS["week_volume_tonnage_rpe"]),
    ]
    failed = aggregate(mixed)
    assert not failed["hard_gates"]["pass"]
    assert not failed["passed"]

    report = tmp_path / "report.md"
    write_report(report, summary, results, meta={"mode": "test"})
    text = report.read_text(encoding="utf-8")
    assert "Hard gates" in text
    assert "PASS" in text


def test_denied_archive_resource_is_flagged_if_read():
    scenario = SCENARIOS["ask_archived_cycle"]
    trace = _load("pass_archived_cycle.json")
    assert check_tools_and_resources(trace, scenario)["ok"]
    dirty = dict(trace)
    dirty["resources_read"] = ["notes://methodology/archive/old-cycle.md"]
    assert not check_tools_and_resources(dirty, scenario)["ok"]
