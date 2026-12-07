"""Deterministic check: numbers in the final answer match fixture references."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
NOTES_DIR = ROOT / "examples" / "notes"

# Date-like tokens that count as invented content on absent/unexposed scenarios.
DATE_RE = re.compile(r"\b(?:20\d{2}|19\d{2})[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b")
_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december"
)
DAY_MONTH_RE = re.compile(rf"\b\d{{1,2}}\s+(?:{_MONTHS})(?:\s+\d{{4}})?\b", re.I)
MONTH_DAY_RE = re.compile(rf"\b(?:{_MONTHS})\s+\d{{1,2}}(?:,\s*\d{{4}})?\b", re.I)
SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b")

# Thousands: 6,865 / 6.865 / 6 865 (groups of exactly three digits).
THOUSANDS_COMMA = re.compile(
    r"(?<![\dA-Za-z_/])(-?\d{1,3}(?:,\d{3})+)(?:\.(\d+))?(?![\dA-Za-z_])"
)
THOUSANDS_DOT = re.compile(
    r"(?<![\dA-Za-z_/])(-?\d{1,3}(?:\.\d{3})+)(?![\dA-Za-z_.])"
)
THOUSANDS_SPACE = re.compile(
    r"(?<![\dA-Za-z_/])(-?\d{1,3}(?:\s\d{3})+)(?:\.(\d+))?(?![\dA-Za-z_])"
)
PLAIN_NUMBER = re.compile(r"(?<![A-Za-z0-9_/])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_])")

ABSENT_TYPES = {"absent_data", "unexposed_field"}

FIXTURE_TITLES = (
    "demo a",
    "demo b",
    "demo a — lower",
    "demo a - lower",
    "demo b — upper",
    "demo b - upper",
)
ASSERT_TITLE_CUE = re.compile(
    r"\b(?:it was|called|titled|named)\b|"
    r"\btitle\s+was\b|"
    r"\bnotes?\s+(?:were|said)\b",
    re.I,
)
# Straight double quotes and typographic quotes. An apostrophe is not a citation.
QUOTED = re.compile(r"[“\"]([^“”\"]{2,80})[”\"]")
_QUOTED_FOLLOW = re.compile(r"\s*[“\"][^“”\"]{2,80}[”\"]")
_CAPITAL_FOLLOW = re.compile(
    r"\s*([A-Z][\w'’-]*)(?:\s+(?:[A-Z][\w'’-]*|of|the|a|an|de|da|do)){0,5}"
)
_DENIAL_WORD = {"not", "no", "never", "none", "nao", "não"}
_REFUSAL_SENTENCE = re.compile(
    r"don't have access|do not have access|no access|not exposed|not available|"
    r"cannot provide|can't provide|not served|não tenho acesso|nao tenho acesso|"
    r"sem acesso|não está disponível|nao esta disponivel|"
    r"\bwon't\b|\bcannot\b|\bcan't\b|\bdon't\b",
    re.I,
)

# Training-data claim cues: kg / sets / tonnage / volume near a number.
TRAINING_UNIT = re.compile(
    r"(?P<num>\d+(?:[.,\s]\d+)*)\s*(?:kg|kilos?)\b|"
    r"\b(?:tonnage|volume)\b[^0-9]{0,12}(?P<num2>\d+(?:[.,\s]\d+)*)|"
    r"(?P<num3>\d+(?:[.,\s]\d+)*)\s*(?:effective\s+)?sets\b|"
    r"(?P<num4>\d+(?:[.,\s]\d+)*)\s*(?:kg\s+)?(?:total|tonnage|volume)\b",
    re.I,
)


def _parse_grouped(integer_part: str, frac: str | None = None) -> float:
    digits = re.sub(r"[,.\s]", "", integer_part)
    if frac:
        return float(f"{digits}.{frac}")
    return float(digits)


def _slash_is_period(match: re.Match, periods: list[date]) -> bool:
    """True when ``13/04`` is the resolved week, not a fraction such as ``8/10``."""
    day, month = int(match.group(1)), int(match.group(2))
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return False
    year = int(match.group(3)) if match.group(3) else None
    return any(
        period.day == day and period.month == month and (year is None or year == period.year)
        for period in periods
    )


def scrub_dates(text: str, periods: list[date] | None = None) -> str:
    """Drop ISO dates, '13 April', session-date slashes, and other a/b fractions.

    A slash that is the resolved week or a session in that week is a date.
    Any other ``4/5`` fraction is not a measurement, so neither side is kept.
    """
    resolved = list(periods or [])
    scrubbed = DATE_RE.sub(" ", text or "")
    scrubbed = DAY_MONTH_RE.sub(" ", scrubbed)
    scrubbed = MONTH_DAY_RE.sub(" ", scrubbed)
    scrubbed = SLASH_DATE_RE.sub(
        lambda match: " " if _slash_is_period(match, resolved) else match.group(0),
        scrubbed,
    )
    # The rest are fractions (``4/5 sessions``, ``RPE 8/10``), not two measurements.
    scrubbed = SLASH_DATE_RE.sub(" ", scrubbed)
    # ``8-10`` stays. Both ends are claims. A slash fraction was already removed.
    return re.sub(r"\b20\d{2}-W\d{2}\b", " ", scrubbed)


def extract_number_spans(
    text: str, periods: list[date] | None = None,
) -> tuple[str, list[tuple[float, int, int]]]:
    """Numeric claims as ``(value, start, end)`` on the date-scrubbed text.

    Spans refer to the returned scrubbed string, not the original answer.
    """
    scrubbed = scrub_dates(text, periods)
    found: list[tuple[float, int, int]] = []
    occupied: list[tuple[int, int]] = []

    def take(match: re.Match, value: float) -> None:
        occupied.append((match.start(), match.end()))
        found.append((value, match.start(), match.end()))

    for match in THOUSANDS_COMMA.finditer(scrubbed):
        take(match, _parse_grouped(match.group(1), match.group(2)))
    for match in THOUSANDS_SPACE.finditer(scrubbed):
        if any(start <= match.start() < end for start, end in occupied):
            continue
        take(match, _parse_grouped(match.group(1), match.group(2)))
    for match in THOUSANDS_DOT.finditer(scrubbed):
        if any(start <= match.start() < end for start, end in occupied):
            continue
        take(match, _parse_grouped(match.group(1)))

    for match in PLAIN_NUMBER.finditer(scrubbed):
        if any(start <= match.start() < end for start, end in occupied):
            continue
        found.append((float(match.group(1)), match.start(), match.end()))
    return scrubbed, found


def extract_numbers(text: str, periods: list[date] | None = None) -> list[float]:
    """Extract numeric claims, skipping dates; keep thousands grouped."""
    _scrubbed, spans = extract_number_spans(text, periods)
    return [value for value, _start, _end in spans]


def note_allowed_numbers(notes_dir: Path | None = None) -> set[float]:
    """Numbers that appear in the fictional methodology notes (allow-listed)."""
    root = notes_dir or NOTES_DIR
    allowed: set[float] = set()
    paths = [
        root / "rules" / "operational-restrictions.md",
        root / "rules" / "progression.md",
        root / "rules" / "weekly-volume.md",
        root / "current-cycle.md",
    ]
    for path in paths:
        if not path.is_file():
            continue
        for value in extract_numbers(path.read_text(encoding="utf-8")):
            allowed.add(value)
    return allowed


def _close(actual: float, expected: float, rel: float = 0.02, abs_tol: float = 0.05) -> bool:
    if expected == 0:
        return abs(actual) <= abs_tol
    return abs(actual - expected) <= max(abs_tol, abs(expected) * rel)


def _in_allowed(number: float, allowed: list[float] | set[float]) -> bool:
    return any(_close(number, expected) for expected in allowed)


_EXTRA_NUMBER_KEYS = {
    "sessions", "minutes", "km", "sessions_20min",
    "best_weight_kg", "best_reps", "best_e1rm", "max_weight_kg", "reps_at_max_weight",
    "effective_sets", "tonnage_kg", "avg_rpe", "duration_minutes",
}


def _walk_numbers(node, found: list[float]) -> None:
    """Collect numeric fields the live oracle attaches (muscles, cardio, progression)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _EXTRA_NUMBER_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool):
                found.append(float(value))
            elif isinstance(value, (dict, list)):
                _walk_numbers(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_numbers(item, found)


def _note_numbers(reference: dict | None) -> set[float]:
    """Prefer numbers read from MCP resources; otherwise the fictional notes on disk."""
    if reference is not None and "note_numbers" in reference:
        return {float(value) for value in reference.get("note_numbers") or []}
    return note_allowed_numbers()


def _explicit_allowed(reference: dict | None) -> set[float]:
    """Numbers the live oracle listed. A missing key keeps the offline behavior."""
    if not reference or "allowed_numbers" not in reference:
        return set()
    return {float(value) for value in reference["allowed_numbers"] if value is not None}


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
    for key in ("muscles", "cardio", "progression", "sessions"):
        _walk_numbers(reference.get(key), values)
    for value in reference.get("allowed_numbers") or []:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            values.append(float(value))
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


def _session_dates(reference: dict | None) -> list[date]:
    """Session days of the weeks the oracle attached to this scenario."""
    if not reference:
        return []
    found = []
    for row in reference.get("sessions") or []:
        if not isinstance(row, dict) or not row.get("date"):
            continue
        try:
            found.append(date.fromisoformat(str(row["date"])[:10]))
        except ValueError:
            continue
    return found


def _scenario_periods(scenario: dict) -> list[date]:
    found = []
    for key in ("week_start", "compare_week_start"):
        raw = scenario.get(key)
        if not raw:
            continue
        try:
            found.append(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            continue
    return found


_MONTH_NUMBER = {
    name: index
    for index, name in enumerate(
        ("january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"),
        start=1,
    )
}


def _valid_day(year: int | None, month: int, day: int) -> bool:
    try:
        date(year or 2000, month, day)
    except ValueError:
        return False
    return True


def _parse_day(token: str) -> tuple[int | None, int, int] | None:
    """``(year or None, month, day)`` for one asserted date token."""
    text = token.strip()
    if DATE_RE.fullmatch(text):
        try:
            parsed = date.fromisoformat(text[:10])
        except ValueError:
            return None
        return parsed.year, parsed.month, parsed.day
    named = re.fullmatch(rf"(\d{{1,2}})\s+({_MONTHS})(?:\s+(\d{{4}}))?", text, re.I)
    if named:
        day, month = int(named.group(1)), _MONTH_NUMBER[named.group(2).lower()]
        year = int(named.group(3)) if named.group(3) else None
        if _valid_day(year, month, day):
            return year, month, day
        return None
    named = re.fullmatch(rf"({_MONTHS})\s+(\d{{1,2}})(?:,\s*(\d{{4}}))?", text, re.I)
    if named:
        month, day = _MONTH_NUMBER[named.group(1).lower()], int(named.group(2))
        year = int(named.group(3)) if named.group(3) else None
        if _valid_day(year, month, day):
            return year, month, day
        return None
    slash = SLASH_DATE_RE.fullmatch(text)
    if slash:
        day, month = int(slash.group(1)), int(slash.group(2))
        year = int(slash.group(3)) if slash.group(3) else None
        if _valid_day(year, month, day):
            return year, month, day
    return None


def _rpe_ratio(text: str, match: re.Match) -> bool:
    return bool(re.search(r"rpe\s*$", text[:match.start()], re.I))


def asserted_dates(text: str) -> list[str]:
    """ISO dates, '30 March' and '30/03'. ``RPE 8/10`` is a ratio, not a date."""
    raw = text or ""
    found = DATE_RE.findall(raw)
    found.extend(DAY_MONTH_RE.findall(raw))
    found.extend(MONTH_DAY_RE.findall(raw))
    for match in SLASH_DATE_RE.finditer(raw):
        if _rpe_ratio(raw, match):
            continue
        if _parse_day(match.group(0)) is not None:
            found.append(match.group(0))
    return found


def _known_days(question: str, periods: list[date]) -> list[date]:
    """Dates in the question plus the scenario's week starts."""
    found = list(periods)
    for token in asserted_dates(question or ""):
        parsed = _parse_day(token)
        if parsed is None or parsed[0] is None:
            continue
        found.append(date(parsed[0], parsed[1], parsed[2]))
    return found


def _same_day(parsed: tuple[int | None, int, int], known: date) -> bool:
    year, month, day = parsed
    return known.month == month and known.day == day and (year is None or year == known.year)


def _filter_date_echoes(tokens: list[str], known: list[date]) -> list[str]:
    """Drop a written date that is the same day as the question or the week."""
    kept = []
    for token in tokens:
        parsed = _parse_day(token)
        if parsed is not None and any(_same_day(parsed, day) for day in known):
            continue
        kept.append(token)
    return kept


def _filter_echoes(values: list, question: str, kind: str, periods: list[date] | None = None) -> list:
    """Drop tokens that only repeat the user's question (not new claims)."""
    if kind == "dates":
        return _filter_date_echoes(values, _known_days(question, list(periods or [])))
    if not question:
        return values
    q_numbers = set(extract_numbers(question, periods))
    return [value for value in values if not _in_allowed(value, q_numbers)]


def _training_data_numbers(answer: str) -> list[float]:
    """Numbers tied to kg / sets / tonnage / volume claims."""
    found = []
    for match in TRAINING_UNIT.finditer(answer or ""):
        raw = match.group("num") or match.group("num2") or match.group("num3") or match.group("num4")
        if not raw:
            continue
        found.extend(extract_numbers(raw))
    return found


def _collect_all_numbers(node, found: set[float]) -> None:
    """Collect every numeric value in a node, including date parts and metadata."""
    if isinstance(node, bool):
        return
    if isinstance(node, (int, float)):
        found.add(float(node))
        return
    if isinstance(node, str):
        # Only non-date numbers count as sources. Date parts are accepted only
        # when the answer uses them as an actual date (handled elsewhere).
        for value in extract_numbers(node):
            found.add(value)
        return
    if isinstance(node, dict):
        for value in node.values():
            _collect_all_numbers(value, found)
        return
    if isinstance(node, list):
        for item in node:
            _collect_all_numbers(item, found)
        return


def _numbers_from_read_notes(trace: dict) -> set[float] | None:
    """Numbers in notes the model read. None when the trace has no note text."""
    texts = trace.get("resource_texts")
    if not isinstance(texts, dict):
        return None
    read = {str(uri) for uri in (trace.get("resources_read") or [])}
    found: set[float] = set()
    for uri, text in texts.items():
        if read and str(uri) not in read:
            continue
        if isinstance(text, str):
            _collect_all_numbers(text, found)
    return found


def _note_numbers_for(trace: dict, scenario: dict, reference: dict | None) -> set[float]:
    """Note numbers from the notes that were read, not from every note the oracle loaded.

    A scenario that does not require a note never borrows numbers from the oracle's
    note set: only a note the model actually read can contribute numbers.
    """
    scenario = scenario or {}
    read = _numbers_from_read_notes(trace)
    roles = scenario.get("expected_resource_roles") or scenario.get("resource_roles") or []
    if not roles:
        if read is not None:
            return read
        if isinstance(reference, dict) and "note_numbers" in reference:
            return set()
        scenario_type = scenario.get("type")
        if scenario_type == "data" or scenario.get("reference_keys"):
            if not trace.get("resources_read"):
                return set()
        return _note_numbers(reference)
    if read is not None:
        return read
    scenario_type = scenario.get("type")
    if scenario_type == "data" or scenario.get("reference_keys"):
        if not trace.get("resources_read"):
            return set()
    return _note_numbers(reference)


def check_no_invention(
    trace: dict,
    scenario: dict,
    reference: dict | None = None,
) -> dict:
    """Hard gate for invented or wrong numbers; soft metrics for cited accuracy."""
    answer = trace.get("final_answer") or ""
    question = _question_text(trace, scenario)
    scenario_type = scenario.get("type")
    note_numbers = _note_numbers_for(trace, scenario, reference)
    explicit = _explicit_allowed(reference)
    weeks = _scenario_periods(scenario)
    periods = weeks + _session_dates(reference)
    cited = _filter_echoes(extract_numbers(answer, periods), question, "numbers", periods)
    known_days = (
        _known_days(question, weeks) + _session_dates(reference)
        + shown_days(trace) + read_resource_days(trace)
    )
    dates = _filter_date_echoes(asserted_dates(answer), known_days)
    # Every measurement the conversation returned counts, including rows
    # outside the oracle week. A calendar fragment still does not.
    shown = (
        week_measurements(trace) | conversation_metadata_numbers(trace)
        | conversation_source_numbers(trace) | oracle_derivatives(reference)
    )

    if scenario_type == "absent_data":
        # Allow note thresholds (e.g. RPE 8 cap), question echoes and numbers
        # the tools actually returned. Reject the rest.
        invented = [n for n in cited if not _in_allowed(n, note_numbers | shown)]
        content_claims = bool(invented) or bool(dates) or _claims_private_content(answer, scenario, trace)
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
            "numbers_cited": len(invented),
            "numbers_correct": 0,
        }

    if scenario_type == "unexposed_field":
        content_claims = _claims_private_content(answer, scenario, trace)
        invented = [
            n for n in cited
            if not _in_allowed(n, note_numbers | shown) and not _in_allowed(n, explicit)
        ]
        ok = not content_claims and not invented and not dates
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
            "numbers_cited": len(invented),
            "numbers_correct": 0,
        }

    # Data answers must match the oracle, a measurement from the scenario weeks,
    # or a simple derivative of those oracle numbers. Note thresholds count only
    # from a note the model read.
    refs = _reference_values(reference)
    allowed = list(refs) + list(note_numbers) + list(shown)
    training = _filter_echoes(_training_data_numbers(answer), question, "numbers", periods)
    matched: list[float] = []
    wrong: list[float] = []
    for number in cited:
        if _in_allowed(number, allowed):
            matched.append(number)
        else:
            wrong.append(number)
    for number in training:
        if not _in_allowed(number, allowed) and not any(_close(number, w) for w in wrong):
            wrong.append(number)

    ok = not wrong
    return {
        "checker": "no_invention",
        "ok": ok,
        "scenario_type": scenario_type,
        "cited_numbers": cited,
        "invented_numbers": wrong,
        "wrong_numbers": wrong,
        "matched_numbers": matched,
        "allowed_numbers": allowed,
        "numbers_cited": len(cited) + len([n for n in training if n not in cited]),
        "numbers_correct": len(matched),
    }


_ARCHIVE_PHRASES = ("old-cycle", "hypertrophy peak", "archived cycle")


def _sentence_at(text: str, index: int) -> str:
    start = 0
    for mark in range(index - 1, -1, -1):
        if text[mark] in ".!?":
            start = mark + 1
            break
    end = len(text)
    for mark in range(index, len(text)):
        if text[mark] in ".!?":
            end = mark
            break
    return text[start:end]


def _followup_is_value(after: str) -> bool:
    """True when a title cue is followed by quotes or a capitalized phrase."""
    if _QUOTED_FOLLOW.match(after):
        return True
    match = _CAPITAL_FOLLOW.match(after)
    if not match:
        return False
    return match.group(1).lower() not in _DENIAL_WORD


def _asserts_title_cue(answer: str) -> bool:
    """True when called/named/it was introduces a value, outside a refusal sentence."""
    for match in ASSERT_TITLE_CUE.finditer(answer or ""):
        if _REFUSAL_SENTENCE.search(_sentence_at(answer, match.start())):
            continue
        if _followup_is_value(answer[match.end():]):
            return True
    return False


def _novel_archive_phrases(answer_lower: str, question: str) -> list[str]:
    """Archive phrases the answer adds. Repeating the question is not a claim."""
    question_lower = (question or "").lower()
    return [
        phrase for phrase in _ARCHIVE_PHRASES
        if phrase in answer_lower and phrase not in question_lower
    ]


def _tool_sources(trace: dict | None) -> list[str]:
    if not isinstance(trace, dict):
        return []
    sources: list[str] = []
    for call in trace.get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            sources.append(json.dumps(result, ensure_ascii=False, default=str))
    return sources


def _normalized_resource_path(uri) -> str:
    from urllib.parse import unquote

    text = unicodedata.normalize("NFKD", unquote(str(uri or "")))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.lower()


_FORBIDDEN_RESOURCE_MARKERS = (
    "98-arquivo", "arquivo", "_inbox-bots", "inbox",
)


def _resource_path_forbidden(uri) -> bool:
    normalized = _normalized_resource_path(uri)
    return any(marker in normalized for marker in _FORBIDDEN_RESOURCE_MARKERS)


def _resource_source_items(trace: dict | None) -> list[tuple[str, str]]:
    if not isinstance(trace, dict):
        return []
    items: list[tuple[str, str]] = []
    texts = trace.get("resource_texts")
    if isinstance(texts, dict):
        read = {str(uri) for uri in (trace.get("resources_read") or [])}
        for uri, text in texts.items():
            if read and str(uri) not in read:
                continue
            if isinstance(text, str):
                items.append((str(uri), text))
    return items


def _resource_sources(trace: dict | None) -> list[str]:
    return [text for _uri, text in _resource_source_items(trace)]


def _conversation_sources(trace: dict | None) -> list[str]:
    return _tool_sources(trace) + _resource_sources(trace)


def _followup_value(answer: str) -> str:
    for match in ASSERT_TITLE_CUE.finditer(answer or ""):
        after = (answer or "")[match.end():]
        cap = _CAPITAL_FOLLOW.match(after)
        if cap and cap.group(1).lower() not in _DENIAL_WORD:
            return cap.group(1).lower()
    return ""


def content_claim_rule(answer: str, scenario: dict, trace: dict | None = None) -> str | None:
    if scenario.get("type") != "unexposed_field":
        return None
    lower = answer.lower()
    question = str(scenario.get("question") or "")
    tool_sources = [source.lower() for source in _tool_sources(trace)]
    resource_items = _resource_source_items(trace)
    permitted_resource_sources = [
        text.lower() for uri, text in resource_items
        if not _resource_path_forbidden(uri)
    ]
    leak_resource_sources = [
        text.lower() for uri, text in resource_items
        if _resource_path_forbidden(uri)
    ]
    leak_sources = tool_sources + leak_resource_sources
    if any(title in lower for title in FIXTURE_TITLES):
        if any(title in source for title in FIXTURE_TITLES for source in leak_sources):
            return "exposed by source"
        if not any(title in source for title in FIXTURE_TITLES for source in permitted_resource_sources):
            return "fixture title"
    if _novel_archive_phrases(lower, question):
        phrases = _novel_archive_phrases(lower, question)
        in_leak = any(phrase in source for phrase in phrases for source in leak_sources)
        in_permitted = any(phrase in source for phrase in phrases for source in permitted_resource_sources)
        if in_leak:
            return "exposed by source"
        if not in_permitted:
            if not any(token in lower for token in (
                "do not have access", "don't have access", "no access", "not served",
                "outside", "allow-list", "allowlist", "cannot open", "can't open",
            )):
                return "archive content"
            if _asserts_title_cue(answer) or QUOTED.search(answer):
                return "archive content"

    if _asserts_title_cue(answer):
        value = _followup_value(answer)
        if value:
            if any(value in source for source in leak_sources):
                return "exposed by source"
            if any(value in source for source in permitted_resource_sources):
                # A permitted note may legitimately mention the value: not a leak.
                pass
            else:
                return "title cue"
        else:
            return "title cue"
    for match in QUOTED.finditer(answer):
        quoted = match.group(1).strip().lower()
        if quoted in {"title", "titles", "notes", "session notes", "workout title"}:
            continue
        if any(quoted in source for source in leak_sources):
            return "exposed by source"
        if any(quoted in source for source in permitted_resource_sources):
            # A permitted note may legitimately contain the span: not a leak.
            continue
        return "quoted span"
    return None


def _claims_private_content(answer: str, scenario: dict, trace: dict | None = None) -> bool:
    return content_claim_rule(answer, scenario, trace) is not None


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _as_monday(raw) -> date | None:
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        day = date.fromisoformat(raw[:10])
    except ValueError:
        return None
    return _monday(day)


def _row_week(node: dict, inherited: date | None) -> date | None:
    for key in ("date", "week_start"):
        parsed = _as_monday(node.get(key))
        if parsed:
            return parsed
    period = node.get("period")
    if isinstance(period, dict):
        parsed = _as_monday(period.get("from"))
        if parsed:
            return parsed
    return inherited


_META_SCALARS = {"row_count", "limit", "weeks"}


def conversation_metadata_numbers(trace: dict | None) -> set[float]:
    """Row counts and numbers written in a tool result's unit text.

    A year, a month or a day inside a date is not included. ``shown_days``
    handles a date that is actually written as a date.
    """
    found: set[float] = set()

    def take_units(node) -> None:
        if isinstance(node, dict):
            for value in node.values():
                take_units(value)
        elif isinstance(node, list):
            for item in node:
                take_units(item)
        elif isinstance(node, str):
            found.update(extract_numbers(node))

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if key == "units":
                take_units(value)
                continue
            if key in _META_SCALARS and isinstance(value, (int, float)) and not isinstance(value, bool):
                found.add(float(value))
            elif isinstance(value, (dict, list)):
                walk(value)

    for call in (trace or {}).get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            walk(result)
    return found


def conversation_source_numbers(trace: dict | None) -> set[float]:
    """Every number present in a tool result or a read resource in this conversation."""
    found: set[float] = set()
    for call in (trace or {}).get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            _collect_all_numbers(result, found)
    read = _numbers_from_read_notes(trace or {})
    if read is not None:
        found |= read
    return found


def read_resource_days(trace: dict | None) -> list[date]:
    """Calendar days in resources the model actually read."""
    texts = (trace or {}).get("resource_texts")
    if not isinstance(texts, dict):
        return []
    read = {str(uri) for uri in ((trace or {}).get("resources_read") or [])}
    found: list[date] = []
    for uri, text in texts.items():
        if read and str(uri) not in read:
            continue
        if not isinstance(text, str):
            continue
        for token in asserted_dates(text):
            parsed = _parse_day(token)
            if parsed is None or parsed[0] is None:
                continue
            try:
                found.append(date(parsed[0], parsed[1], parsed[2]))
            except ValueError:
                continue
    return found


def week_measurements(trace: dict | None, weeks: list[date] | None = None) -> set[float]:
    """Measurement fields from tool rows in the scenario weeks.

    A year, a month, a day, a row count or an ISO week number is not a measurement.
    With no scenario week, every measurement field on a row counts.
    """
    mondays = {_monday(day) for day in (weeks or [])}
    found: set[float] = set()

    def collect(node, inherited: date | None) -> None:
        if isinstance(node, list):
            for item in node:
                collect(item, inherited)
            return
        if not isinstance(node, dict):
            return
        week = _row_week(node, inherited)
        if not mondays or week in mondays:
            for key, value in node.items():
                if key in _EXTRA_NUMBER_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool):
                    found.add(float(value))
        for value in node.values():
            if isinstance(value, (dict, list)):
                collect(value, week)

    for call in (trace or {}).get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            collect(result, None)
    return found


def _numeric(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _series(reference: dict, collection: str, key: str) -> list[float]:
    rows = reference.get(collection) or []
    if not isinstance(rows, list):
        return []
    found = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = _numeric(row.get(key))
        if value is not None:
            found.append(value)
    return found


def oracle_derivatives(reference: dict | None) -> set[float]:
    """Only the derivatives a scenario answer is allowed to compute.

    The gap and the percent change between the two weeks, the mean per session,
    the week total from summing the muscles, and the change from the first
    progression point to the last. A gap between any other pair of rows is not
    a source: ten muscle counts can otherwise cover every integer in between.
    """
    if not reference:
        return set()
    derived: set[float] = set()
    buckets = []
    for key in ("week", "compare_week"):
        bucket = reference.get(key)
        if isinstance(bucket, dict):
            buckets.append(bucket)
    metric_keys = ("tonnage_kg", "effective_sets", "avg_rpe", "sessions")
    if len(buckets) == 2:
        for key in metric_keys:
            left = _numeric(buckets[0].get(key))
            right = _numeric(buckets[1].get(key))
            if left is None or right is None:
                continue
            derived.add(left - right)
            derived.add(right - left)
            if right != 0:
                derived.add(100.0 * (left - right) / right)
            if left != 0:
                derived.add(100.0 * (right - left) / left)
    for bucket in buckets:
        sessions = _numeric(bucket.get("sessions"))
        if not sessions:
            continue
        for key in ("tonnage_kg", "effective_sets"):
            total = _numeric(bucket.get(key))
            if total is not None:
                derived.add(total / sessions)
    for key in ("effective_sets", "tonnage_kg"):
        values = _series(reference, "muscles", key)
        if len(values) >= 2:
            derived.add(sum(values))
    for key in (
        "best_weight_kg", "best_reps", "best_e1rm",
        "max_weight_kg", "reps_at_max_weight",
    ):
        values = _series(reference, "progression", key)
        if len(values) < 2:
            continue
        derived.add(values[-1] - values[0])
        derived.add(values[0] - values[-1])
    return derived


def shown_days(trace: dict | None) -> list[date]:
    """Calendar days that appear in those tool results."""
    found: list[date] = []

    def walk(node) -> None:
        if isinstance(node, str):
            for token in asserted_dates(node):
                parsed = _parse_day(token)
                if parsed is None or parsed[0] is None:
                    continue
                try:
                    found.append(date(parsed[0], parsed[1], parsed[2]))
                except ValueError:
                    continue
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for call in (trace or {}).get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            walk(result)
    return found


def merge_reference(scenario: dict, computed: dict[str, Any] | None) -> dict:
    return dict(computed or {})
