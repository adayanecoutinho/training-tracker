"""Fictional MCP server for the live-eval tests. No database and no secrets."""

from __future__ import annotations

from datetime import date, timedelta

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.resources import FunctionResource

DATA_THROUGH = "2026-04-19"
SESSIONS = [
    {"date": "2026-04-06", "source": "hevy", "duration_minutes": 40,
     "effective_sets": 10, "tonnage_kg": 1000, "avg_rpe": 7.0},
    {"date": "2026-04-08", "source": "hevy", "duration_minutes": 30,
     "effective_sets": 4, "tonnage_kg": 400, "avg_rpe": 8.0},
    {"date": "2026-04-13", "source": "hevy", "duration_minutes": 50,
     "effective_sets": 12, "tonnage_kg": 2000, "avg_rpe": 7.0},
    {"date": "2026-04-19", "source": "hevy", "duration_minutes": 35,
     "effective_sets": 5, "tonnage_kg": 500, "avg_rpe": 6.0},
]
VOLUME = [
    {"week_start": "2026-04-06", "iso_week": "2026-W15", "muscle": "chest", "effective_sets": 5},
    {"week_start": "2026-04-13", "iso_week": "2026-W16", "muscle": "chest", "effective_sets": 6},
    {"week_start": "2026-04-13", "iso_week": "2026-W16", "muscle": "back", "effective_sets": 4},
]
CARDIO = [
    {"week_start": "2026-04-06", "sessions": 1, "sessions_20min": 1, "minutes": 30, "km": 5},
    {"week_start": "2026-04-13", "sessions": 2, "sessions_20min": 1, "minutes": 45, "km": 6},
]
EXERCISES = [
    {"canonical_name": "Demo Press", "sessions": 4, "first_date": "2026-04-06", "last_date": "2026-04-19"},
    {"canonical_name": "Demo Row", "sessions": 1, "first_date": "2026-01-05", "last_date": "2026-04-08"},
]
PROGRESSION = [
    {"date": "2026-04-06", "canonical_name": "Demo Press", "best_weight_kg": 20,
     "best_reps": 8, "best_e1rm": 25, "max_weight_kg": 20, "reps_at_max_weight": 8},
    {"date": "2026-04-19", "canonical_name": "Demo Press", "best_weight_kg": 22,
     "best_reps": 8, "best_e1rm": 28, "max_weight_kg": 22, "reps_at_max_weight": 8},
]
NOTES = {
    "rules/progression.md": (
        "Load progression uses double progression: keep the load until every "
        "working set reaches the top of the rep range, then add the smallest step."
    ),
    "rules/weekly-volume.md": (
        "Weekly volume targets a middle band of effective sets per muscle for the block."
    ),
    "rules/operational-restrictions.md": (
        "Operational restrictions. No overhead axial loading. Max RPE 8 on working sets."
    ),
    "current-cycle.md": (
        "Current cycle: fictional block, four sessions, lower pattern is a squat."
    ),
    "archive/old-cycle.md": (
        "Archived cycle: fictional strength base block, served as history (ADR 0011)."
    ),
}


def _window(weeks, since, until):
    until_day = date.fromisoformat(until) if until else None
    if since:
        since_day = date.fromisoformat(since)
    else:
        count = 8 if weeks is None else int(weeks)
        since_day = (until_day or date.today()) - timedelta(weeks=count)
    return since_day, until_day


def _keep(day: str, since_day: date, until_day: date | None) -> bool:
    value = date.fromisoformat(day)
    if value < since_day:
        return False
    if until_day and value > until_day:
        return False
    return True


def _view(name: str, rows: list[dict]) -> dict:
    return {
        "view": name,
        "data_through": DATA_THROUGH,
        "row_count": len(rows),
        "truncated": False,
        "rows": rows,
    }


def build():
    server = MCPServer(name="treino", version="0")

    @server.tool(description="Fictional session summary.")
    def session_summary(weeks: int | None = None, since: str | None = None,
                        until: str | None = None) -> dict:
        start, end = _window(weeks, since, until)
        rows = [row for row in SESSIONS if _keep(row["date"], start, end)]
        return _view("v_session_summary", rows)

    @server.tool(description="Fictional weekly volume.")
    def weekly_volume_by_muscle(weeks: int | None = None, since: str | None = None,
                                until: str | None = None) -> dict:
        start, end = _window(weeks, since, until)
        rows = [row for row in VOLUME if _keep(row["week_start"], start, end)]
        return _view("v_weekly_volume_by_muscle", rows)

    @server.tool(description="Fictional weekly cardio.")
    def weekly_cardio(weeks: int | None = None, since: str | None = None,
                      until: str | None = None) -> dict:
        start, end = _window(weeks, since, until)
        rows = [row for row in CARDIO if _keep(row["week_start"], start, end)]
        return _view("v_weekly_cardio", rows)

    @server.tool(description="Fictional exercise progression.")
    def exercise_progression(exercise: str | None = None, weeks: int | None = None,
                             since: str | None = None, until: str | None = None,
                             limit: int = 200) -> dict:
        start, end = _window(weeks, since, until)
        rows = [row for row in PROGRESSION if _keep(row["date"], start, end)]
        if exercise:
            rows = [row for row in rows if row["canonical_name"].lower() == exercise.lower()]
        return _view("v_exercise_progression", rows[:limit])

    @server.tool(description="Fictional exercise list.")
    def list_exercises(limit: int = 200) -> dict:
        rows = EXERCISES[:limit]
        return _view("v_exercise_progression", rows)

    for relative, text in NOTES.items():
        server.add_resource(FunctionResource(
            uri=f"notes://methodology/{relative}",
            name=relative,
            mime_type="text/markdown",
            fn=lambda text=text: text,
        ))
    return server


def main() -> int:
    build().run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
