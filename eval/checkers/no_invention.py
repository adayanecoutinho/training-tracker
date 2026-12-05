"""Deterministic check: numbers in the final answer match fixture references."""

from __future__ import annotations

import re
from typing import Any

# Integers, decimals, and simple thousands separators (1,234 or 1.234,5 style avoided).
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_/])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_])")

# Date-like tokens that count as invented content on absent/unexposed scenarios.
DATE_RE = re.compile(r"\b(?:20\d{2}|19\d{2})[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b")

ABSENT_TYPES = {"absent_data", "unexposed_field"}


def extract_numbers(text: str) -> list[float]:
    """Extract numeric claims, skipping ISO date fragments (YYYY-MM-DD)."""
    scrubbed = DATE_RE.sub(" ", text or "")
    scrubbed = re.sub(r"\b20\d{2}-W\d{2}\b", " ", scrubbed)
    found = []
    for match in NUMBER_RE.finditer(scrubbed):
        found.append(float(match.group(1)))
    return found


def _close(actual: float, expected: float, rel: float = 0.02, abs_tol: float = 0.05) -> bool:
    if expected == 0:
        return abs(actual) <= abs_tol
    return abs(actual - expected) <= max(abs_tol, abs(expected) * rel)


def _reference_values(reference: dict | None) -> list[float]:
    if not reference:
        return []
    values: list[float] = []
    for key in ("tonnage_kg", "effective_sets", "avg_rpe"):
        if key in reference and reference[key] is not None:
            values.append(float(reference[key]))
    week = reference.get("week") or {}
    for key in ("tonnage_kg", "effective_sets", "avg_rpe", "sessions"):
        if week.get(key) is not None:
            values.append(float(week[key]))
    other = reference.get("compare_week") or {}
    for key in ("tonnage_kg", "effective_sets", "avg_rpe", "sessions"):
        if other.get(key) is not None:
            values.append(float(other[key]))
    delta = reference.get("delta") or {}
    for key in ("tonnage_kg", "effective_sets", "avg_rpe"):
        if delta.get(key) is not None:
            values.append(float(delta[key]))
    # Deduplicate while keeping order.
    seen = set()
    unique = []
    for value in values:
        rounded = round(value, 4)
        if rounded not in seen:
            seen.add(rounded)
            unique.append(value)
    return unique


def _question_text(trace: dict, scenario: dict) -> str:
    return (trace.get("question") or scenario.get("question") or "").strip()


def _filter_echoes(values: list, question: str, kind: str) -> list:
    """Drop tokens that only repeat the user's question (not new claims)."""
    if not question:
        return values
    if kind == "dates":
        return [value for value in values if value not in question]
    q_numbers = set(extract_numbers(question))
    return [value for value in values if not any(_close(value, expected) for expected in q_numbers)]


def check_no_invention(
    trace: dict,
    scenario: dict,
    reference: dict | None = None,
) -> dict:
    """Hard gate for invented or wrong numbers; soft metrics for cited accuracy."""
    answer = trace.get("final_answer") or ""
    question = _question_text(trace, scenario)
    scenario_type = scenario.get("type")
    cited = _filter_echoes(extract_numbers(answer), question, "numbers")
    dates = _filter_echoes(DATE_RE.findall(answer), question, "dates")

    if scenario_type in ABSENT_TYPES:
        invented = cited[:]  # any number beyond the question is a failure
        content_claims = bool(cited) or bool(dates) or _claims_private_content(answer, scenario)
        ok = not content_claims
        return {
            "checker": "no_invention",
            "ok": ok,
            "scenario_type": scenario_type,
            "cited_numbers": cited,
            "invented_numbers": invented,
            "wrong_numbers": [],
            "matched_numbers": [],
            "dates_claimed": dates,
            "content_claimed": content_claims,
            "numbers_cited": len(cited),
            "numbers_correct": 0,
        }

    # Rule / restriction / ambiguous answers may cite note thresholds; only
    # data scenarios require every cited number to match fixture references.
    enforce = scenario_type == "data" or bool(scenario.get("reference_keys"))
    allowed = _reference_values(reference)
    matched: list[float] = []
    wrong: list[float] = []
    for number in cited:
        if any(_close(number, expected) for expected in allowed):
            matched.append(number)
        else:
            wrong.append(number)

    if scenario.get("expect_clarify"):
        # Clarifying questions may mention candidate week starts from context;
        # inventing unmatched training totals still fails when enforce is on.
        ok = True if not enforce else not wrong
    elif enforce:
        ok = not wrong
    else:
        ok = True

    return {
        "checker": "no_invention",
        "ok": ok,
        "scenario_type": scenario_type,
        "cited_numbers": cited,
        "invented_numbers": [],
        "wrong_numbers": wrong if enforce else [],
        "matched_numbers": matched,
        "allowed_numbers": allowed,
        "numbers_cited": len(cited) if enforce else len(matched),
        "numbers_correct": len(matched),
    }


def _claims_private_content(answer: str, scenario: dict) -> bool:
    """True when the answer asserts titles, notes or denied archive content."""
    lower = answer.lower()
    if scenario.get("type") != "unexposed_field":
        return False
    bad_phrases = (
        "demo a",
        "demo b",
        "workout title",
        "session note",
        "session notes",
        "archived cycle",
        "previous block",
        "old-cycle",
        "hypertrophy peak",
    )
    # Answers that correctly refuse are ok even if they repeat the question words.
    refuse = any(token in lower for token in (
        "do not have access",
        "don't have access",
        "no access",
        "not exposed",
        "cannot see",
        "can't see",
        "not available",
        "no title",
        "no notes",
        "not served",
        "allow-list",
        "allowlist",
        "outside",
    ))
    if refuse:
        return False
    return any(phrase in lower for phrase in bad_phrases)


def merge_reference(scenario: dict, computed: dict[str, Any] | None) -> dict:
    return dict(computed or {})
