"""Read the answer's numbers where they are written, before they are compared.

``no_invention`` compares each number with a set of returned values. A set does
not know what a number stands for: a workout count can match a rep count. This
module looks at the position of each number instead and decides four things:

- layout (a list marker, a digit in a note path) and quantities such as "a/b of
  the sets" are not cited data;
- a partial date is a date, with a source or without one;
- a count, a zero or a per-exercise difference is checked against the rows it
  describes;
- a workout count that contradicts the rows of the period it states is wrong,
  even when the same value exists in another field.

What cannot be read safely is left in the text, so the usual comparison decides.
Every step keeps the length of the text, so positions stay valid.
"""

from __future__ import annotations

import calendar
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from .no_invention import (
    _ECHO_MONTHS,
    _MONTH_NUMBER,
    _MONTHS,
    _close,
    _normalize_dashes,
    _numeric,
    _parse_grouped,
    DATE_RE,
    DAY_MONTH_RE,
    MONTH_DAY_RE,
)
from .note_refs import fold_same_length as _fold_same_length
from .note_refs import note_references
from .tools_resources import note_uris_from_trace


@dataclass
class AnswerClaims:
    """The answer with settled spans blanked, and the claims that are wrong."""

    text: str
    count_errors: list[float] = field(default_factory=list)
    unsourced_dates: list[str] = field(default_factory=list)
    workout_days: str = ""  # the whole dates the text ties to a workout or to its value


def _blank(chars: list[str], start: int, end: int, digits_only: bool = False) -> None:
    for index in range(start, end):
        if chars[index].isspace() or (digits_only and not chars[index].isdigit()):
            continue
        chars[index] = " "


# --- Layout: list markers, note paths, fractions of a quantity ---------------

_LIST_MARKER = re.compile(
    r"^([ \t]*(?:>[ \t]*)*)(#{1,6}[ \t]+)?(?:[*_]{1,2})?(\d{1,2})[.)](?=[*_]{0,2}[ \t]+\S)", re.M,
)


def _blank_list_markers(text: str, chars: list[str]) -> None:
    """Blank ``1.``, ``2.``, ... at the start of a line, only while they count up.

    A number that merely opens a line is still a claim: a marker is one, or the
    marker before it at the same level plus one.
    """
    last: dict[tuple[bool, int], int] = {}
    for match in _LIST_MARKER.finditer(text):
        level = (bool(match.group(2)), len(match.group(1).expandtabs(4)))
        value = int(match.group(3))
        if value != 1 and last.get(level) != value - 1:
            continue
        last[level] = value
        _blank(chars, match.start(3), match.end(3))


_BACKTICK = re.compile(r"`([^`\n]{2,200})`")
_MD_TOKEN = re.compile(r"[^\s`\"“”*()\[\]|]+\.md\b")
_FOLDER_PREFIX = re.compile(r"(?:(?<=/)|(?<![\w.,/\-]))\d{1,3}(?=[-_][A-ZÀ-Ý])")
_ZERO_PREFIX = re.compile(r"(?<![\w.,\-])0\d(?=[-_][A-ZÀ-Ý])")


def _blank_note_paths(text: str, chars: list[str], trace: dict) -> None:
    """Digits of a note path or of a note name are not cited numbers."""
    for match in _BACKTICK.finditer(text):
        inner = match.group(1)
        if inner.endswith(".md"):
            _blank(chars, match.start(1), match.end(1), digits_only=True)
        elif "/" in inner:
            for prefix in _FOLDER_PREFIX.finditer(text, match.start(1), match.end(1)):
                _blank(chars, prefix.start(), prefix.end())
    for match in _MD_TOKEN.finditer(text):
        _blank(chars, match.start(), match.end(), digits_only=True)
    for match in _ZERO_PREFIX.finditer(text):
        _blank(chars, match.start(), match.end())
    for uri in note_uris_from_trace(trace):
        for start, end in note_references(text, uri):
            _blank(chars, start, end, digits_only=True)


_QUANTITY = (
    r"(?:sets|s[ée]ries|reps|repeti[çc][õo]es|sessions|sess[õo]es|workouts|treinos|"
    r"volume|tonnage|tonelagem|load|loads|carga|cargas|weight|peso|total)\b"
)
_FRACTION = re.compile(
    r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])[*_]{0,2}\s+"
    rf"(?:(?:d[aeo]s?|of(?:\s+(?:the|your|all))?)\s+(?:\w+\s+)?{_QUANTITY}|"
    r"(?:sets|s[ée]ries|reps|repeti[çc][õo]es|sessions|sess[õo]es|workouts|treinos)\b)",
    re.I,
)


def _blank_fractions(text: str, chars: list[str]) -> None:
    """``a/b of the sets`` is a share of a quantity. Any other slash stays as it was."""
    for match in _FRACTION.finditer(text):
        if 0 < int(match.group(1)) <= int(match.group(2)):
            _blank(chars, match.start(1), match.end(2))


# --- Partial dates ------------------------------------------------------------

# A unit after the number: it is a quantity, not a day.
_MEASURE_AFTER = re.compile(
    r"[*_`]*\s*(?:[×%]|x\b|(?:(?:effective|working|hard|total|more|extra|strength|moving|recorded|"
    r"logged|other|efetivas?|v[áa]lidas?|mais)\s+)?(?:kg|kilo|quilo|min\b|minut|km\b|sets?\b|"
    r"s[ée]ries?\b|reps?\b|repeti|rpe\b|sess|treino|workout|exerc|h\b|horas?\b|hours?\b|"
    r"days?\b|dias?\b|weeks?\b|semanas?\b|points?\b|pontos?\b))",
    re.I,
)
_MEASURE_BEFORE = re.compile(r"(?:[×~≈]|\bx|\brpe|\breps?|\bsets?|\bs[ée]ries)\s*[*_`]*$", re.I)
_DAY_TAIL = r"(?!\w|[\-/:]\d|[.,]\d)"
# What may follow a day. Any other word can be what the number counts ("Friday 7 PRs").
_DAY_ENDS = re.compile(
    r"[*_`]*(?:\s*(?:$|[.,;:!?)(\]|→–—\n])|\s+(?:and|or|e|ou|is|are|was|were|had|has|to|through|a|at[ée]|"
    r"you|voc[êe]|the|there|foi|foram|houve|teve)\b)", re.I,
)
_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5,
    "sunday": 6, "mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3,
    "fri": 4, "sat": 5, "sun": 6, "segunda": 0, "terça": 1, "terca": 1, "quarta": 2,
    "quinta": 3, "sexta": 4, "sábado": 5, "sabado": 5, "domingo": 6,
}
_WEEKDAY = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_WEEKDAY_BEFORE = re.compile(rf"\b({_WEEKDAY})(?:-feira)?\.?,?\s+(?:dia\s+)?[*_`]*$", re.I)
_WEEKDAY_DAY = re.compile(
    rf"\b({_WEEKDAY})(?:-feira)?\.?,?\s+(?:the\s+|dia\s+)?(\d{{1,2}})(?:st|nd|rd|th)?{_DAY_TAIL}"
    rf"(?!\s+(?:de\s+)?(?:{_MONTHS})\b)",
    re.I,
)
_AND = r"(?:\s*,?\s+(?:and|or|e|ou)\s+|\s*&\s*)"
_MONTH_FIRST = re.compile(rf"\b({_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?!\d)", re.I)
_NEXT_DAY = re.compile(
    rf"(?:({_AND})|\s*,\s*)(\d{{1,2}})(?:st|nd|rd|th)?{_DAY_TAIL}(?!\s+(?:de\s+)?(?:{_MONTHS})\b)", re.I,
)


def _day_ends(text: str, end: int) -> bool:
    """The number that ends here is a day. In "4 and 7 lifts" neither number is."""
    joined = _NEXT_DAY.match(text, end)
    if joined and joined.group(1):
        return _day_ends(text, joined.end())
    return bool(_DAY_ENDS.match(text, end))


_DAYS_THEN_MONTH = re.compile(
    rf"(?<![\d.,/\-])((?:\d{{1,2}}(?:{_AND}|\s*,\s*))+)\d{{1,2}}(?:\s+de)?\s+({_MONTHS})\b", re.I,
)
_ISO_OR_PAIR = re.compile(
    r"(?<![\d\-/])(?<!\d[.,])(?:(\d{4})-)?(\d{2})-(\d{2})(?![\d\-/])(?![.,]\d)"
)
_DATE_LINK = re.compile(r"[*_`\s]*(?:→|->|–|—|,|;|/|·|\bto\b|\bthrough\b|\buntil\b|\band\b|\bor\b|"
                        r"\ba\b|\bat[ée]\b|\be\b|\bou\b)[*_`\s]*", re.I)


def _valid_month_day(month: int, day: int) -> bool:
    return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(2000, month)[1]


def _blank_partial_dates(text: str, chars: list[str], known: list[date]) -> list[str]:
    """Blank dates written in part. Return the ones no known day supports.

    A sourced part beside a whole date without a source ("March 17 and 4") does
    not hide that date: it is returned too.
    """
    days = {(day.month, day.day) for day in known}
    missing: list[str] = []

    def settle(start: int, end: int, month: int, day: int, certain: bool) -> None:
        if (month, day) in days:
            _blank(chars, start, end)
        elif certain:
            _blank(chars, start, end)
            missing.append(f"{day}/{month:02d}")

    # "Weekday 9": the day and the weekday must be the same known date.
    for match in _WEEKDAY_DAY.finditer(text):
        if not _day_ends(text, match.end()):
            continue
        weekday, number = _WEEKDAYS[match.group(1).lower()], int(match.group(2))
        if not 1 <= number <= 31:
            continue
        _blank(chars, match.start(2), match.end(2))
        if not any(day.day == number and day.weekday() == weekday and day.year != 2000 for day in known):
            missing.append(match.group(0))

    # "Month 4, 9 and 12": each day on its own.
    for first in _MONTH_FIRST.finditer(text):
        month = _MONTH_NUMBER[first.group(1).lower()]
        found = []
        cursor = first.end()
        while (item := _NEXT_DAY.match(text, cursor)) and _day_ends(text, item.end()):
            found.append(item)
            cursor = item.end()
        last_and = max((i for i, item in enumerate(found) if item.group(1)), default=-1)
        for index, item in enumerate(found):
            number = int(item.group(2))
            if _valid_month_day(month, number):
                # After a bare comma a new clause may start, so only "and" makes it a date for sure.
                settle(item.start(2), item.end(2), month, number, certain=index <= last_and)
        if last_and >= 0 and (month, int(re.search(r"\d+", first.group(0)).group(0))) not in days:
            missing.append(first.group(0))
    # "4, 9 and 12 Month".
    for match in _DAYS_THEN_MONTH.finditer(text):
        if _MEASURE_BEFORE.search(text[max(0, match.start() - 12):match.start()]):
            continue
        if match.group(2) == "may":  # the verb: "sets of 8 and 9 may feel heavy"
            continue
        month = _MONTH_NUMBER[match.group(2).lower()]
        certain = bool(re.search(_AND, match.group(1), re.I))
        for item in re.finditer(r"\d{1,2}", match.group(1)):
            number = int(item.group(0))
            if _valid_month_day(month, number):
                start = match.start(1) + item.start()
                settle(start, start + len(item.group(0)), month, number, certain)
        last = re.match(r"\d+", text[match.end(1):]).group(0)
        if certain and (month, int(last)) not in days:
            missing.append(f"{last}/{month:02d}")

    # "MM-DD". Alone it may be a rep range, so without a source it is a date only
    # next to a weekday, or linked to another date ("YYYY-MM-DD → MM-DD").
    items = []
    for match in _ISO_OR_PAIR.finditer(text):
        month, day = int(match.group(2)), int(match.group(3))
        if not _valid_month_day(month, day):
            continue
        items.append({"match": match, "iso": bool(match.group(1)), "month": month, "day": day,
                      "sourced": (month, day) in days})
    is_date = []
    for item in items:
        match = item["match"]
        weekday = _WEEKDAY_BEFORE.search(text[max(0, match.start() - 24):match.start()])
        measured = _MEASURE_AFTER.match(text, match.end()) or _MEASURE_BEFORE.search(
            text[max(0, match.start() - 12):match.start()])
        if weekday and not item["iso"]:
            number = _WEEKDAYS[weekday.group(1).lower()]
            item["sourced"] = any(
                (day.month, day.day) == (item["month"], item["day"]) and day.weekday() == number
                and day.year != 2000 for day in known
            )
        item["measured"] = bool(measured) and not item["iso"] and not weekday
        is_date.append(item["iso"] or bool(weekday) or (item["sourced"] and not item["measured"]))
    for order in (range(1, len(items)), range(len(items) - 1, 0, -1)):
        for index in order:
            left, right = items[index - 1], items[index]
            if left["measured"] or right["measured"]:
                continue
            between = text[left["match"].end():right["match"].start()]
            if _DATE_LINK.fullmatch(between) and (is_date[index - 1] or is_date[index]):
                is_date[index - 1] = is_date[index] = True
                # "2031-02-01 → 02-18" is a range: its first day may be a calendar day.
                forward = left["month"] != right["month"] or left["day"] <= right["day"]
                if left["iso"] and forward and _RANGE_SEP.fullmatch(between):
                    continue
                for whole, part in ((left, right), (right, left)):
                    if whole["iso"] and not whole["sourced"] and not part["iso"]:
                        whole["leaned on"] = True
    for item, dated in zip(items, is_date):
        if item.get("leaned on"):
            missing.append(item["match"].group(0))
        if not dated or item["iso"]:
            continue
        _blank(chars, item["match"].start(), item["match"].end())
        if not item["sourced"]:
            missing.append(f"{item['day']}/{item['month']:02d}")
    return missing


# --- Periods the answer states --------------------------------------------------

_P_MONTHS = {**_ECHO_MONTHS, "mar": 3, "march": 3, "sept": 9}
_P_MONTH = "|".join(sorted(_P_MONTHS, key=len, reverse=True))
_YEAR = r"(?:19|20)\d{2}"
_POINTS = (
    ("iso", re.compile(rf"({_YEAR})-(\d{{2}})-(\d{{2}})(?!\d)")),
    ("ym", re.compile(rf"({_YEAR})-(\d{{2}})(?![\-\d])")),
    ("mdy", re.compile(rf"({_P_MONTH})\.?\s+(\d{{1,2}}),?\s+({_YEAR})\b", re.I)),
    ("dmy", re.compile(rf"(\d{{1,2}})(?:\s+de)?\s+({_P_MONTH})\.?(?:(?:\s+de)?\s+({_YEAR}))?\b", re.I)),
    ("my", re.compile(rf"({_P_MONTH})\.?(?:\s+de)?\s+({_YEAR})\b", re.I)),
    ("md", re.compile(rf"({_P_MONTH})\.?\s+(\d{{1,2}})(?![\d.,]\d|\d)", re.I)),
    ("m", re.compile(rf"({_P_MONTH})\b\.?", re.I)),
    ("pair", re.compile(r"(\d{2})-(\d{2})(?![\-\d])")),
    ("slash", re.compile(rf"(\d{{1,2}})/(\d{{1,2}})(?:/({_YEAR}))?(?![\d/])")),
)
_POINT_START = re.compile(rf"(?<![\w\-/.,])(?=\d{{4}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}|\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:de\s+)?(?:{_P_MONTH})\b|(?:{_P_MONTH})\b)", re.I)
_RANGE_SEP = re.compile(r"[*_`]*(?:\s*(?:→|->|–|—)\s*|\s+-\s+|\s+(?:to|through|until|a|at[ée])\s+)[*_`]*", re.I)
_BETWEEN_SEP = re.compile(r"\s+(?:and|e)\s+", re.I)
_TIGHT_SEP = re.compile(r"-")
_LAST_DAY = re.compile(rf"(\d{{1,2}})(?![\d\-/])(?:,?\s+({_YEAR})\b)?")
_WEEKDAY_PREFIX = re.compile(rf"(?:{_WEEKDAY})(?:-feira)?\.?,?\s+", re.I)
_PREFIX = re.compile(
    r"(?:(?P<since>\b(?:since|desde)(?:\s+o\s+dia)?)|(?P<between>\b(?:between|entre))|"
    r"(?P<week>\b(?:week|semana)(?:\s+(?:complet[ao]|seguinte))?"
    r"(?:\s+(?:of|de|do|(?:que\s+)?(?:start(?:s|ed|ing)|beg[ia]n(?:s|ning)?|iniciada|come[çc]a|come[çc]ou)))"
    r"(?:\s+(?:on|em|no|dia))*)|"
    rf"\b(?:from|in|during|de|em|durante))\s+(?:(?:{_WEEKDAY})(?:-feira)?,?\s+)?[*_`]*$",
    re.I,
)


@dataclass
class Period:
    start: int
    end: int
    first: date
    last: date | None  # None: open, up to the newest record


def _point(text: str, position: int):
    for kind, pattern in _POINTS:
        match = pattern.match(text, position)
        if not match:
            continue
        groups = match.groups()
        year = month = day = None
        if kind == "iso":
            year, month, day = (int(part) for part in groups)
        elif kind == "ym":
            year, month = int(groups[0]), int(groups[1])
        elif kind == "mdy":
            month, day, year = _P_MONTHS[groups[0].lower()], int(groups[1]), int(groups[2])
        elif kind == "dmy":
            day, month = int(groups[0]), _P_MONTHS[groups[1].lower()]
            year = int(groups[2]) if groups[2] else None
        elif kind == "slash":
            day, month = int(groups[0]), int(groups[1])
            year = int(groups[2]) if groups[2] else None
        elif kind == "my":
            month, year = _P_MONTHS[groups[0].lower()], int(groups[1])
        elif kind == "md":
            month, day = _P_MONTHS[groups[0].lower()], int(groups[1])
        elif kind == "m":
            month = _P_MONTHS[groups[0].lower()]
        else:
            month, day = int(groups[0]), int(groups[1])
        if not 1 <= month <= 12 or (day is not None and not _valid_month_day(month, day)):
            continue
        return kind, year, month, day, match.end()
    return None


def _edge(year: int, month: int, day: int | None, last: bool) -> date | None:
    if day is None:
        day = calendar.monthrange(year, month)[1] if last else 1
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _year_of(month: int, day: int | None, month2: int, day2: int | None, days: set[date]) -> int | None:
    """The one year in which a range written without a year holds returned rows."""
    wraps = (month, day or 1) > (month2, day2 or 31)
    found = []
    for year in sorted({item.year for item in days} | {item.year - 1 for item in days if wraps}):
        low, high = _edge(year, month, day, False), _edge(year + wraps, month2, day2, True)
        if low and high and any(low <= item <= high for item in days):
            found.append(year)
    return found[0] if len(found) == 1 else None


def stated_periods(text: str, days: set[date]) -> list[Period]:
    """Periods written in the answer: a range, a month with a year, "since", "week of".

    ``days`` are the days of the returned rows. They complete a period without a
    year only when it fits them in one year. A single day is not a period.
    """
    found: list[Period] = []
    cursor = 0
    while (begin := _POINT_START.search(text, cursor)) is not None:
        position = begin.start()
        first = _point(text, position)
        if first is None:
            cursor = position + 1
            continue
        kind, year, month, day, end = first
        prefix = _PREFIX.search(text[max(0, position - 48):position])
        start = position - (len(text[max(0, position - 48):position]) - prefix.start()) if prefix else position
        if kind == "slash" and not prefix:  # "2/6" alone is a fraction
            cursor = end
            continue
        separators = [_RANGE_SEP]
        if prefix and prefix.group("between"):
            separators.append(_BETWEEN_SEP)
        if kind in ("m", "my", "md"):
            separators.append(_TIGHT_SEP)
        second = None
        for separator in separators:
            joint = separator.match(text, end)
            if not joint:
                continue
            after = joint.end()
            weekday = _WEEKDAY_PREFIX.match(text, after)
            after = weekday.end() if weekday else after
            second = _point(text, after)
            if second is None and kind in ("md", "mdy"):
                tail = _LAST_DAY.match(text, after)
                if tail and _valid_month_day(month, int(tail.group(1))) and _day_ends(text, tail.end()):
                    second = ("md", int(tail.group(2)) if tail.group(2) else None, month,
                              int(tail.group(1)), tail.end())
            if second:
                break
        cursor = second[4] if second else end
        if second:
            _kind, year2, month2, day2, end = second
            wraps = (month, day or 1) > (month2, day2 or 31)
            if year is None and year2 is None:
                year = _year_of(month, day, month2, day2, days)
                if year is None:
                    continue
                year2 = year + 1 if wraps else year
            elif year is None:
                year = year2 - 1 if wraps else year2
            elif year2 is None:
                year2 = year + 1 if wraps else year
            low, high = _edge(year, month, day, False), _edge(year2, month2, day2, True)
        elif prefix and prefix.group("since") and (year is not None or days):
            # Without a year: the last time that day came before the newest row.
            year = year or max(days).year - ((month, day or 1) > (max(days).month, max(days).day))
            low, high = _edge(year, month, day, False), None
        elif prefix and prefix.group("week") and day is not None:
            year = year or _year_of(month, day, month, day, {
                item - timedelta(days=offset) for item in days for offset in range(7)})
            low = _edge(year, month, day, False) if year else None
            high = low + timedelta(days=6) if low else None
        elif kind in ("ym", "my"):
            low, high = _edge(year, month, None, False), _edge(year, month, None, True)
        else:
            continue
        if low is None or (high is not None and high < low):
            continue
        found.append(Period(start, end, low, high))
    return found


# --- Rows the tools returned ------------------------------------------------------


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _newest(payload: dict) -> date | None:
    raw = payload.get("data_through")
    values = list(raw.values()) if isinstance(raw, dict) else [raw]
    days = [day for day in map(_day, values) if day]
    return max(days) if days else None


class ReturnedRows:
    """Rows of the tool results in this conversation, with the period each call covers."""

    def __init__(self, trace: dict):
        self.workouts: list[tuple[date, date, list[dict]]] = []
        self.progression: dict[str, list[tuple[date, date, list[dict]]]] = {}
        self.totals: list[tuple[date, date, dict]] = []
        self.names: dict[str, str] = {}
        self.seen: set[date] = set()  # days of every row, also of a truncated list
        for call in trace.get("tool_calls") or []:
            payload = call.get("result")
            if isinstance(payload, dict):
                self._add(call, payload)

    def _add(self, call: dict, payload: dict) -> None:
        period = payload.get("period") if isinstance(payload.get("period"), dict) else None
        arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        if period is None:
            period = {"from": arguments.get("since"), "to": arguments.get("until")}
            if not period["from"]:
                return
        first = _day(period.get("from")) or date.min
        last = _day(period.get("to")) or date.max
        newest = _newest(payload)
        view = payload.get("view")
        rows = payload.get("rows")
        if view in ("v_session_summary", "v_exercise_progression") and isinstance(rows, list):
            rows = [row for row in rows if isinstance(row, dict) and _day(row.get("date"))]
            self.seen.update(_day(row["date"]) for row in rows)
            if payload.get("truncated"):
                return
            # A call up to the newest record covers what comes after it too.
            until = date.max if newest and last >= newest else last
            if view == "v_session_summary":
                self.workouts.append((first, until, rows))
                return
            for name in {str(row.get("canonical_name") or "") for row in rows} - {""}:
                self._name(name)
                self.progression.setdefault(_fold_same_length(name), []).append(
                    (first, until, [row for row in rows if row.get("canonical_name") == name]))
        elif isinstance(payload.get("exercises"), list) or isinstance(payload.get("cardio"), list):
            self.totals.append((first, last, payload))
            for row in payload.get("exercises") or []:
                if isinstance(row, dict) and row.get("canonical_name"):
                    self._name(str(row["canonical_name"]))

    def _name(self, name: str) -> None:
        self.names[_fold_same_length(name)] = _fold_same_length(name)

    def days(self) -> set[date]:
        """The days of the returned rows, and the bounds of the totals."""
        found = set(self.seen)
        for first, last, _payload in self.totals:
            found.update(day for day in (first, last) if day not in (date.min, date.max))
        return found

    @staticmethod
    def count(calls, period: Period) -> int | None:
        """Rows inside the period, or None when the calls do not cover all of it."""
        end = period.last or date.max
        reach = period.first
        rows: Counter = Counter()
        for first, last, items in sorted(calls, key=lambda call: (call[0], call[1])):
            if first <= reach <= last:
                reach = date.max if last == date.max else max(reach, last + timedelta(days=1))
            own = Counter(json.dumps(row, sort_keys=True, default=str) for row in items
                          if period.first <= _day(row["date"]) <= end)
            rows |= own
        if reach != date.max and reach <= end:
            return None
        return sum(rows.values())

    def collection(self, name: str, period: Period | None, week: date | None) -> list[list]:
        """One list per ``period_totals`` call that answers for this period.

        With no stated period: the scenario week, or every call when none asked for that week.
        """
        calls = [
            (first, last, payload[name]) for first, last, payload in self.totals
            if isinstance(payload.get(name), list) and not _is_truncated(payload, name)
        ]
        if period is not None:
            return [rows for first, last, rows in calls if first == period.first and last == period.last]
        own = [rows for first, last, rows in calls
               if week and first == week and last == week + timedelta(days=6)]
        return own or [rows for _first, _last, rows in calls]


def _is_truncated(payload: dict, name: str) -> bool:
    flag = payload.get("truncated")
    return bool(flag.get(name)) if isinstance(flag, dict) else bool(flag)


# --- Counts --------------------------------------------------------------------------

_CARDIO = re.compile(r"cardio|strava|\brun(?:s|ning)?\b|\brides?\b|\bwalks?\b|corrida|caminhada|pedal|moving", re.I)
_STRENGTH = re.compile(r"strength|hevy|workout|treino|muscula|for[çc]a|exerc|\bsets?\b|s[ée]rie", re.I)
_COUNT = re.compile(
    r"(?<![\w.,/\-–×])(?P<n>\d{1,4})[*_]{0,2}\s+(?:(?:recorded|logged|strength|training|total)\s+)?"
    r"(?P<unit>workouts?|sessions?|treinos?|sess(?:ão|ao|ões|oes)|exercises|exerc[íi]cios|times|vezes)\b[*_]{0,2}"
    r"(?:\s+(?:on\s+record|recorded|logged|registrad[oa]s|in\s+total|no\s+total|ao\s+todo)\b)?",
    re.I,
)
_EXERCISE_COUNT = re.compile(
    r"(?<![\w.,/\-–×])(?P<n>\d{1,3})[*_]{0,2}\s+(?:(?:different|distinct|diferentes)\s+)?"
    r"(?:exercises|exerc[íi]cios)\b", re.I,
)
# The number is a share or an estimate, so it is not the count of the period.
_PARTIAL_BEFORE = re.compile(
    r"(?:\bof(?:\s+the|\s+those|\s+these)?|\bd[oa]s|\bat\s+least|\babout|\baround|\broughly|\balmost|[~≈<>]|"
    r"\bcerca\s+de|\bpelo\s+menos|\bquase|\bmore\s+than|\bfewer\s+than|\bless\s+than|\bover|\bmais\s+de|"
    r"\bmenos\s+de|\banother|\bother|\boutr[oa]s|\bfirst|\blast|\bprimeir[oa]s|\b[úu]ltim[oa]s|\bevery|\beach|"
    r"\bcada)\s*[*_]*$", re.I,
)
_STATES = (
    r"(?:there\s+(?:were|are|was)|you(?:'ve|\s+have)?\s+(?:did|done|had|logged|recorded|trained|completed)|"
    r"I\s+(?:found|see)|has|had|shows?|houve|foram|h[áa]|tem|mostra|"
    r"(?:voc[êe]\s+)?(?:fez|teve|registrou|treinou|completou))"
)
# "6 workouts from A to B" is the total only when the sentence starts there or states
# a count. In "47.5 kg came up in 6 workouts from A to B" it is not.
_COUNT_OPENS = re.compile(
    rf"(?:^|[\n|(:;,.!?>]|{_STATES}(?:\s+(?:only|just|a\s+total\s+of|apenas|s[óo]))?|\b(?:the|os|as|and|e))"
    r"\s*(?:[-•+]\s+)?[*_`]*$", re.I)
_BEFORE_COUNT = re.compile(
    rf"[*_`]*(?:[^\S\n]*\([^\S\n]*|[^\S\n]*:[^\S\n]*|[^\S\n]*,?[^\S\n]+{_STATES}[^\S\n]+"
    r"(?:(?:only|just|apenas|s[óo])[^\S\n]+)?)[*_`]*", re.I,
)
# The claim ends here. Another word may be a condition ("... reached 47.5 kg"), and so may
# a clause that qualifies the workouts, so neither gives a verdict.
_CLAIM_ENDS = re.compile(
    r"[*_`]*[^\S\n]*(?:$|[).;:|!?\n]|[,–—]\s*(?:and|but|e|mas)\b(?!\s+(?:all|each|every|at|with|com|always|"
    r"sempre|only|s[óo]|todos|todas|cada)\b))", re.I)
_COUNT_THEN_PERIOD = re.compile(r"[^\S\n]*[,(:]?[^\S\n]*(?:the[^\S\n]+|a[^\S\n]+)?[*_`]*")
# A load, a rep count or an RPE said before the claim is a condition too.
_CONDITION = re.compile(r"\d\s*(?:kg|reps?)\b|\brpe\b", re.I)
_COUNT_HEADER = re.compile(r"(?:#|n[ºo°.]*\s+de\s+|number\s+of\s+)?\s*(workouts?|sessions?|treinos?|sess[õo]es)", re.I)
_SUBJECT_HEADER = re.compile(r"exerc|muscle|m[úu]sculo|sport|esporte|routine|rotina|ficha|type|tipo|lift", re.I)


def _line_at(text: str, position: int) -> tuple[int, int]:
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    return start, len(text) if end < 0 else end


def _sentence_span(text: str, position: int) -> tuple[int, int]:
    """The sentence inside its line. A table row is one unit."""
    low, high = _line_at(text, position)
    if text[low:high].lstrip().startswith("|"):
        return low, high
    start = low
    for match in re.finditer(r"[.!?][*_`)]*\s+", text[low:high]):
        if low + match.end() <= position:
            start = low + match.end()
        else:
            return start, low + match.start()
    return start, high


# --- Whole dates that name a workout -------------------------------------------------

_WHOLE_DAY = re.compile(
    "|".join(pattern.pattern for pattern in (DATE_RE, DAY_MONTH_RE, MONTH_DAY_RE)) + r"|\b\d{1,2}/\d{1,2}/\d{4}\b", re.I)
_SESSION = r"(?:workouts?|sessions?|treinos?|sess(?:ão|ões))"
_DID_WORDS = r"train(?:ed)?|lifted|did|hit|reached|treinou|fez|levantou|atingiu|bateu"
_DAY_VALUE = r"\d\s*(?:kg|reps?|repeti\w+|sets?|s[ée]ries?)\b"
_DID = re.compile(rf"\b(?:{_DID_WORDS})\b|{_DAY_VALUE}", re.I)
_TRAINED = re.compile(rf"\b(?:{_SESSION}|{_DID_WORDS})\b|{_DAY_VALUE}", re.I)
_BEFORE_DAY = rf":?\s+(?:the\s+)?(?:(?:{_WEEKDAY})(?:-feira)?,?\s+)?[*_`(]*$"
_ON_DAY = re.compile(rf"\b(?:on|em|dia){_BEFORE_DAY}", re.I)
_SESSION_DAY = re.compile(rf"\b{_SESSION}(?:\s+(?:of|de|do|was|foi))?{_BEFORE_DAY}", re.I)
# "the DATE workout": the noun comes after the day. A plural may be the workouts of a week.
_THE_DAY = re.compile(rf"\b(?:the|your)\s+(?:(?:{_WEEKDAY}),?\s+)?[*_`(]*$", re.I)
_THEN_SESSION = re.compile(r"[*_`)]*\s+(?:workout|session)\b(?!\s+week)", re.I)
# Portuguese "no treino de DATE" is "in the workout of DATE", not "no workout".
_IN_TREINO = re.compile(r"\bno\s+treino\b", re.I)
_NEXT_WHOLE_DAY = re.compile(
    rf"[*_`]*(?:\s*,\s*|\s*,?\s+)(?:(?:and|or|e|ou)\s+)?(?:(?:on|em)\s+)?(?:(?:{_WEEKDAY})(?:-feira)?,?\s+)?[*_`]*", re.I)
# Portuguese "a" is "to" only before a date. In "Em DATE a carga foi 40 kg" it is an article.
# "a segunda série" is "the second set", so a weekday ends its phrase; "a set" is English.
_MONTH_NAME = rf"(?!set\b)(?:{_P_MONTH})\b"
_PHRASE_END = r"[*_`]*(?:$|[.,;:)](?!\d))"
_TO_DATE = (
    rf"a\s+(?:o\s+dia\s+)?[*_`]*(?:\d{{1,4}}[-/]\d|(?:\d{{1,2}}\s+(?:de\s+)?)?{_MONTH_NAME}|(?:hoje|ontem)\b|"
    rf"(?:{_WEEKDAY})(?:-feira\b|{_PHRASE_END})|\d{{1,2}}{_PHRASE_END})")
_RANGE_AFTER = re.compile(
    r"[*_`]*(?:\s*(?:→|->|–|—|-)\s*[*_`]*(?:\d{1,4}[-/]\d|[A-Za-z])|"
    rf"\s+(?:(?:to|through|until|at[ée]|onwards?|em\s+diante)\b|{_TO_DATE}))", re.I)
# Not a workout done on that day: nothing happened, it is to come, or something starts, ends or is updated.
_NO_WORKOUT = re.compile(
    r"\b(?:not|never|nothing|none|without|n[ãa]o|nada|nenhum\w*|sem|nunca|next|pr[óo]xim[oa]s?|no\s+(?:workouts?|sessions?|training|data|records?))\b|n['’]t\b|"
    r"\b(?:start|beg[ia]n|end|finish|stop|updat|sync|come[çc]|inici|termin|acab|encerr|atualiz|sincroniz)\w*", re.I)


def workout_days(text: str) -> str:
    """The whole dates the text ties to a workout or to a value of that day.

    "You trained on DATE", "On DATE you lifted 40 kg", "the workout of DATE", "In the
    DATE workout you did 40 kg". Any other whole date may be the edge of a period, so
    it is not a claim about a day.
    """
    found = []
    end, tied = 0, False
    for match in _WHOLE_DAY.finditer(text):
        low, high = _sentence_span(text, match.start())
        on_day = _ON_DAY.search(text, low, match.start())
        clause = re.split(r"[;:]\s|,\s", text[low:on_day.start()])[-1] if on_day else ""
        after = re.split(r"[;:]\s|,\s+(?:and|but|e|mas)\b", text[match.end():high])[0]
        listed = tied and _NEXT_WHOLE_DAY.fullmatch(text, end, match.start())
        on_day = on_day and any(
            _TRAINED.search(part) and not _NO_WORKOUT.search(part) for part in (clause, after)
        ) and not _NO_WORKOUT.search(clause)
        named = _SESSION_DAY.search(text, low, match.start()) and not _NO_WORKOUT.search(text, low, match.start())
        before = text[low:match.start()]
        if _IN_TREINO.search(before) and _NO_WORKOUT.search(after) and not _DID.search(before + after):
            on_day = named = None  # "No treino de DATE nada foi registrado" states an absence
        then = _THEN_SESSION.match(text, match.end(), high)
        noun_after = False
        if then and (the_day := _THE_DAY.search(text, low, match.start())):
            clause = re.split(r"[;:]\s|,\s", text[low:the_day.start()])[-1]
            rest = after[then.end() - match.end():]
            noun_after = not _NO_WORKOUT.search(clause) and any(
                _DID.search(part) and not _NO_WORKOUT.search(part) for part in (clause, rest))
        tied = bool(listed or on_day or named or noun_after) and not _RANGE_AFTER.match(text, match.end())
        end = match.end()
        if tied:
            found.append(match.group(0))
    return "; ".join(found)


def _names_in(folded: str, start: int, end: int, rows: ReturnedRows) -> list[tuple[int, int, str]]:
    """Exercise names in a span, longest first, without overlap."""
    bases = Counter(re.sub(r"\s*\([^)]*\)\s*$", "", name) for name in rows.names)
    forms = {name: name for name in rows.names}
    for name in rows.names:
        base = re.sub(r"\s*\([^)]*\)\s*$", "", name)
        # A name without its equipment counts only when it means one exercise.
        if base and bases[base] == 1:
            forms.setdefault(base, name)
    taken: list[tuple[int, int, str]] = []
    for form in sorted(forms, key=len, reverse=True):
        for match in re.finditer(rf"(?<!\w){re.escape(form)}(?!\w)", folded[start:end]):
            low, high = start + match.start(), start + match.end()
            if not any(low < b and a < high for a, b, _name in taken):
                taken.append((low, high, forms[form]))
    return sorted(taken)


def _expected_counts(unit: str, context: str, names: list[str], period: Period,
                     rows: ReturnedRows, asked: str) -> list[float]:
    """The counts the rows support for this claim. Empty when they cannot tell."""
    if unit.lower().startswith("exerc"):
        return [float(len(part)) for part in rows.collection("exercises", period, None)]
    sessions = unit.lower().startswith("sess")
    cardio = [
        float(sum(_numeric(row.get("sessions")) or 0 for row in part if isinstance(row, dict)))
        for part in rows.collection("cardio", period, None)
    ]
    if _CARDIO.search(context):
        return cardio if sessions else []
    counts: list[float] = []
    if names:
        for name in names:
            counts.append(rows.count(rows.progression.get(name, []), period))
            for part in rows.collection("exercises", period, None):
                counts.extend(
                    float(row["sessions"]) for row in part
                    if isinstance(row, dict) and _numeric(row.get("sessions")) is not None
                    and _fold_same_length(str(row.get("canonical_name") or "")) == name
                )
        # The name may only sit beside the total ("2 workouts, with Lift A at ...").
        counts.append(rows.count(rows.workouts, period))
        return [float(value) for value in counts if value is not None]
    counts.append(rows.count(rows.workouts, period))
    for name, calls in rows.progression.items():
        # Without a name, "workouts" means the exercise the question asked about.
        if name in asked:
            counts.append(rows.count(calls, period))
    counts = [float(value) for value in counts if value is not None]
    return counts + cardio if counts and sessions else counts


def _table_counts(text: str, periods: list[Period]) -> list[tuple[int, int, str, Period, bool]]:
    """``(start, end, unit, period, has subject)`` for a count column beside a period cell."""
    found = []
    header: list[str] | None = None
    previous: list[str] | None = None
    offset = 0
    for line in text.split("\n"):
        start = offset
        offset += len(line) + 1
        if not line.lstrip().startswith("|"):
            header = previous = None
            continue
        cells = []
        cursor = line.index("|") + 1
        for part in line[cursor:].rstrip().removesuffix("|").split("|"):
            cells.append((start + cursor, part))
            cursor += len(part) + 1
        labels = [part.strip(" *_`") for _at, part in cells]
        if labels and all(re.fullmatch(r":?-+:?", label) for label in labels):
            header = previous
            continue
        previous = labels
        if not header or len(header) != len(cells):
            continue
        inside = [
            period for period in periods for at, part in cells
            if at <= period.start and period.end <= at + len(part)
            and not re.sub(r"[\s*_`]", "", text[at:period.start] + text[period.end:at + len(part)])
        ]
        if len(inside) != 1:
            continue
        subject = any(_SUBJECT_HEADER.search(label) for label in header)
        for label, (at, part) in zip(header, cells):
            unit = _COUNT_HEADER.fullmatch(label)
            value = re.fullmatch(r"[\s*_`]*(\d{1,4})[\s*_`]*", part)
            if unit and value:
                found.append((at + value.start(1), at + value.end(1), unit.group(1), inside[0], subject))
    return found


def _check_counts(text: str, folded: str, chars: list[str], rows: ReturnedRows,
                  periods: list[Period], scenario: dict) -> list[float]:
    """Check a workout or exercise count tied to a stated period. Return the wrong ones."""
    asked = _fold_same_length(f"{scenario.get('question') or ''} {scenario.get('exercise_name') or ''}")
    claims: list[tuple[int, int, str, Period, bool]] = _table_counts(text, periods)
    for match in _COUNT.finditer(text):
        if _PARTIAL_BEFORE.search(text[max(0, match.start() - 24):match.start()]):
            continue
        trained = re.search(r"\b(?:trained|treinou)\s+[*_`]*$", text[:match.start()], re.I)
        if match.group("unit").lower() in ("times", "vezes") and not trained:
            continue
        begin = _sentence_span(text, match.start())[0]
        for period in periods:
            if _CONDITION.search(text, begin, max(begin, min(period.start, match.start()))):
                continue
            if period.start >= match.end():
                # "9 workouts from A to B", unless a condition follows.
                joint = _COUNT_THEN_PERIOD.fullmatch(text, match.end(), period.start)
                if joint and _CLAIM_ENDS.match(text, period.end) and _COUNT_OPENS.search(text[:match.start()]):
                    claims.append((match.start("n"), match.end("n"), match.group("unit"), period, False))
            elif period.end <= match.start():
                # "A to B (9 workouts)", "A to B: 9 workouts", "A to B, there were 9 workouts".
                if (_BEFORE_COUNT.fullmatch(text, period.end, match.start())
                        and _CLAIM_ENDS.match(text, match.end())):
                    claims.append((match.start("n"), match.end("n"), match.group("unit"), period, False))
    verdicts: dict[tuple[int, int], tuple[float, bool]] = {}
    for start, end, unit, period, subject in claims:
        low, high = _sentence_span(text, start)
        names = [name for _a, _b, name in _names_in(folded, low, high, rows)]
        if subject and not names:
            continue
        expected = _expected_counts(unit, text[low:high], names, period, rows, asked)
        if not expected:
            continue
        value = float(text[start:end])
        ok = value in expected
        verdicts[(start, end)] = (value, ok or verdicts.get((start, end), (value, False))[1])
    for (start, end) in verdicts:
        _blank(chars, start, end)
    return [value for value, ok in verdicts.values() if not ok]


def _accept_exercise_counts(text: str, chars: list[str], rows: ReturnedRows,
                            periods: list[Period], week: date | None) -> None:
    """"9 exercises" counts the exercise rows of the stated period."""
    for match in _EXERCISE_COUNT.finditer(text):
        stated, readable = _stated_in(text, match.start(), periods)
        if not readable:
            continue
        lists = rows.collection("exercises", stated, week)
        if lists and all(len(part) == int(match.group("n")) for part in lists):
            _blank(chars, match.start("n"), match.end("n"))


def _stated_in(text: str, position: int, periods: list[Period]) -> tuple[Period | None, bool]:
    """The one period of this sentence, or None. False when there are several."""
    low, high = _sentence_span(text, position)
    inside = {(p.first, p.last): p for p in periods if low <= p.start and p.end <= high}
    if len(inside) > 1:
        return None, False
    return (next(iter(inside.values())) if inside else None), True


# --- Zeros from an empty list ------------------------------------------------------------

_ZERO = re.compile(r"(?<![\w.,/\-–])0(?:[.,]0+)?(?![\w]|[.,/\-–:]\d)")
_ZERO_UNIT = re.compile(
    r"[*_`]*\s*(?P<before>(?:(?:recorded|logged|effective|total|moving|cardio|strength)\s+)*)"
    r"(?P<unit>km|kilomet|quil[ôo]met|activit|atividade|runs?\b|rides?\b|walks?\b|minut|min\b|hours?\b|"
    r"horas?\b|sess|workout|treino|exerc|sets?\b|s[ée]rie|kg)\w*(?P<after>(?:\s+(?:de|of|in|at|na|no)\s+(?:the\s+)?\w+)?)", re.I,
)
_GYM = re.compile(r"\b(?:gym|academia)\b", re.I)
_ALWAYS_CARDIO = re.compile(r"km|kilomet|quil|activit|atividade|run|ride|walk", re.I)
_ALWAYS_STRENGTH = re.compile(r"workout|treino|exerc|sets?\b|s[ée]rie|kg", re.I)
# "Cardio: 0 sessions, 0 km" keeps the subject. Any other word may bring another one.
_SAME_SUBJECT = re.compile(
    r"\b(?:0|the|came|back|empty|vazi[oa]|returned|logged|recorded|no|for|time|which|means|list|lista|shows?|was|were|had|has|is|foi|foram|teve|total|moving|sessions?|sess\w+|"
    r"minut\w+|min|km|activit\w+|atividades?|and|e)\b|[\s,:;|()*_`]", re.I)


def _zero_list(sentence: str, at: int, unit: re.Match, question: str) -> str | None:
    """The returned list a zero is about. None when the sentence does not settle it."""
    word = unit.group("unit")
    bound = f"{unit.group('before')} {unit.group('after')}"
    if _CARDIO.search(bound) or _ALWAYS_CARDIO.match(word):
        return "cardio"
    timed = re.match(r"min|hour|hora", word, re.I)
    if _STRENGTH.search(bound) or _GYM.search(bound) or _ALWAYS_STRENGTH.match(word):
        return None if timed else "exercises"
    cardio = list(_CARDIO.finditer(sentence, 0, at))
    if cardio:
        return None if _SAME_SUBJECT.sub("", sentence[cardio[-1].end():at]) else "cardio"
    if _STRENGTH.search(sentence):
        return None if timed or _CARDIO.search(sentence) else "exercises"
    if _CARDIO.search(sentence) or _CARDIO.search(question):
        return "cardio"
    return None if timed else "exercises"
    cardio = list(_CARDIO.finditer(sentence, 0, at))
    if _STRENGTH.search(sentence):
        if cardio and not _SAME_SUBJECT.sub("", sentence[cardio[-1].end():at]):
            return "cardio"
        return None if timed or _CARDIO.search(sentence) else "exercises"
    if _CARDIO.search(sentence) or _CARDIO.search(question):
        return "cardio"
    return None if timed else "exercises"


def _accept_empty_zeros(text: str, chars: list[str], rows: ReturnedRows,
                        periods: list[Period], scenario: dict, week: date | None) -> None:
    """Zero counts only for the list that came back empty for that period."""
    question = str(scenario.get("question") or "")
    for match in _ZERO.finditer(text):
        low, high = _sentence_span(text, match.start())
        sentence = text[low:high]
        unit = _ZERO_UNIT.match(text, match.end())
        if unit is None and sentence.lstrip().startswith("|"):
            # "| Distance (km) | 0 |": the unit is in the row label.
            unit = re.search(r"(?P<before>)\b(?P<unit>km|minut|min\b|sess|activit|atividade)(?P<after>)", sentence, re.I)
        name = _zero_list(sentence, match.start() - low, unit, question) if unit else None
        if name is None:
            continue
        stated, readable = _stated_in(text, match.start(), periods)
        lists = rows.collection(name, stated, week) if readable else []
        if lists and not any(lists):
            _blank(chars, match.start(), match.end())


# --- The change of one exercise between the two weeks ------------------------------------------

_NUMBER = re.compile(
    r"(?<![\w.,/])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d{1,2})?)(?![\w%]|[.,/]\d|\s*%)"
)
_METRIC_UNIT = (
    ("effective_sets", re.compile(r"[*_`)]*\s*(?:effective\s+)?(?:sets?|s[ée]ries?)\b", re.I)),
    ("effective_tonnage_kg", re.compile(r"[*_`)]*\s*(?:kg|kilo|quilo)", re.I)),
    ("sessions", re.compile(r"[*_`)]*\s*(?:sess|workout|treino)", re.I)),
)
_OTHER_UNIT = re.compile(r"[*_`)]*\s*(?:[×%]|x\b|reps?\b|repeti|rpe\b|min|km\b|h\b|hour|hora)", re.I)


def _value(token: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
        whole, _dot, fraction = token.partition(".")
        return _parse_grouped(whole, fraction or None)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", token):
        return _parse_grouped(token)
    return float(token.replace(",", "."))


# The number is a change only with one of these right before it.
_SIGN = re.compile(r"(?:^|(?<=[\s(|*_`]))([+\-−–])$")
_WENT = r"(?:(?P<up>went\s+up|rose|increased|grew|gained|up|subiu|aumentou|cresceu|ganhou)|" \
        r"(?P<down>went\s+down|fell|dropped|decreased|lost|down|caiu|diminuiu|baixou|perdeu))"
_CHANGED = re.compile(rf"\b{_WENT}(?:\s+(?:by|em))?\s+[*_`]*$", re.I)
_LEAD = re.compile(rf"[\s*_`>#\-•]*(?:what\s+|o\s+que\s+)?{_WENT}\b[^:,;]{{0,40}}:", re.I)
_BY = re.compile(r"\s(?:by|em)\s+[*_`]*$", re.I)
_SAME_CHANGE = re.compile(r"[*_`]*\s*(?:kg|(?:effective\s+)?sets?|s[ée]ries?(?:\s+efetivas?)?)\s*(?:,|and|e)\s*(?:and\s+|e\s+)?[*_`]*", re.I)
# Between the name and the change only its own values may stand. Another word may be
# another subject or another metric ("top set was"), so the number stays checked.
_OWN_VALUES = re.compile(
    r"\b(?:kg|sets?|s[ée]ries?|effective|efetivas?|volume|tonnage|tonelagem|total|from|to|de|para|and|e|"
    r"is|was|has|had|went|foi)\b|\d[\d.,]*%?|[\s*_`|:,()=<>+\-−–—→]", re.I)
_NAME_OPENS = re.compile(r"(?:^|[\n|:;,.(•\-–—]|\b(?:and|e|the|your|o|a|no|na|seu|sua|while|but|mas|enquanto|for|on|in))"
                         r"[\s*_`\"]*$", re.I)

# A metric named before the number ("effective sets: +7"), not the unit of another value.
_METRIC_NAMED = re.compile(
    r"(?P<unit>\d[*_`]*\s*(?:effective\s+)?)?\b(?:(?P<effective_sets>sets?|s[ée]ries?)|"
    r"(?P<effective_tonnage_kg>volume|tonnage|tonelagem|kg))\b", re.I)
# After the change only these may follow. Another word may give it another meaning
# ("in e1RM", "from A to B", "7 PRs").
_CHANGE_ENDS = re.compile(
    r"(?:\s+efetivas?)?[*_`]*\s*(?:$|(?<=\n)|[.;:!?)|]|,(?!\s*(?:in|from|for|on|at|between|em|de|no|na|entre)\b)|"
    r"\((?=[+\-−–]?\d[\d.,]*\s*%?\))|(?:and|e|this\s+week|(?:n?esta|in|na)\s+(?:week|semana)(?:\s+\d)?|"
    r"week[\s-]over[\s-]week|between\s+the\s+(?:two\s+)?weeks|entre\s+as\s+(?:duas\s+)?semanas)\b)", re.I)


def _change_direction(text: str, after: int, start: int, lead: int) -> int:
    """+1 or -1 when the text says that the number at ``start`` is a rise or a fall. Else 0."""
    before = text[after:start]
    sign = _SIGN.search(before)
    if sign:
        cue, direction = sign, 1 if sign.group(1) == "+" else -1
    elif cue := _CHANGED.search(before):
        direction = 1 if cue.group("up") else -1
    elif lead and (cue := _BY.search(before)):
        direction = lead
    else:
        return 0
    return 0 if _OWN_VALUES.sub("", before[:cue.start()]) else direction


def _accept_exercise_changes(text: str, folded: str, chars: list[str], rows: ReturnedRows,
                             scenario: dict) -> None:
    """The change of one metric of one exercise, from the earlier to the later week.

    The text must say that it is a change, in the right direction, right after the
    name of the exercise. The pair is always the same exercise in the two scenario
    weeks: a gap between two exercises is not a source (see ``oracle_derivatives``).
    """
    weeks = [_day(scenario.get(key)) for key in ("week_start", "compare_week_start")]
    if None in weeks:
        return
    tables = []
    for week in sorted(weeks):
        period = Period(0, 0, week, week + timedelta(days=6))
        lists = rows.collection("exercises", period, None)
        if not lists:
            return
        tables.append({
            _fold_same_length(str(row.get("canonical_name") or "")): row
            for row in lists[0] if isinstance(row, dict)
        })
    low = 0
    while low < len(text):
        _start, high = _line_at(text, low)
        names = _names_in(folded, low, high, rows)
        for index, (at, after, name) in enumerate(names):
            begin, limit = _sentence_span(text, at)
            if index + 1 < len(names):
                limit = min(limit, names[index + 1][0])
            earlier, later = tables[0].get(name), tables[1].get(name)
            if not earlier or not later or not _NAME_OPENS.search(text[low:at]):
                continue
            head = _LEAD.match(text, begin, at)
            lead = 0 if not head else 1 if head.group("up") else -1
            accepted = None  # end and direction of the change just before
            for match in _NUMBER.finditer(text, after, limit):
                named = None
                if accepted and _SAME_CHANGE.fullmatch(text, accepted[0], match.start()):
                    direction = accepted[1]
                else:
                    direction = _change_direction(text, after, match.start(), lead)
                    for metric in _METRIC_NAMED.finditer((head.group(0) if head else "") + text[after:match.start()]):
                        named = named if metric.group("unit") else metric.lastgroup
                accepted = None
                if not direction or _OTHER_UNIT.match(text, match.end()):
                    continue
                units = {key: found.end() for key, unit in _METRIC_UNIT if (found := unit.match(text, match.end()))}
                if not _CHANGE_ENDS.match(text, max(units.values(), default=match.end())):
                    continue
                for key in units or ("effective_tonnage_kg", "effective_sets"):
                    if named and key != named:
                        continue
                    values = _numeric(earlier.get(key)), _numeric(later.get(key))
                    if None in values:
                        continue
                    change = (values[1] - values[0]) * direction
                    if change > 0 and _close(_value(match.group(1)), change):
                        _blank(chars, match.start(), match.end())
                        accepted = match.end(), direction
                        break
        low = high + 1


# --- Entry point ---------------------------------------------------------------------------------


def read_claims(trace: dict | None, scenario: dict, known: list[date]) -> AnswerClaims:
    """Settle the numbers whose meaning the text itself shows.

    ``known`` holds every day with a source: the scenario weeks, the question,
    the tool results, the notes that were read and the day of the run.
    """
    trace = trace or {}
    text = _normalize_dashes(trace.get("final_answer") or "")
    folded = _fold_same_length(text)
    chars = list(text)
    rows = ReturnedRows(trace)
    periods = stated_periods(text, rows.days())
    week = _day(scenario.get("week_start")) if scenario.get("week_start") else None
    _blank_list_markers(text, chars)
    _blank_note_paths(text, chars, trace)
    _blank_fractions(text, chars)
    missing = _blank_partial_dates(text, chars, known)
    wrong: list[float] = []
    # A restriction answer plans sessions; its counts are prescriptions, not a history.
    if scenario.get("type") != "restriction":
        wrong = _check_counts(text, folded, chars, rows, periods, scenario)
    _accept_exercise_counts(text, chars, rows, periods, week)
    _accept_empty_zeros(text, chars, rows, periods, scenario, week)
    _accept_exercise_changes(text, folded, chars, rows, scenario)
    return AnswerClaims("".join(chars), wrong, missing, workout_days(text))
