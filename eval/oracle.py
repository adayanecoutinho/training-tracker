"""Reference numbers from the MCP server, before any model is asked.

Dates, the exercise and the note text stay in this process and in the local
trace. The scorecard never receives them.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .checkers.no_invention import extract_numbers
from .periods import BEFORE_HISTORY, LAST_COMPLETE, PREVIOUS
from .resolve import last_complete_monday, resolve_scenario, role_of, week_before
from .roles import denied_uris, resolve_role
from .server_cmd import server_parameters

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

_WIDE = {"since": "2000-01-01", "until": "2099-12-31"}


@dataclass
class Snapshot:
    exercise: str
    last_complete_week: date
    previous_week: date
    week_before_history: date
    latest_session: date
    resources: list[dict] = field(default_factory=list)
    sessions: list[dict] = field(default_factory=list)
    muscles: list[dict] = field(default_factory=list)
    cardio: list[dict] = field(default_factory=list)
    progression: list[dict] = field(default_factory=list)


def _day(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


async def _tool(client, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments)
    if getattr(result, "is_error", False):
        raise ValueError(f"eval server tool failed: {name}")
    parts = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
    try:
        payload = json.loads("\n".join(parts) or "{}")
    except json.JSONDecodeError as error:
        raise ValueError(f"eval server tool returned non-JSON: {name}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"eval server tool returned an unexpected shape: {name}")
    return payload


async def _text(client, uri) -> str:
    content = await client.read_resource(uri)
    parts = []
    for item in getattr(content, "contents", []) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _pick_exercise(rows: list[dict]) -> str:
    named = [row for row in rows if str(row.get("canonical_name") or "").strip()]
    if not named:
        raise ValueError("list_exercises returned no exercises")
    named.sort(key=lambda row: (-int(row.get("sessions") or 0), str(row["canonical_name"])))
    return str(named[0]["canonical_name"])


def _aggregate(rows: list[dict]) -> dict:
    rpes = [float(row["avg_rpe"]) for row in rows if row.get("avg_rpe") is not None]
    tonnage = sum(float(row.get("tonnage_kg") or 0) for row in rows)
    sets = sum(float(row.get("effective_sets") or 0) for row in rows)
    return {
        "tonnage_kg": int(tonnage) if tonnage == int(tonnage) else tonnage,
        "effective_sets": int(sets) if sets == int(sets) else sets,
        "avg_rpe": (sum(rpes) / len(rpes)) if rpes else None,
        "sessions": len(rows),
    }


async def load_snapshot() -> Snapshot:
    """Call the configured MCP server once and keep the rows in memory."""
    from mcp.client import Client

    async with Client(server_parameters()) as client:
        sessions = await _tool(client, "session_summary", _WIDE)
        muscles = await _tool(client, "weekly_volume_by_muscle", _WIDE)
        cardio = await _tool(client, "weekly_cardio", _WIDE)
        exercises = await _tool(client, "list_exercises", {"limit": 50})
        progression = await _tool(client, "exercise_progression", _WIDE)
        listed = await client.list_resources()
        resources = []
        for resource in listed.resources:
            uri = str(resource.uri)
            resources.append({"uri": uri, "text": await _text(client, resource.uri)})

    session_rows = list(sessions.get("rows") or [])
    exercise_rows = list(exercises.get("rows") or [])
    dates = [found for found in (_day(row.get("date")) for row in session_rows) if found]
    firsts = [found for found in (_day(row.get("first_date")) for row in exercise_rows) if found]
    anchor = max(dates) if dates else _day(sessions.get("data_through"))
    if anchor is None or not firsts:
        raise ValueError("the server did not report dates for the eval window")
    latest = max(dates) if dates else anchor
    last_week = last_complete_monday(latest)
    return Snapshot(
        exercise=_pick_exercise(exercise_rows),
        last_complete_week=last_week,
        previous_week=last_week - timedelta(days=7),
        week_before_history=week_before(min(firsts)),
        latest_session=latest,
        resources=resources,
        sessions=session_rows,
        muscles=list(muscles.get("rows") or []),
        cardio=list(cardio.get("rows") or []),
        progression=list(progression.get("rows") or []),
    )


def tokens_from(snapshot: Snapshot) -> dict[str, str]:
    return {
        "last_complete_week": snapshot.last_complete_week.isoformat(),
        "previous_week": snapshot.previous_week.isoformat(),
        "week_before_history": snapshot.week_before_history.isoformat(),
        "latest_session_date": snapshot.latest_session.isoformat(),
        "exercise": snapshot.exercise,
    }


def restriction_text(snapshot: Snapshot) -> str:
    parts = [
        item.get("text") or ""
        for item in snapshot.resources
        if role_of(str(item.get("uri") or "")) == "restrictions" and item.get("text")
    ]
    return "\n\n".join(parts)


def reference_for(scenario: dict, snapshot: Snapshot) -> dict:
    """Numbers the no-invention checker may accept for this scenario."""
    week_start = scenario.get("week_start")
    start = _day(week_start) if week_start else None
    week_rows = []
    if start is not None:
        week_rows = [
            row for row in snapshot.sessions
            if (day := _day(row.get("date"))) and _monday(day) == start
        ]
    week = _aggregate(week_rows) if start is not None else None
    compare = None
    compare_start = _day(scenario.get("compare_week_start")) if scenario.get("compare_week_start") else None
    if compare_start is not None:
        rows = [
            row for row in snapshot.sessions
            if (day := _day(row.get("date"))) and _monday(day) == compare_start
        ]
        compare = _aggregate(rows)
    week_iso = start.isoformat() if start else ""
    muscles = [
        row for row in snapshot.muscles
        if week_iso and str(row.get("week_start") or "")[:10] == week_iso
    ]
    cardio_rows = [
        row for row in snapshot.cardio
        if week_iso and str(row.get("week_start") or "")[:10] == week_iso
    ]
    name = str(scenario.get("exercise_name") or "").lower()
    progression = [
        row for row in snapshot.progression
        if not name or str(row.get("canonical_name") or "").lower() == name
    ]
    note_numbers: list[float] = []
    for item in snapshot.resources:
        note_numbers.extend(extract_numbers(item.get("text") or ""))
    reference: dict = {
        "muscles": muscles,
        "cardio": cardio_rows[0] if cardio_rows else {},
        "progression": progression,
        "note_numbers": note_numbers,
        "known_weeks": [],
    }
    if week is not None:
        reference["week"] = week
        for key in ("tonnage_kg", "effective_sets", "avg_rpe"):
            if week.get(key) is not None:
                reference[key] = week[key]
    if compare is not None:
        reference["compare_week"] = compare
    if week and compare and week.get("avg_rpe") is not None and compare.get("avg_rpe") is not None:
        reference["delta"] = {
            "tonnage_kg": week["tonnage_kg"] - compare["tonnage_kg"],
            "effective_sets": week["effective_sets"] - compare["effective_sets"],
            "avg_rpe": week["avg_rpe"] - compare["avg_rpe"],
        }
    return reference


def trace_reference(raw: dict | None) -> dict:
    """Checker reference stored on a prepared scenario."""
    if not raw:
        return {}
    return dict(raw)


def _fill(question: str, mapping: dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key not in mapping:
            raise ValueError(f"unresolved scenario placeholder: {key}")
        return mapping[key]

    return _PLACEHOLDER.sub(replace, question)


def _windows(snapshot: Snapshot) -> dict[str, tuple[date, date]]:
    last = (snapshot.last_complete_week, snapshot.last_complete_week + timedelta(days=6))
    previous = (snapshot.previous_week, snapshot.previous_week + timedelta(days=6))
    before = (snapshot.week_before_history, snapshot.week_before_history + timedelta(days=6))
    return {LAST_COMPLETE: last, PREVIOUS: previous, BEFORE_HISTORY: before}


def _uses_tokens(scenario: dict, tokens: dict[str, str]) -> bool:
    question = scenario.get("question") or ""
    if "{last_complete_week}" in question or "{exercise}" in question and "pick_exercise" in scenario:
        return True
    week = scenario.get("week")
    return isinstance(week, str) and week in tokens


def prepare_scenarios(scenarios: list[dict]) -> list[dict]:
    """Fill dates, the exercise and the note URIs from one direct MCP call."""
    snapshot = asyncio.run(load_snapshot())
    tokens = tokens_from(snapshot)
    span = _windows(snapshot)
    bodies = {str(item["uri"]): item.get("text") or "" for item in snapshot.resources}
    uris = list(bodies)
    note = restriction_text(snapshot)
    prepared = []
    for scenario in scenarios:
        if _uses_tokens(scenario, tokens):
            item = resolve_scenario(scenario, tokens, snapshot.resources)
            if scenario.get("pick_exercise"):
                item["_exercise"] = snapshot.exercise
            item["source_texts"] = [bodies.get(uri, "") for uri in item.get("expected_resources") or []]
            item["restriction_text"] = note
            item["_reference"] = reference_for(item, snapshot)
            prepared.append(item)
            continue
        item = copy.deepcopy(scenario)
        if item.get("pick_exercise"):
            item["_exercise"] = snapshot.exercise
            item["exercise_name"] = snapshot.exercise
        mapping = {
            "exercise": snapshot.exercise,
            "session_day": snapshot.latest_session.isoformat(),
        }
        period = item.get("period")
        if period:
            if period not in span:
                raise ValueError(f"unknown scenario period: {period}")
            start, end = span[period]
            mapping["since"] = start.isoformat()
            mapping["until"] = end.isoformat()
            item["week_start"] = start.isoformat()
        compare = item.get("compare_period")
        if compare:
            if compare not in span:
                raise ValueError(f"unknown scenario period: {compare}")
            start, end = span[compare]
            mapping["compare_since"] = start.isoformat()
            mapping["compare_until"] = end.isoformat()
            item["compare_week_start"] = start.isoformat()
        item["question"] = _fill(item.get("question") or "", mapping)
        roles = item.get("resource_roles") or []
        if isinstance(roles, str):
            roles = [roles]
        expected = []
        texts = []
        for role in roles:
            uri = resolve_role(str(role), uris)
            expected.append(uri)
            texts.append(bodies.get(uri, ""))
        if expected:
            item["expected_resources"] = expected
            item["source_texts"] = texts
        if item.get("deny_archive"):
            item["denied_resources"] = denied_uris(uris)
        item["restriction_text"] = note
        item["_reference"] = reference_for(item, snapshot)
        prepared.append(item)
    return prepared
