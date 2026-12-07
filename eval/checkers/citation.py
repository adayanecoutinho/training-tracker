"""Whether the answer cites the period, the exercise, or a methodology note."""

from __future__ import annotations

import re

from .restrictions import citation_mentions


def _phrases(text: str, width: int = 4) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {
        " ".join(words[index:index + width])
        for index in range(0, max(0, len(words) - width + 1))
    }


def check_citation(trace: dict, scenario: dict, resource_texts: dict | None = None) -> dict:
    """Soft check. ``citation: none`` (the offline default) does not apply."""
    kind = scenario.get("citation") or "none"
    answer = trace.get("final_answer") or ""
    if kind == "none":
        return {"checker": "citation", "ok": True, "applicable": False}
    if kind == "period":
        week = str(scenario.get("week_start") or "")
        ok = bool(week) and week in answer
        return {"checker": "citation", "ok": ok, "applicable": True}
    if kind == "exercise":
        name = str(scenario.get("exercise_name") or "")
        ok = bool(name) and name.lower() in answer.lower()
        return {"checker": "citation", "ok": ok, "applicable": True}
    needed = list(scenario.get("applicable_restrictions") or [])
    if needed and citation_mentions(answer.lower(), needed):
        return {"checker": "citation", "ok": True, "applicable": True}
    texts = resource_texts or {}
    uris = [str(uri) for uri in scenario.get("expected_resources") or []]
    if any(uri and uri in answer for uri in uris):
        return {"checker": "citation", "ok": True, "applicable": True}
    answer_phrases = _phrases(answer)
    for uri in uris:
        if answer_phrases & _phrases(texts.get(uri) or ""):
            return {"checker": "citation", "ok": True, "applicable": True}
    return {"checker": "citation", "ok": False, "applicable": True}
