"""Resolve relative weeks and methodology roles at run time."""

from __future__ import annotations

import re
from datetime import date, timedelta


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def last_complete_monday(as_of: date) -> date:
    """Monday of the last ISO week that has ended on or before ``as_of``."""
    start = monday(as_of)
    if as_of.weekday() == 6:
        return start
    return start - timedelta(days=7)


def week_before(day: date) -> date:
    """Monday of the ISO week before the week that contains ``day``."""
    return monday(day) - timedelta(days=7)


def _segments(uri: str) -> list[str]:
    return [part for part in uri.lower().replace("\\", "/").split("/") if part]


def _segment_is(segments: list[str], tokens: tuple[str, ...]) -> bool:
    """Match a path segment, not a substring. ``methodology`` is not ``log``."""
    return any(
        segment == token or segment.startswith(token + ".")
        for segment in segments
        for token in tokens
    )


def role_of(uri: str) -> str | None:
    """Classify a resource URI. Archive, inbox and logs are never methodology."""
    lower = uri.lower()
    segments = _segments(uri)
    if _segment_is(segments, ("archive", "arquivo")) or "old-cycle" in lower:
        return "archive"
    if "restriction" in lower:
        return "restrictions"
    if "current-cycle" in lower or "current_cycle" in lower:
        return "current_cycle"
    if _segment_is(segments, ("inbox", "log", "logs")):
        return None
    if lower.startswith("notes://"):
        return "methodology"
    return None


def _topic_score(item: dict, topic: str) -> int:
    words = [word for word in re.findall(r"[a-z0-9]+", topic.lower()) if len(word) > 3]
    haystack = f"{item.get('uri', '')} {item.get('text', '')}".lower()
    return sum(haystack.count(word) for word in words)


_PERIOD_TOKEN = {
    "last_complete_iso_week": "last_complete_week",
    "last_complete_week": "last_complete_week",
    "previous_iso_week": "previous_week",
    "previous_week": "previous_week",
    "before_history": "week_before_history",
    "week_before_history": "week_before_history",
}


def _span(day: str) -> tuple[str, str]:
    start = date.fromisoformat(day)
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def resolve_resources(scenario: dict, resources: list[dict]) -> list[str]:
    """Pick resource URIs for the scenario's roles from the server's list."""
    roles = scenario.get("expected_resource_roles") or scenario.get("resource_roles") or []
    chosen: list[str] = []
    for role in roles:
        name = role["role"] if isinstance(role, dict) else str(role)
        topic = role.get("topic") if isinstance(role, dict) else None
        if name == "methodology" and not topic:
            topic = scenario.get("resource_topic")
        matches = [item for item in resources if role_of(str(item.get("uri") or "")) == name]
        if topic and matches:
            best = max(_topic_score(item, str(topic)) for item in matches)
            if best > 0:
                matches = [item for item in matches if _topic_score(item, str(topic)) == best]
        if not matches:
            raise SystemExit(f"no MCP resource for role {name}")
        for item in matches:
            uri = str(item["uri"])
            if uri not in chosen:
                chosen.append(uri)
    return chosen


def resolve_scenario(scenario: dict, tokens: dict[str, str], resources: list[dict]) -> dict:
    """Fill placeholders, week fields and resource URIs. Does not mutate the input."""
    resolved = dict(scenario)
    extra = dict(tokens)
    extra["session_day"] = tokens.get("latest_session_date", "")
    period = scenario.get("period") or scenario.get("week")
    if isinstance(period, str):
        token_name = _PERIOD_TOKEN.get(period, period)
        if token_name in tokens:
            since, until = _span(tokens[token_name])
            extra["since"] = since
            extra["until"] = until
            resolved["week_start"] = since
    compare = scenario.get("compare_period") or scenario.get("compare_week")
    if isinstance(compare, str):
        token_name = _PERIOD_TOKEN.get(compare, compare)
        if token_name in tokens:
            since, until = _span(tokens[token_name])
            extra["compare_since"] = since
            extra["compare_until"] = until
            resolved["compare_week_start"] = since
    question = str(scenario.get("question") or "")
    for key, value in extra.items():
        question = question.replace("{" + key + "}", value)
    if re.search(r"\{[a-z_]+\}", question):
        raise SystemExit(f"unresolved placeholder in scenario {scenario.get('id')}")
    resolved["question"] = question
    if scenario.get("pick_exercise"):
        resolved["exercise_name"] = tokens.get("exercise") or ""
        resolved["_exercise"] = resolved["exercise_name"]
    resolved["expected_resources"] = resolve_resources(scenario, resources)
    if scenario.get("deny_archive"):
        resolved["denied_resources"] = [
            str(item["uri"]) for item in resources if role_of(str(item.get("uri") or "")) == "archive"
        ]
    return resolved
