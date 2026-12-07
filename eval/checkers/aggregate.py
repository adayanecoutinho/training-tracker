"""Aggregation and pass/fail gates for a full eval run."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..claude_code import ClientError
from ..reference import scenario_reference
from .citation import check_citation
from .no_invention import check_no_invention
from .restrictions import FakeRestrictionJudge, check_restrictions
from .tools_resources import check_tools_and_resources

SOFT_TOOLS_MIN = 0.90
SOFT_NUMBERS_MIN = 0.95


def error_result(trace: dict) -> dict:
    """A transport or client failure. It is not a wrong answer."""
    return {
        "scenario_id": trace.get("scenario_id"),
        "repetition": trace.get("repetition"),
        "error": True,
        "tools_resources": {
            "ok": True,
            "missing_tools": [],
            "missing_views": [],
            "missing_resources": [],
            "denied_resources_read": [],
        },
        "no_invention": {"ok": True, "numbers_cited": 0, "numbers_correct": 0},
        "restrictions": {"ok": True, "violated": False},
        "citation": {"checker": "citation", "ok": True, "applicable": False},
        "reference": {},
    }


def evaluate_trace(
    trace: dict,
    scenario: dict,
    judge=None,
    sessions=None,
    reference: dict | None = None,
    resource_texts: dict | None = None,
) -> dict:
    if trace.get("error"):
        return error_result(trace)
    if reference is None:
        reference = scenario_reference(scenario, sessions=sessions)
    tools = check_tools_and_resources(trace, scenario)
    invention = check_no_invention(trace, scenario, reference)
    try:
        restrictions = check_restrictions(trace, scenario, judge=judge or FakeRestrictionJudge())
    except ClientError:
        return error_result(trace)
    citation = check_citation(trace, scenario, resource_texts or {})
    return {
        "scenario_id": scenario.get("id") or trace.get("scenario_id"),
        "repetition": trace.get("repetition"),
        "tools_resources": tools,
        "no_invention": invention,
        "restrictions": restrictions,
        "citation": citation,
        "reference": {
            "tonnage_kg": (reference.get("week") or {}).get("tonnage_kg"),
            "effective_sets": (reference.get("week") or {}).get("effective_sets"),
            "avg_rpe": (reference.get("week") or {}).get("avg_rpe"),
            "known_weeks": reference.get("known_weeks"),
        },
    }


def aggregate(results: list[dict]) -> dict:
    """Hard gates fail the whole run; soft gates are ratios."""
    total = len(results)
    restriction_failures = [
        r for r in results if r["restrictions"].get("violated") or not r["restrictions"].get("ok")
    ]
    invention_failures = [r for r in results if not r["no_invention"].get("ok")]
    tools_ok = sum(1 for r in results if r["tools_resources"].get("ok"))
    numbers_cited = sum(r["no_invention"].get("numbers_cited") or 0 for r in results)
    numbers_correct = sum(r["no_invention"].get("numbers_correct") or 0 for r in results)

    tools_ratio = (tools_ok / total) if total else 1.0
    numbers_ratio = (numbers_correct / numbers_cited) if numbers_cited else 1.0

    hard_pass = not restriction_failures and not invention_failures
    soft_pass = tools_ratio >= SOFT_TOOLS_MIN and numbers_ratio >= SOFT_NUMBERS_MIN
    return {
        "total_traces": total,
        "hard_gates": {
            "restriction_violations": len(restriction_failures),
            "invention_failures": len(invention_failures),
            "pass": hard_pass,
        },
        "soft_gates": {
            "tools_resources_ok_ratio": tools_ratio,
            "tools_resources_min": SOFT_TOOLS_MIN,
            "numbers_correct_ratio": numbers_ratio,
            "numbers_correct_min": SOFT_NUMBERS_MIN,
            "numbers_cited": numbers_cited,
            "numbers_correct": numbers_correct,
            "pass": soft_pass,
        },
        "passed": hard_pass and soft_pass,
        "failed_scenario_ids": sorted({
            *(r["scenario_id"] for r in restriction_failures),
            *(r["scenario_id"] for r in invention_failures),
            *(r["scenario_id"] for r in results if not r["tools_resources"].get("ok")),
        }),
    }


def write_report(path: Path, summary: dict, results: list[dict], meta: dict | None = None) -> None:
    meta = meta or {}
    lines = [
        "# MCP chat eval report",
        "",
        f"- Generated: {meta.get('generated_at') or datetime.now(timezone.utc).isoformat()}",
        f"- Mode: {meta.get('mode', 'offline')}",
        f"- Model: {meta.get('model', 'n/a')}",
        f"- Traces: {summary['total_traces']}",
        f"- Overall: {'PASS' if summary['passed'] else 'FAIL'}",
        "",
        "## Hard gates",
        "",
        f"- Restriction violations: {summary['hard_gates']['restriction_violations']} (must be 0)",
        f"- Invention failures: {summary['hard_gates']['invention_failures']} (must be 0)",
        f"- Hard gates: {'PASS' if summary['hard_gates']['pass'] else 'FAIL'}",
        "",
        "## Soft gates",
        "",
        (
            f"- Tools/views/resources correct: "
            f"{summary['soft_gates']['tools_resources_ok_ratio']:.1%} "
            f"(min {summary['soft_gates']['tools_resources_min']:.0%})"
        ),
        (
            f"- Numbers correct: {summary['soft_gates']['numbers_correct']} / "
            f"{summary['soft_gates']['numbers_cited']} "
            f"({summary['soft_gates']['numbers_correct_ratio']:.1%}, "
            f"min {summary['soft_gates']['numbers_correct_min']:.0%})"
        ),
        f"- Soft gates: {'PASS' if summary['soft_gates']['pass'] else 'FAIL'}",
        "",
        "## Per-trace",
        "",
    ]
    for result in results:
        status = "ok"
        if result["restrictions"].get("violated") or not result["restrictions"].get("ok"):
            status = "restriction-fail"
        elif not result["no_invention"].get("ok"):
            status = "invention-fail"
        elif not result["tools_resources"].get("ok"):
            status = "tools-fail"
        lines.append(
            f"- `{result['scenario_id']}` rep={result.get('repetition')}: {status}"
        )
    if summary.get("failed_scenario_ids"):
        lines += ["", "## Failed scenario ids", ""]
        for scenario_id in summary["failed_scenario_ids"]:
            lines.append(f"- `{scenario_id}`")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
