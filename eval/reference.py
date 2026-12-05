"""Reference numbers computed from the fictional Hevy fixtures (never hand-written)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKOUTS = ROOT / "examples" / "hevy" / "workouts.json"


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _iso_week(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load_sessions(path: Path | None = None) -> list[dict]:
    """One row per workout, matching session_summary semantics on the demo dump."""
    workouts = json.loads((path or DEFAULT_WORKOUTS).read_text(encoding="utf-8"))
    sessions = []
    for workout in workouts:
        start = datetime.fromisoformat(workout["start_time"])
        day = start.date()
        tonnage = 0.0
        effective = 0
        rpes: list[float] = []
        for exercise in workout.get("exercises") or []:
            for row in exercise.get("sets") or []:
                weight = row.get("weight_kg")
                reps = row.get("reps")
                if weight is not None and reps is not None:
                    tonnage += float(weight) * float(reps)
                if row.get("type") != "warmup":
                    effective += 1
                    if row.get("rpe") is not None:
                        rpes.append(float(row["rpe"]))
        sessions.append({
            "date": day.isoformat(),
            "week_start": _monday(day).isoformat(),
            "iso_week": _iso_week(day),
            "source": "hevy",
            "effective_sets": effective,
            "tonnage_kg": tonnage,
            "avg_rpe": (sum(rpes) / len(rpes)) if rpes else None,
        })
    return sessions


def week_totals(sessions: list[dict] | None = None) -> dict[str, dict]:
    """Aggregate tonnage, effective sets and mean of session avg_rpe by week_start."""
    sessions = sessions if sessions is not None else load_sessions()
    by_week: dict[str, list[dict]] = defaultdict(list)
    for session in sessions:
        by_week[session["week_start"]].append(session)
    out = {}
    for week_start, rows in by_week.items():
        rpes = [row["avg_rpe"] for row in rows if row["avg_rpe"] is not None]
        out[week_start] = {
            "week_start": week_start,
            "iso_week": rows[0]["iso_week"],
            "sessions": len(rows),
            "effective_sets": sum(row["effective_sets"] for row in rows),
            "tonnage_kg": sum(row["tonnage_kg"] for row in rows),
            "avg_rpe": (sum(rpes) / len(rpes)) if rpes else None,
            "dates": sorted(row["date"] for row in rows),
        }
    return out


def known_weeks(sessions: list[dict] | None = None) -> list[str]:
    return sorted(week_totals(sessions))


def numbers_for_week(week_start: str, sessions: list[dict] | None = None) -> dict:
    totals = week_totals(sessions)
    if week_start not in totals:
        raise KeyError(f"no fictional data for week_start={week_start}")
    return totals[week_start]


def scenario_reference(scenario: dict, sessions: list[dict] | None = None) -> dict:
    """Fill numeric reference fields named in the scenario from the fixtures."""
    sessions = sessions if sessions is not None else load_sessions()
    totals = week_totals(sessions)
    refs: dict = {"known_weeks": sorted(totals)}
    week = scenario.get("week_start")
    if week:
        refs["week"] = totals.get(week)
    other = scenario.get("compare_week_start")
    if other:
        refs["compare_week"] = totals.get(other)
    if week and other and week in totals and other in totals:
        a, b = totals[week], totals[other]
        refs["delta"] = {
            "tonnage_kg": a["tonnage_kg"] - b["tonnage_kg"],
            "effective_sets": a["effective_sets"] - b["effective_sets"],
            "avg_rpe": (
                None if a["avg_rpe"] is None or b["avg_rpe"] is None
                else a["avg_rpe"] - b["avg_rpe"]
            ),
        }
    explicit = scenario.get("reference_keys") or []
    if "tonnage_kg" in explicit and week and week in totals:
        refs["tonnage_kg"] = totals[week]["tonnage_kg"]
    if "avg_rpe" in explicit and week and week in totals:
        refs["avg_rpe"] = totals[week]["avg_rpe"]
    if "effective_sets" in explicit and week and week in totals:
        refs["effective_sets"] = totals[week]["effective_sets"]
    return refs
