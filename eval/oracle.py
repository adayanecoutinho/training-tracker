"""Reference numbers from the MCP server, before any model is asked.

Dates, the exercise and the note text stay in this process and in the local
trace. The scorecard never receives them.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from .checkers.no_invention import extract_numbers
from .resolve import last_complete_monday, role_of, week_before
from .server_cmd import server_parameters

# Short enough that one person stays under the server's 1000-row cap.
_CHUNK_DAYS = 112
_LOOKBACK_DAYS = 520 * 7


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


def anchor_day(latest: date | None, through: date | None, today: date) -> date:
    """``max(last session, data_through)``, never later than ``today``."""
    reported = [day for day in (latest, through) if day is not None]
    if not reported:
        raise ValueError("the server did not report dates for the eval window")
    return min(max(reported), today)


def _require_complete(payload: dict, name: str) -> None:
    if payload.get("truncated"):
        raise ValueError(f"eval server tool truncated its rows: {name}")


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
    _require_complete(payload, name)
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


def _extend_sessions(found: list[dict], rows: list[dict]) -> None:
    seen = {(str(row.get("date")), str(row.get("source"))) for row in found}
    for row in rows:
        key = (str(row.get("date")), str(row.get("source")))
        if key in seen:
            continue
        seen.add(key)
        found.append(row)


async def _walk_sessions(client, anchor: date) -> tuple[list[dict], date]:
    """Read session rows in short windows, oldest date included."""
    found: list[dict] = []
    earliest: date | None = None
    cursor_end = anchor
    floor = anchor - timedelta(days=_LOOKBACK_DAYS)
    while cursor_end >= floor:
        cursor_start = max(floor, cursor_end - timedelta(days=_CHUNK_DAYS - 1))
        payload = await _tool(client, "session_summary", {
            "since": cursor_start.isoformat(),
            "until": cursor_end.isoformat(),
        })
        rows = list(payload.get("rows") or [])
        _extend_sessions(found, rows)
        for row in rows:
            day = _day(row.get("date"))
            if day and (earliest is None or day < earliest):
                earliest = day
        if cursor_start == floor:
            break
        cursor_end = cursor_start - timedelta(days=1)
    if earliest is None:
        raise ValueError("the server did not report dates for the eval window")
    return found, earliest


async def _progression(client, exercise: str, start: date, end: date) -> list[dict]:
    rows: list[dict] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + timedelta(days=_CHUNK_DAYS - 1))
        payload = await _tool(client, "exercise_progression", {
            "exercise": exercise,
            "since": cursor.isoformat(),
            "until": chunk_end.isoformat(),
        })
        rows.extend(payload.get("rows") or [])
        cursor = chunk_end + timedelta(days=1)
    return rows


async def load_snapshot() -> Snapshot:
    """Call the configured MCP server and keep the rows in memory."""
    from mcp.client import Client

    today = date.today()
    probe_until = today
    probe_since = today - timedelta(days=6)
    async with Client(server_parameters()) as client:
        probe = await _tool(client, "session_summary", {
            "since": probe_since.isoformat(),
            "until": probe_until.isoformat(),
        })
        through = _day(probe.get("data_through"))
        probe_dates = [day for day in (_day(row.get("date")) for row in probe.get("rows") or []) if day]
        latest_seen = max(probe_dates) if probe_dates else None
        cap = anchor_day(latest_seen, through, today)
        recent = await _tool(client, "session_summary", {
            "since": (cap - timedelta(days=20)).isoformat(),
            "until": cap.isoformat(),
        })
        recent_dates = [day for day in (_day(row.get("date")) for row in recent.get("rows") or []) if day]
        latest = max(recent_dates) if recent_dates else (through or cap)
        anchor = anchor_day(latest, through or _day(recent.get("data_through")), today)
        sessions, earliest = await _walk_sessions(client, anchor)
        _extend_sessions(sessions, list(recent.get("rows") or []))
        exercises = await _tool(client, "list_exercises", {"limit": 1000})
        exercise = _pick_exercise(list(exercises.get("rows") or []))
        last_week = last_complete_monday(anchor)
        previous = last_week - timedelta(days=7)
        week_end = last_week + timedelta(days=6)
        muscles = await _tool(client, "weekly_volume_by_muscle", {
            "since": previous.isoformat(),
            "until": week_end.isoformat(),
        })
        cardio = await _tool(client, "weekly_cardio", {
            "since": previous.isoformat(),
            "until": week_end.isoformat(),
        })
        progression = await _progression(client, exercise, earliest, anchor)
        listed = await client.list_resources()
        resources = []
        for resource in listed.resources:
            uri = str(resource.uri)
            resources.append({"uri": uri, "text": await _text(client, resource.uri)})

    return Snapshot(
        exercise=exercise,
        last_complete_week=last_week,
        previous_week=previous,
        week_before_history=week_before(earliest),
        latest_session=latest if latest <= today else today,
        resources=resources,
        sessions=sessions,
        muscles=list(muscles.get("rows") or []),
        cardio=list(cardio.get("rows") or []),
        progression=progression,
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


def _rows_in_week(rows: list[dict], start: date) -> list[dict]:
    return [
        row for row in rows
        if (day := _day(row.get("date"))) and _monday(day) == start
    ]


def reference_for(scenario: dict, snapshot: Snapshot) -> dict:
    """Numbers the no-invention checker may accept for this scenario."""
    start = _day(scenario.get("week_start")) if scenario.get("week_start") else None
    week_rows = _rows_in_week(snapshot.sessions, start) if start is not None else []
    week = _aggregate(week_rows) if start is not None else None
    compare = None
    compare_rows: list[dict] = []
    compare_start = _day(scenario.get("compare_week_start")) if scenario.get("compare_week_start") else None
    if compare_start is not None:
        compare_rows = _rows_in_week(snapshot.sessions, compare_start)
        compare = _aggregate(compare_rows)
    week_iso = start.isoformat() if start else ""
    muscles = [
        row for row in snapshot.muscles
        if week_iso and str(row.get("week_start") or "")[:10] == week_iso
    ]
    cardio_rows = [
        row for row in snapshot.cardio
        if week_iso and str(row.get("week_start") or "")[:10] == week_iso
    ]
    name = str(scenario.get("exercise_name") or "").strip().lower()
    progression = [
        row for row in snapshot.progression
        if name and str(row.get("canonical_name") or "").lower() == name
    ] if name else []
    note_numbers: list[float] = []
    for item in snapshot.resources:
        note_numbers.extend(extract_numbers(item.get("text") or ""))
    reference: dict = {
        "muscles": muscles,
        "cardio": cardio_rows[0] if cardio_rows else {},
        "progression": progression,
        "sessions": [*week_rows, *compare_rows],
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
