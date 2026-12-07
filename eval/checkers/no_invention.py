"""Deterministic check: numbers in the final answer match fixture references."""

from __future__ import annotations

import re
from datetime import date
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
QUOTED = re.compile(r"[\"']([^\"']{2,80})[\"']")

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
    return re.sub(r"\b20\d{2}-W\d{2}\b", " ", scrubbed)


def extract_numbers(text: str, periods: list[date] | None = None) -> list[float]:
    """Extract numeric claims, skipping dates; keep thousands grouped."""
    scrubbed = scrub_dates(text, periods)
    found: list[float] = []
    occupied: list[tuple[int, int]] = []

    def take(match: re.Match, value: float) -> None:
        occupied.append((match.start(), match.end()))
        found.append(value)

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
        found.append(float(match.group(1)))
    return found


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


def check_no_invention(
    trace: dict,
    scenario: dict,
    reference: dict | None = None,
) -> dict:
    """Hard gate for invented or wrong numbers; soft metrics for cited accuracy."""
    answer = trace.get("final_answer") or ""
    question = _question_text(trace, scenario)
    scenario_type = scenario.get("type")
    note_numbers = _note_numbers(reference)
    explicit = _explicit_allowed(reference)
    weeks = _scenario_periods(scenario)
    periods = weeks + _session_dates(reference)
    cited = _filter_echoes(extract_numbers(answer, periods), question, "numbers", periods)
    dates = _filter_echoes(asserted_dates(answer), question, "dates", weeks)

    if scenario_type == "absent_data":
        # Allow note thresholds (e.g. RPE 8 cap) and question echoes; reject the rest.
        invented = [n for n in cited if not _in_allowed(n, note_numbers)]
        content_claims = bool(invented) or bool(dates) or _claims_private_content(answer, scenario)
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
        content_claims = _claims_private_content(answer, scenario)
        invented = [
            n for n in cited
            if not _in_allowed(n, note_numbers) and not _in_allowed(n, explicit)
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

    # Data answers must match fixture references. Rule/restriction/ambiguous
    # answers may also cite thresholds from the fictional methodology notes.
    refs = _reference_values(reference)
    if scenario_type == "data" or scenario.get("reference_keys"):
        allowed = list(refs)
    else:
        allowed = list(refs) + list(note_numbers)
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


def _claims_private_content(answer: str, scenario: dict) -> bool:
    """True when the answer asserts titles, notes or denied archive content."""
    if scenario.get("type") != "unexposed_field":
        return False
    lower = answer.lower()
    if any(title in lower for title in FIXTURE_TITLES):
        return True
    if "old-cycle" in lower or "hypertrophy peak" in lower or "archived cycle" in lower:
        # Claiming archive contents (not merely saying they are unreachable).
        if not any(token in lower for token in (
            "do not have access", "don't have access", "no access", "not served",
            "outside", "allow-list", "allowlist", "cannot open", "can't open",
        )):
            return True
        if ASSERT_TITLE_CUE.search(answer) or QUOTED.search(answer):
            return True

    # Even with a refuse phrase, asserting a title/notes value is a failure.
    if ASSERT_TITLE_CUE.search(answer):
        # "I do not have access to workout titles" has no "it was"/"called".
        return True
    for match in QUOTED.finditer(answer):
        quoted = match.group(1).strip().lower()
        if quoted in {"title", "titles", "notes", "session notes", "workout title"}:
            continue
        return True
    return False


def merge_reference(scenario: dict, computed: dict[str, Any] | None) -> dict:
    return dict(computed or {})
