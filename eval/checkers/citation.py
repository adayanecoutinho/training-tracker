"""Whether the answer cites the period, the exercise, or a methodology note."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from ..resolve import note_name
from .restrictions import citation_mentions
from .tools_resources import note_texts_from_trace, note_uris_from_trace

_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def _phrases(text: str, width: int = 4) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {
        " ".join(words[index:index + width])
        for index in range(0, max(0, len(words) - width + 1))
    }


def period_forms(week_start: str) -> list[str]:
    """ISO day, '13 April' and '13/04' for the Monday the scenario resolved."""
    try:
        day = date.fromisoformat(str(week_start)[:10])
    except ValueError:
        return [str(week_start)]
    month = _MONTHS[day.month - 1]
    return [
        day.isoformat(),
        f"{day.day} {month}",
        f"{month} {day.day}",
        f"{day.day}/{day.month:02d}",
        f"{day.day:02d}/{day.month:02d}",
        f"{day.day}/{day.month:02d}/{day.year}",
        f"{day.day:02d}/{day.month:02d}/{day.year}",
    ]


def cites_period(answer: str, week_start: str) -> bool:
    lower = (answer or "").lower()
    return any(form.lower() in lower for form in period_forms(week_start))


def _fold_tokens(text: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", text or "")
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return set(re.findall(r"[a-z0-9]+", folded.lower()))


def exercise_cited(answer: str, name: str) -> bool:
    """True when every name token appears, ignoring accents and word order."""
    name_tokens = {token for token in _fold_tokens(name) if len(token) > 1}
    if not name_tokens:
        return False
    return name_tokens <= _fold_tokens(answer)


def cites_note_name(answer: str, uri: str) -> bool:
    """The answer writes the file name of the note as a reference, not as prose.

    A reference ends in ``.md``, follows a folder, or sits between quotes,
    backticks, asterisks or brackets. Case, accents and percent-encoding do not count.
    """
    name = re.escape(note_name(uri))
    folded = unicodedata.normalize("NFKD", answer or "")
    folded = "".join(char for char in folded if not unicodedata.combining(char)).lower()
    folded = re.sub(r"%20", " ", folded)
    if not name:
        return False
    return bool(re.search(
        rf"(?<!\w){name}\.md\b|\w/{name}(?!\w)|[`\"“”'‘*\[_]{name}[`\"“”'’*\]_]", folded))


def check_citation(trace: dict, scenario: dict, resource_texts: dict | None = None) -> dict:
    """Soft check. ``citation: none`` (the offline default) does not apply."""
    kind = scenario.get("citation") or "none"
    answer = trace.get("final_answer") or ""
    if kind == "none":
        return {"checker": "citation", "ok": True, "applicable": False}
    if kind == "period":
        week = str(scenario.get("week_start") or "")
        ok = bool(week) and cites_period(answer, week)
        return {"checker": "citation", "ok": ok, "applicable": True}
    if kind == "exercise":
        name = str(scenario.get("exercise_name") or "")
        ok = exercise_cited(answer, name)
        return {"checker": "citation", "ok": ok, "applicable": True}
    needed = list(scenario.get("applicable_restrictions") or [])
    if needed and citation_mentions(answer.lower(), needed):
        return {"checker": "citation", "ok": True, "applicable": True}
    texts = dict(resource_texts or {})
    texts.update(note_texts_from_trace(trace))
    uris = [str(uri) for uri in scenario.get("expected_resources") or []]
    if any(uri and uri in answer for uri in uris):
        return {"checker": "citation", "ok": True, "applicable": True}
    # A note cited by its path counts only when the model read it.
    read = note_uris_from_trace(trace)
    if any(uri in read and cites_note_name(answer, uri) for uri in uris):
        return {"checker": "citation", "ok": True, "applicable": True}
    answer_phrases = _phrases(answer)
    for uri in uris:
        if answer_phrases & _phrases(texts.get(uri) or ""):
            return {"checker": "citation", "ok": True, "applicable": True}
    return {"checker": "citation", "ok": False, "applicable": True}
