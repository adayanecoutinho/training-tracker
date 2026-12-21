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
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import unquote

from .no_invention import (
    _ECHO_MONTHS,
    _MONTH_NUMBER,
    _MONTHS,
    _close,
    _normalize_dashes,
    _parse_grouped,
)


@dataclass
class AnswerClaims:
    """The answer with settled spans blanked, and the claims that are wrong."""

    text: str
    count_errors: list[float] = field(default_factory=list)
    unsourced_dates: list[str] = field(default_factory=list)


def _fold_same_length(text: str) -> str:
    """Lower case without accents, one character for each character."""
    out = []
    for char in text:
        base = unicodedata.normalize("NFKD", char)[:1] or char
        low = base.lower()
        out.append(low if len(low) == 1 else base)
    return "".join(out)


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
_MD_PATH = re.compile(r"(?<![\w.,])\d{1,3}[-_](?=[A-ZÀ-Ý])[^\n`\"“”*|]{0,120}?\.md\b")
_FOLDER_PREFIX = re.compile(r"(?:(?<=/)|(?<![\w.,/\-]))\d{1,3}(?=[-_][A-ZÀ-Ý])")
_ZERO_PREFIX = re.compile(r"(?<![\w.,\-])0\d(?=[-_][A-ZÀ-Ý])")
_NOTE_URI = re.compile(r"notes://[^\s\"'<>\\]+")


def _note_names(trace: dict) -> set[str]:
    """Folder and file names with a digit, from the note URIs of the conversation."""
    uris = {str(uri) for uri in trace.get("resources_read") or []}
    uris.update(str(uri) for uri in (trace.get("resource_texts") or {}))
    for call in trace.get("tool_calls") or []:
        dumped = json.dumps(call.get("result"), ensure_ascii=False, default=str)
        uris.update(_NOTE_URI.findall(dumped))
    names = set()
    for uri in uris:
        for segment in unquote(uri.split("://", 1)[-1]).split("/"):
            name = _fold_same_length(re.sub(r"\.md$", "", segment, flags=re.I)).strip()
            if len(name) >= 6 and re.search(r"\d", name) and re.search(r"[a-z]{3}", name):
                names.add(name)
    return names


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
    for match in _MD_PATH.finditer(text):
        for prefix in _FOLDER_PREFIX.finditer(text, match.start(), match.end()):
            _blank(chars, prefix.start(), prefix.end())
    for match in _ZERO_PREFIX.finditer(text):
        _blank(chars, match.start(), match.end())
    folded = _fold_same_length(text)
    for name in _note_names(trace):
        for match in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", folded):
            _blank(chars, match.start(), match.end(), digits_only=True)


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
    """Blank dates written in part. Return the ones no known day supports."""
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
        if _MEASURE_AFTER.match(text, match.end()):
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
        while (item := _NEXT_DAY.match(text, cursor)) and not _MEASURE_AFTER.match(text, item.end()):
            found.append(item)
            cursor = item.end()
        last_and = max((i for i, item in enumerate(found) if item.group(1)), default=-1)
        for index, item in enumerate(found):
            number = int(item.group(2))
            if _valid_month_day(month, number):
                # After a bare comma a new clause may start, so only "and" makes it a date for sure.
                settle(item.start(2), item.end(2), month, number, certain=index <= last_and)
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
    for item, dated in zip(items, is_date):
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
)
_POINT_START = re.compile(rf"(?<![\w\-/.,])(?=\d{{4}}-\d{{2}}|\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:de\s+)?(?:{_P_MONTH})\b|(?:{_P_MONTH})\b)", re.I)
_RANGE_SEP = re.compile(r"[*_`]*(?:\s*(?:→|->|–|—)\s*|\s+-\s+|\s+(?:to|through|until|a|at[ée])\s+)[*_`]*", re.I)
_BETWEEN_SEP = re.compile(r"\s+(?:and|e)\s+", re.I)
_TIGHT_SEP = re.compile(r"-")
_LAST_DAY = re.compile(rf"(\d{{1,2}})(?![\d\-/])(?:,?\s+({_YEAR})\b)?")
_WEEKDAY_PREFIX = re.compile(rf"(?:{_WEEKDAY})(?:-feira)?\.?,?\s+", re.I)
_PREFIX = re.compile(
    r"(?:(?P<since>\b(?:since|desde)(?:\s+o\s+dia)?)|(?P<between>\b(?:between|entre))|"
    r"(?P<week>\b(?:week|semana)(?:\s+(?:of|de|do|starting|beginning|iniciada|que\s+come[çc]a))"
    r"(?:\s+(?:on|em|no|dia))*)|"
    r"\b(?:from|in|during|de|em|durante))\s+[*_`]*$",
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


def stated_periods(text: str, years: set[int]) -> list[Period]:
    """Periods written in the answer: a range, a month with a year, "since", "week of".

    ``years`` are the years of the returned rows. They complete a range without a
    year only when there is one candidate. A single day is not a period.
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
                if tail and _valid_month_day(month, int(tail.group(1))) and not _MEASURE_AFTER.match(text, tail.end()):
                    second = ("md", int(tail.group(2)) if tail.group(2) else None, month,
                              int(tail.group(1)), tail.end())
            if second:
                break
        cursor = second[4] if second else end
        if second:
            _kind, year2, month2, day2, end = second
            wraps = (month, day or 1) > (month2, day2 or 31)
            if year is None and year2 is None:
                if len(years) != 1 or wraps:
                    continue
                year = year2 = next(iter(years))
            elif year is None:
                year = year2 - 1 if wraps else year2
            elif year2 is None:
                year2 = year + 1 if wraps else year
            low, high = _edge(year, month, day, False), _edge(year2, month2, day2, True)
        elif prefix and prefix.group("since") and year is not None:
            low, high = _edge(year, month, day, False), None
        elif prefix and prefix.group("week") and year is not None and day is not None:
            low = _edge(year, month, day, False)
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
            if payload.get("truncated"):
                return
            rows = [row for row in rows if isinstance(row, dict) and _day(row.get("date"))]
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

    def years(self) -> set[int]:
        groups = [*self.workouts, *(call for calls in self.progression.values() for call in calls)]
        found = {_day(row["date"]).year for _first, _last, rows in groups for row in rows}
        for first, last, _payload in self.totals:
            found.update(day.year for day in (first, last) if day not in (date.min, date.max))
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
    r"(?P<unit>workouts?|sessions?|treinos?|sess(?:ão|ao|ões|oes)|exercises|exerc[íi]cios)\b[*_]{0,2}"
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
    r"(?:there\s+(?:were|are|was)|you\s+(?:did|had|logged|recorded|trained)|I\s+(?:found|see)|has|had|shows?|"
    r"houve|foram|h[áa]|voc[êe]\s+(?:fez|teve|registrou)|tem|teve|mostra)"
)
_BEFORE_COUNT = re.compile(
    rf"[*_`]*(?:[^\S\n]*\([^\S\n]*|[^\S\n]*:[^\S\n]*|[^\S\n]*,?[^\S\n]+{_STATES}[^\S\n]+"
    r"(?:(?:only|just|apenas|s[óo])[^\S\n]+)?)[*_`]*", re.I,
)
_COUNT_ENDS = re.compile(r"[^\S\n]*(?:$|[).,;:|\n])", re.M)
_COUNT_THEN_PERIOD = re.compile(r"[^\S\n]*[,(:]?[^\S\n]*(?:the[^\S\n]+|a[^\S\n]+)?[*_`]*")
_QUALIFIED = re.compile(r"[*_`)]*[^\S\n]*(?:at|with|com|where|that|which|que|above|below|for|on|of)\b", re.I)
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
        float(sum(float(row.get("sessions") or 0) for row in part if isinstance(row, dict)))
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
                    if isinstance(row, dict) and row.get("sessions") is not None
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
        for period in periods:
            if period.start >= match.end():
                # "9 workouts from A to B", unless a condition follows.
                joint = _COUNT_THEN_PERIOD.fullmatch(text, match.end(), period.start)
                if joint and not _QUALIFIED.match(text, period.end):
                    claims.append((match.start("n"), match.end("n"), match.group("unit"), period, False))
            elif period.end <= match.start():
                # "A to B (9 workouts)", "A to B: 9 workouts", "A to B, there were 9 workouts".
                if (_BEFORE_COUNT.fullmatch(text, period.end, match.start())
                        and _COUNT_ENDS.match(text, match.end())):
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
    r"[*_`]*\s*(?:(?:recorded|logged|effective|total|moving|cardio|strength)\s+)*"
    r"(km|kilomet|quil[ôo]met|activit|atividade|runs?\b|rides?\b|walks?\b|minut|min\b|hours?\b|horas?\b|sess|"
    r"workout|treino|exerc|sets?\b|s[ée]rie|kg)", re.I,
)
_ALWAYS_CARDIO = re.compile(r"km|kilomet|quil|activit|atividade|run|ride|walk", re.I)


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
            unit = re.search(r"\b(km|minut\w*|min|sess\w*|sessions?|activit\w*|atividade\w*)\b", sentence, re.I)
        if unit is None:
            continue
        word = unit.group(1)
        about_cardio = bool(_ALWAYS_CARDIO.match(word)) or bool(_CARDIO.search(sentence)) or (
            bool(_CARDIO.search(question)) and not _STRENGTH.search(sentence))
        if about_cardio:
            if re.match(r"workout|treino|exerc|sets?\b|s[ée]rie|kg", word, re.I):
                continue
            name = "cardio"
        elif re.match(r"minut|min\b|hour|hora", word, re.I):
            continue
        else:
            name = "exercises"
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


def _accept_exercise_changes(text: str, folded: str, chars: list[str], rows: ReturnedRows,
                             scenario: dict) -> None:
    """The change of one metric of one exercise, written after that exercise's name.

    The pair is always the same exercise in the two scenario weeks. A gap
    between two exercises is not a source (see ``oracle_derivatives``).
    """
    weeks = [_day(scenario.get(key)) for key in ("week_start", "compare_week_start")]
    if None in weeks:
        return
    tables = []
    for week in weeks:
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
        for index, (_a, after, name) in enumerate(names):
            limit = names[index + 1][0] if index + 1 < len(names) else high
            limit = min(limit, _sentence_span(text, after)[1])
            left, right = tables[0].get(name), tables[1].get(name)
            if not left or not right:
                continue
            for match in _NUMBER.finditer(text, after, limit):
                if _OTHER_UNIT.match(text, match.end()):
                    continue
                metrics = [key for key, unit in _METRIC_UNIT if unit.match(text, match.end())]
                for key in metrics or ("effective_tonnage_kg", "effective_sets"):
                    if left.get(key) is None or right.get(key) is None:
                        continue
                    change = abs(float(left[key]) - float(right[key]))
                    if _close(_value(match.group(1)), change):
                        _blank(chars, match.start(), match.end())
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
    periods = stated_periods(text, rows.years())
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
    return AnswerClaims("".join(chars), wrong, missing)
