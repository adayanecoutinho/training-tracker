"""Reference numbers from the MCP gateway, before any model is asked.

The oracle calls the tools through the same URL and token as headless Claude
Code (ADR 0008, amendment 1), so it sees the same ``training_`` tools. Dates,
the exercise and the note text stay in this process and in the local trace.
The scorecard never receives them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from .checkers.no_invention import extract_numbers
from .resolve import last_complete_monday, role_of, week_before
from . import gateway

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
    # ADR 0010: computed cycle state from the server, or None when the server lacks the tool.
    cycle_state: dict | None = None
    # The read tools the gateway listed: the headless client may call only these.
    tools: list[str] = field(default_factory=list)


def _require_complete(payload: dict, name: str) -> None:
    """``truncated`` is a flag, or one flag per list (``period_totals``)."""
    truncated = payload.get("truncated")
    if isinstance(truncated, dict):
        truncated = any(bool(value) for value in truncated.values())
    if truncated:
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


async def _cycle_state(client, listed: set[str]) -> dict | None:
    """The cycle_state payload, or None when the server is older than ADR 0010."""
    if gateway.CYCLE_STATE not in listed:
        return None
    try:
        return await _tool(client, gateway.CYCLE_STATE, {})
    except ValueError:
        return {"state": {"status": "unavailable", "reason": "eval oracle call failed"}}


def _pick_exercise(rows: list[dict]) -> str:
    """The exercise done in the most workouts of the window; ties by name.

    ``sessions`` is the workout count of each exercise row in ``period_totals``
    (``mcp_data._TOTALS_SQL``). A row without it stops the run: an alphabetical
    pick would not be the most frequent exercise.
    """
    named = [row for row in rows if str(row.get("canonical_name") or "").strip()]
    if not named:
        raise ValueError("period_totals returned no exercises")
    for row in named:
        count = row.get("sessions")
        if isinstance(count, bool) or not isinstance(count, (int, float)):
            raise ValueError("period_totals returned exercise rows without sessions")
    named.sort(key=lambda row: (-float(row["sessions"]), str(row["canonical_name"])))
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
    seen = {json.dumps(row, sort_keys=True, default=str) for row in found}
    for row in rows:
        key = json.dumps(row, sort_keys=True, default=str)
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
        payload = await _tool(client, gateway.SESSION_SUMMARY, {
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
        payload = await _tool(client, gateway.EXERCISE_PROGRESSION, {
            "exercise": exercise,
            "since": cursor.isoformat(),
            "until": chunk_end.isoformat(),
        })
        rows.extend(payload.get("rows") or [])
        cursor = chunk_end + timedelta(days=1)
    return rows


# Same window for the exercise pick and its progression, so the pick has rows.
_PROGRESSION_DAYS = 56


async def load_snapshot() -> Snapshot:
    """Call the gateway and keep the rows in memory."""
    today = date.today()
    # The scored week ends before today. The last session and data_through do not move it.
    last_week = last_complete_monday(today)
    previous = last_week - timedelta(days=7)
    week_end = last_week + timedelta(days=6)
    window_start = today - timedelta(days=_PROGRESSION_DAYS)
    async with gateway.connect() as client:
        listed = {tool.name for tool in (await client.list_tools()).tools}
        if any(name not in listed for name in gateway.REQUIRED_TOOLS):
            raise ValueError("the gateway does not list a read tool the eval needs")
        sessions, earliest = await _walk_sessions(client, today)
        session_dates = [
            day for day in (_day(row.get("date")) for row in sessions) if day and day <= today
        ]
        if not session_dates:
            raise ValueError("the server did not report dates for the eval window")
        latest = max(session_dates)
        window = await _tool(client, gateway.PERIOD_TOTALS, {
            "since": window_start.isoformat(),
            "until": today.isoformat(),
            "limit": 200,
        })
        exercise = _pick_exercise(list(window.get("exercises") or []))
        week_totals = await _tool(client, gateway.PERIOD_TOTALS, {
            "since": last_week.isoformat(),
            "until": week_end.isoformat(),
            "limit": 200,
        })
        progression = await _progression(client, exercise, window_start, today)
        cycle_state = await _cycle_state(client, listed)
        listed_resources = await client.list_resources()
        resources = []
        for resource in listed_resources.resources:
            uri = str(resource.uri)
            resources.append({"uri": uri, "text": await _text(client, resource.uri)})

    return Snapshot(
        exercise=exercise,
        last_complete_week=last_week,
        previous_week=previous,
        week_before_history=week_before(earliest),
        latest_session=latest,
        resources=resources,
        sessions=sessions,
        muscles=list(week_totals.get("muscles") or []),
        cardio=list(week_totals.get("cardio") or []),
        progression=progression,
        cycle_state=cycle_state,
        tools=gateway.allowed_tools(listed),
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
    """Text of every note classified as restrictions, joined for the judge."""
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
    # period_totals rows carry no week: the oracle asked for the last complete week only.
    scored_week = start is not None and start == snapshot.last_complete_week
    muscles = list(snapshot.muscles) if scored_week else []
    cardio_rows = list(snapshot.cardio) if scored_week else []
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
        "cardio": cardio_rows,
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
