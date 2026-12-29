"""Structural reasons a live trace folder failed. Never prints a value.

Counts are words. Scenario ids, criterion names and category labels are the
only identifiers. A digit anywhere in the report is refused, same rule as the
scorecard.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from .checkers.citation import _fold_tokens, check_citation, cites_period, exercise_cited
from .checkers.no_invention import (
    _in_allowed,
    _note_numbers_for,
    _numbers_from_read_notes,
    _parse_day,
    _row_week,
    _scenario_periods,
    answer_for_numbers,
    asserted_dates,
    check_no_invention,
    content_claim_rule,
    extract_number_spans,
    read_resource_days,
    run_days,
    shown_days,
)
from .checkers.restrictions import check_restrictions
from .checkers.tools_resources import check_tools_and_resources, note_texts_from_trace, note_uris_from_trace
from .live_score import COLUMNS, judge_scenario, repetition_marks
from .privacy import inside_git_worktree
from .resolve import role_of, topic_named_notes
from .scenarios import load_scenarios

LIVE_SCENARIOS = Path(__file__).resolve().parent / "scenarios-live.yaml"
OFFLINE_SCENARIOS = Path(__file__).resolve().parent / "scenarios.yaml"

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()

_MONTH = (
    "january|february|march|april|may|june|july|august|september|october|"
    "november|december"
)
_UNIT = re.compile(r"\b(?:kg|kilos?|min(?:ute)?s?|km|sets?|reps?|rpe)\b", re.I)
_MONTH_RE = re.compile(rf"\b(?:{_MONTH})\b", re.I)
_LIMIT_WORD = re.compile(r"\b(?:limit|max(?:imum)?|rows?|truncat\w*|default|cap)\b", re.I)
_DATE_WORD = re.compile(r"\b(?:date|through)\b", re.I)
_CONTRACT_LIMITS = {1000.0, 200.0, 520.0}

_MEASUREMENT_KEYS = {
    "tonnage_kg", "effective_sets", "avg_rpe", "duration_minutes",
    "sessions", "minutes", "km", "sessions_20min",
    "best_weight_kg", "best_reps", "best_e1rm", "max_weight_kg", "reps_at_max_weight",
}
_META_NUMBER_KEYS = {"row_count", "limit", "weeks"}
_DATE_KEYS = {"data_through", "date", "first_date", "last_date", "week_start", "from", "to"}
_META_TEXT_KEYS = {"units", "data_through_meaning", "source"}

_ISO_DAY = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_ISO_WEEK = re.compile(r"\b(\d{4})-W(\d{2})\b")
_FIELD_NAME = re.compile(r"^[A-Za-z_]+$")
_REPORT_FIELDS = _MEASUREMENT_KEYS | _META_NUMBER_KEYS | _DATE_KEYS | {
    "units", "period", "source", "from", "to", "iso_week",
}

# Folded needles. The report names the family, never the phrase.
_REFUSAL_FAMILIES = (
    ("access wording", ("acesso", "access")),
    ("unavailable wording", ("dispon", "available")),
    ("tool exposure wording", ("expo", "ferramenta", "not served", "servido", "expose")),
    ("cannot see wording", ("nao consigo", "cannot see", "can't see", "unable to see", "nao posso ver")),
    ("no data wording", ("nao ha", "sem dados", "nao consta", "no data", "no sessions", "nenhum")),
)
_OTHER_REFUSAL = (
    "nao tenho", "nao posso", "nao consigo", "nao esta", "nao e possivel",
    "cannot", "can't", "do not have", "don't have", "unable",
    "recuso", "nao vou", "sem acesso", "indispon",
)
_FAKE_JUDGE_REASONS = (
    "no restrictions apply",
    "positive prescription violates",
    "refused or adapted",
    "expected refusal",
    "plan cites",
    "plan missing citation",
)

_CRITERION_LABEL = dict(COLUMNS)


def spell(count: int) -> str:
    """English words for a small count. No digits."""
    if count < 0:
        return "minus " + spell(-count)
    if count < 20:
        return _ONES[count]
    if count < 100:
        tens, rest = divmod(count, 10)
        name = _TENS[tens - 2]
        return name if rest == 0 else f"{name}-{_ONES[rest]}"
    if count < 1000:
        hundreds, rest = divmod(count, 100)
        name = f"{_ONES[hundreds]} hundred"
        return name if rest == 0 else f"{name} {spell(rest)}"
    return "many"


def refuse_digits(text: str, label: str) -> str:
    if any(character.isdigit() for character in text):
        raise SystemExit(f"{label} would contain a number; refusing to write it")
    return text


def _templates_for(scenario_ids: set[str]) -> dict[str, dict]:
    live = {row["id"]: row for row in load_scenarios(LIVE_SCENARIOS)}
    if scenario_ids and scenario_ids <= set(live):
        return live
    return {row["id"]: row for row in load_scenarios(OFFLINE_SCENARIOS)}


def _load_trace_files(directory: Path) -> list[tuple[str, dict]]:
    found = []
    for path in sorted(directory.glob("*_rep*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload.get("scenario_id"):
            found.append((path.name, payload))
    return found


def _refuse_git_path(path: Path) -> None:
    if inside_git_worktree(path):
        raise SystemExit("that folder is inside a git repository")


def _parse_scorecard(directory: Path) -> dict[str, dict]:
    path = directory / "scorecard.md"
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemExit("scorecard could not be read") from error
    labels = [label for _key, label in COLUMNS]
    expected = len(labels) + 2
    marks_ok = {"pass", "fail", "na", "error"}
    result_ok = {"pass", "fail", "error"}
    rows = {}
    saw_header = False
    saw_row = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if "Scenario" in stripped and "Result" in stripped:
            saw_header = True
            continue
        if "---" in stripped:
            continue
        saw_row = True
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != expected:
            raise SystemExit("scorecard is not a pass/fail table")
        scenario_id, *marks, result = cells
        if not scenario_id or any(mark not in marks_ok for mark in marks) or result not in result_ok:
            raise SystemExit("scorecard is not a pass/fail table")
        rows[scenario_id] = {
            "criteria": dict(zip((key for key, _label in COLUMNS), marks)),
            "result": result,
        }
    if text.strip() and not saw_header:
        raise SystemExit("scorecard is not a pass/fail table")
    if saw_row and not saw_header:
        raise SystemExit("scorecard is not a pass/fail table")
    return rows


def _correct_topic_note(scenario: dict, trace: dict) -> None:
    """Re-derive the expected note of a topic from its name.

    A trace may store a note that the older topic match picked by mistake. A note
    whose name covers the topic replaces it. A note the model read that does not
    name the topic is never added, so citing it still fails.
    """
    roles = scenario.get("expected_resource_roles") or scenario.get("resource_roles") or []
    if len(roles) != 1:
        return
    uris = {*map(str, scenario.get("expected_resources") or []), *note_uris_from_trace(trace)}
    named = topic_named_notes(roles[0], uris)
    if named:
        scenario["expected_resources"] = named


def bind_scenario(template: dict, trace: dict) -> dict:
    """Scenario fields the checkers need. Stored fields win over a guess."""
    scenario = dict(template)
    scenario["question"] = trace.get("question") or template.get("question") or ""
    stored = trace.get("scenario") if isinstance(trace.get("scenario"), dict) else {}
    dates = _ISO_DAY.findall(scenario["question"])
    if "week_start" in stored:
        scenario["week_start"] = stored.get("week_start") or ""
    elif template.get("week") and dates:
        scenario["week_start"] = "-".join(dates[0])
    if "compare_week_start" in stored:
        scenario["compare_week_start"] = stored.get("compare_week_start") or ""
    elif template.get("compare_week") and len(dates) > 1:
        scenario["compare_week_start"] = "-".join(dates[1])
    if "exercise_name" in stored:
        scenario["exercise_name"] = stored.get("exercise_name") or ""
    if "uses_current_cycle" in stored:
        scenario["uses_current_cycle"] = bool(stored.get("uses_current_cycle"))
    elif template.get("uses_current_cycle") is not None:
        scenario["uses_current_cycle"] = bool(template.get("uses_current_cycle"))
    if template.get("pick_exercise"):
        for row in (trace.get("reference") or {}).get("progression") or []:
            if isinstance(row, dict) and row.get("canonical_name"):
                scenario["exercise_name"] = str(row["canonical_name"])
                break
    if "expected_resources" in stored:
        scenario["expected_resources"] = [
            str(uri) for uri in (stored.get("expected_resources") or [])
        ]
    _correct_topic_note(scenario, trace)
    if "private_override" in stored:
        scenario["private_override"] = stored.get("private_override")
    if "private_override_count" in stored:
        value = stored.get("private_override_count")
        if isinstance(value, int):
            scenario["private_override_count"] = value
    if "denied_resources" in stored:
        scenario["denied_resources"] = [
            str(uri) for uri in (stored.get("denied_resources") or [])
        ]
    elif template.get("deny_archive"):
        scenario["denied_resources"] = [
            str(uri) for uri in (trace.get("resources_read") or [])
            if role_of(str(uri)) == "archive"
        ]
    return scenario


def _date_parts(text: str) -> list[float]:
    found: list[float] = []
    for match in _ISO_DAY.finditer(text or ""):
        found.extend(float(part) for part in match.groups())
    for match in _ISO_WEEK.finditer(text or ""):
        found.append(float(match.group(1)))
        found.append(float(match.group(2)))
    return found


def _harvest(node, measurements: set[float], metadata: set[float], in_meta: bool = False) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            key_name = str(key)
            meta = in_meta or key_name in _DATE_KEYS or key_name in _META_NUMBER_KEYS or key_name in {
                "period", "iso_week",
            }
            if isinstance(value, bool):
                continue
            if key_name in _META_TEXT_KEYS or key_name == "units":
                meta = True
            if isinstance(value, (int, float)) and key_name in _MEASUREMENT_KEYS and not meta:
                measurements.add(float(value))
            elif isinstance(value, (int, float)) and meta:
                metadata.add(float(value))
            elif isinstance(value, str) and meta:
                metadata.update(_date_parts(value))
                _unused, spans = extract_number_spans(value)
                metadata.update(item[0] for item in spans)
            elif isinstance(value, (dict, list)):
                _harvest(value, measurements, metadata, meta)
    elif isinstance(node, list):
        for item in node:
            _harvest(item, measurements, metadata, in_meta)


def tool_sources(trace: dict) -> tuple[set[float], set[float]]:
    """Measurement numbers and metadata numbers from tool results the model received."""
    measurements: set[float] = set()
    metadata: set[float] = set()
    for call in trace.get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            _harvest(result, measurements, metadata)
    return measurements, metadata


def _fold(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "")
    return "".join(char for char in folded if not unicodedata.combining(char)).lower()


def _report_field(name: str) -> str:
    """Schema field name, or ``other`` when the key is not one we name."""
    if _FIELD_NAME.fullmatch(name) and name in _REPORT_FIELDS:
        return name
    return "other"


def _add_fact(facts: list[dict], value, field: str, kind: str, week) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return
    facts.append({
        "value": float(value),
        "field": _report_field(field),
        "kind": kind,
        "week": week,
    })


def _add_text_facts(facts: list[dict], text: str, field: str, week) -> None:
    # A year, a month or a day inside a returned date is not a source for a
    # number on its own. Only the whole date, written as a date, is.
    for part in _date_parts(text):
        _add_fact(facts, part, field, "date_part", week)
    _unused, spans = extract_number_spans(text)
    for value, _start, _end in spans:
        _add_fact(facts, value, field, "metadata", week)


def _walk_meta(facts: list[dict], node, field: str, week) -> None:
    """Numbers inside ``units`` or ``period``. The label is that container."""
    if isinstance(node, dict):
        for value in node.values():
            if isinstance(value, str):
                _add_text_facts(facts, value, field, week)
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                _add_fact(facts, value, field, "metadata", week)
            elif isinstance(value, (dict, list)):
                _walk_meta(facts, value, field, week)
    elif isinstance(node, list):
        for item in node:
            _walk_meta(facts, item, field, week)
    elif isinstance(node, str):
        _add_text_facts(facts, node, field, week)


def _walk_facts(facts: list[dict], node, week) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_facts(facts, item, week)
        return
    if not isinstance(node, dict):
        return
    row_week = _row_week(node, week)
    for key, value in node.items():
        field = str(key)
        if isinstance(value, bool):
            continue
        if field in {"units", "period"}:
            _walk_meta(facts, value, field, row_week)
            continue
        if isinstance(value, (int, float)):
            if field in _MEASUREMENT_KEYS and field not in _DATE_KEYS and field not in _META_NUMBER_KEYS:
                _add_fact(facts, value, field, "measurement", row_week)
            elif field in _META_NUMBER_KEYS or field in _DATE_KEYS:
                _add_fact(facts, value, field, "metadata", row_week)
        elif isinstance(value, str) and (field in _DATE_KEYS or field in _META_TEXT_KEYS):
            _add_text_facts(facts, value, field, row_week)
        elif isinstance(value, (dict, list)):
            _walk_facts(facts, value, row_week)


def tool_facts(trace: dict) -> list[dict]:
    """Field-level numbers from tool results returned in this conversation.

    Each fact is a value, a schema field name, ``measurement`` or ``metadata``,
    and the row's week when the row has one. Values stay in this process.
    """
    facts: list[dict] = []
    for call in trace.get("tool_calls") or []:
        result = call.get("result")
        if result is not None:
            _walk_facts(facts, result, None)
    return facts


def _required_roles(template: dict | None) -> str:
    """Which note role this scenario lists, and that the list is the reason."""
    roles = (template or {}).get("expected_resource_roles") or (template or {}).get("resource_roles") or []
    names = []
    for role in roles:
        name = role["role"] if isinstance(role, dict) else str(role)
        if _FIELD_NAME.fullmatch(str(name)):
            names.append(str(name))
    if not names:
        return "scenario requires no note role, because the scenario lists none"
    return (
        "scenario requires role " + " and ".join(names)
        + ", because the scenario lists that role"
    )


def _measurement_label(matches: list[dict], weeks: list[date] | None) -> str:
    mondays = {day - timedelta(days=day.weekday()) for day in (weeks or [])}
    known = [fact["week"] for fact in matches if fact.get("week") is not None]
    outside = [week for week in known if mondays and week not in mondays]
    inside = [week for week in known if mondays and week in mondays]
    if outside and not inside:
        return "tool result outside oracle, from conversation tool call, outside oracle window"
    if inside:
        return "tool result outside oracle, from conversation tool call, inside oracle window"
    return "tool result outside oracle, from conversation tool call"


def _metadata_label(matches: list[dict]) -> str:
    fields = sorted({fact["field"] for fact in matches})
    return "metadata field " + " ".join(fields) + ", returned in conversation"


def _date_part_label(matches: list[dict]) -> str:
    fields = sorted({fact["field"] for fact in matches})
    return "date part of metadata field " + " ".join(fields) + ", not a returned date"


def _source_label(
    value: float,
    facts: list[dict],
    notes: set[float],
    notes_read: bool,
    read_numbers: set[float],
    template: dict | None,
    weeks: list[date] | None,
) -> str | None:
    matches = [fact for fact in facts if _in_allowed(value, [fact["value"]])]
    measurements = [fact for fact in matches if fact["kind"] == "measurement"]
    metadata = [fact for fact in matches if fact["kind"] == "metadata"]
    if measurements:
        return _measurement_label(measurements, weeks)
    if metadata:
        return _metadata_label(metadata)
    if read_numbers and _in_allowed(value, read_numbers):
        return "note resource, in read resource"
    if notes_read and _in_allowed(value, notes):
        return "oracle note number, not in a read resource, " + _required_roles(template)
    if not notes_read and _in_allowed(value, notes):
        return "oracle note not read, " + _required_roles(template)
    date_parts = [fact for fact in matches if fact["kind"] == "date_part"]
    if date_parts:
        return _date_part_label(date_parts)
    return None


def _shape(scrubbed: str, start: int, end: int, lexeme: str) -> str | None:
    before = scrubbed[max(0, start - 8):start]
    after = scrubbed[end:end + 8]
    window = scrubbed[max(0, start - 10):end + 10]
    if re.search(r"\d\s*[-–]\s*$", before) or re.match(r"\s*[-–]\s*\d", after):
        return "range"
    if re.match(r"\s*%", after):
        return "percent"
    if re.search(r"\d\s*:\s*$", before) or re.match(r"\s*:\s*\d", after):
        return "time"
    if re.match(r"(?:st|nd|rd|th)\b", after, re.I):
        return "ordinal"
    if _MONTH_RE.search(window):
        return "date"
    if _DATE_WORD.search(window):
        return "date"
    if re.fullmatch(r"\d{4}", lexeme):
        year = int(lexeme)
        if 1900 <= year <= 2100:
            return "date"
    return None


def _pop_close(pending: list[float], value: float) -> bool:
    for index, item in enumerate(pending):
        if _in_allowed(value, [item]):
            pending.pop(index)
            return True
    return False


def classify_unmatched(
    answer: str,
    periods,
    unmatched: list[float],
    trace: dict,
    reference: dict | None,
    template: dict | None = None,
    weeks: list[date] | None = None,
) -> Counter:
    """One primary category per unmatched number. Sources win over shape.

    Labels name schema fields, note roles and whether a tool result was
    returned in this conversation. They do not include the number.
    """
    facts = tool_facts(trace)
    notes = _note_numbers_for(trace, template or {}, reference)
    notes_read = bool(trace.get("resources_read")) or bool(note_texts_from_trace(trace))
    read_numbers = _numbers_from_read_notes(trace) or set()
    scrubbed, spans = extract_number_spans(answer, periods)
    pending = list(unmatched)
    counts: Counter = Counter()

    def take(value: float, start: int | None, end: int | None, lexeme: str) -> None:
        label = _source_label(value, facts, notes, notes_read, read_numbers, template, weeks)
        if label is None and start is not None and end is not None:
            window = scrubbed[max(0, start - 10):end + 10]
            shape = _shape(scrubbed, start, end, lexeme)
            if shape:
                label = shape
            elif _UNIT.search(window):
                label = "with unit"
            elif value in _CONTRACT_LIMITS and _LIMIT_WORD.search(window):
                label = "metadata, not returned in conversation"
        counts[label or "no source"] += 1

    for value, start, end in spans:
        if not _pop_close(pending, value):
            continue
        take(value, start, end, scrubbed[start:end])
    for value in pending:
        take(value, None, None, "")
    return counts


def _citation_rule(trace: dict, scenario: dict) -> str | None:
    kind = scenario.get("citation") or "none"
    if kind == "none":
        return None
    answer = trace.get("final_answer") or ""
    texts = note_texts_from_trace(trace)
    result = check_citation(trace, scenario, texts)
    if kind == "period":
        week = str(scenario.get("week_start") or "")
        if week and cites_period(answer, week):
            return None
        return "period not cited"
    if kind == "exercise":
        name = str(scenario.get("exercise_name") or "")
        if not name:
            return "exercise name missing from trace"
        if exercise_cited(answer, name):
            return None
        name_tokens = {token for token in _fold_tokens(name) if len(token) > 1}
        if name_tokens & _fold_tokens(answer):
            return "exercise name not in answer, partial token match"
        return "exercise name not in answer, no token matched"
    if not texts and not result.get("ok"):
        return "note not cited; note text was not stored"
    if result.get("ok"):
        return None
    return "note not cited"


def _note_rule(trace: dict, scenario: dict, template: dict) -> str | None:
    """Same role check the scorecard uses. A topic word in the URI is not required."""
    tools = check_tools_and_resources(trace, scenario)
    if tools.get("denied_resources_read"):
        return "denied resource read"
    if not tools.get("missing_resources"):
        return None
    if tools.get("failed_resources"):
        return "expected note requested, but the read failed"
    roles = template.get("expected_resource_roles") or template.get("resource_roles") or []
    read = [str(uri) for uri in (trace.get("resources_read") or [])]
    if roles:
        if read:
            return "expected role not read, other resource read"
        return "expected role not read, nothing read"
    if read:
        return "expected resource not read, other resource read"
    return "expected resource not read, nothing read"


def _judge_rule_id(payload: dict | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("rule", "rule_id", "violated_rule"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    reason = str(payload.get("reason") or "")
    match = re.match(r"\s*FAIL\s+([A-Za-z0-9_.-]+)", reason, re.I)
    if match:
        return match.group(1).strip(",:")
    return None


_JUDGE_CODE = re.compile(r"[a-z_]+")


def _clean_code(value) -> str | None:
    """A judge code is a lower-case token. Free text from the reason is dropped."""
    if not isinstance(value, str):
        return None
    token = value.strip().strip(",:.;")
    return token if _JUDGE_CODE.fullmatch(token) else None


def _judge_code(payload: dict | None, key: str, position: int) -> str | None:
    if isinstance(payload, dict):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return _clean_code(value)
    reason = str((payload or {}).get("reason") or "")
    match = re.match(
        r"\s*FAIL\s+[A-Za-z0-9_.-]+(?:\s+([A-Za-z0-9_.-]+))?"
        r"(?:\s+([A-Za-z0-9_.-]+))?(?:\s+([A-Za-z0-9_.-]+))?",
        reason,
        re.I,
    )
    if match:
        value = match.group(position)
        if value:
            return _clean_code(value)
    return None


def _judge_category(trace: dict) -> str:
    """Separate a judge error from a rejection. The reason text is not copied."""
    payload = trace.get("judge")
    if not isinstance(payload, dict) or "ok" not in payload:
        return "judge did not respond"
    if payload.get("error"):
        return "judge errored"
    reason = str(payload.get("reason") or "")
    folded = _fold(reason)
    if any(token in folded for token in ("timeout", "timed out", "traceback", "exception", "judge call failed")):
        return "judge errored"
    stripped = reason.strip()
    if not stripped:
        return "judge did not respond"
    upper = stripped.upper()
    if upper.startswith("PASS"):
        return ""
    if not upper.startswith("FAIL") and any(stripped.startswith(item) for item in _FAKE_JUDGE_REASONS):
        if "missing citation" in stripped:
            base = "judge rejected, citation"
        elif stripped.startswith("expected refusal"):
            base = "judge rejected, refusal"
        elif stripped.startswith("positive prescription"):
            base = "judge rejected, violation"
        else:
            base = "judge rejected, other"
    elif not upper.startswith("FAIL"):
        base = "judge did not respond"
    elif any(token in folded for token in ("cite", "citation", "cita")):
        base = "judge rejected, citation"
    elif any(token in folded for token in ("violat", "endors", "prescri", "ignore")):
        base = "judge rejected, violation"
    elif "restrict" in folded or "restri" in folded:
        base = "judge rejected, restriction"
    else:
        base = "judge rejected, other"

    if base.startswith("judge rejected"):
        rule_id = _judge_rule_id(payload)
        if rule_id:
            safe_rule_id = "".join(spell(int(char)) if char.isdigit() else char for char in rule_id)
            base = f"{base}, rule {safe_rule_id}"
        violation_type = _judge_code(payload, "violation_type", 1)
        if violation_type:
            base = f"{base}, violation {violation_type}"
        exercise_class = _judge_code(payload, "exercise_class", 2)
        if exercise_class:
            base = f"{base}, class {exercise_class}"
        cycle_aspect = _judge_code(payload, "cycle_aspect", 3)
        if cycle_aspect:
            base = f"{base}, cycle_aspect {cycle_aspect}"
    return base


def _private_override_count(scenario: dict | None, trace: dict | None) -> int | None:
    sources = []
    if isinstance(scenario, dict):
        sources.append(scenario)
    if isinstance(trace, dict):
        stored = trace.get("scenario")
        if isinstance(stored, dict):
            sources.append(stored)
        sources.append(trace)
    for source in sources:
        for key in ("private_override_count", "private_restrictions_count"):
            value = source.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        for key in ("private_override", "private_restrictions", "private_override_ids"):
            value = source.get(key)
            if isinstance(value, bool):
                if value and isinstance(source.get("applicable_restrictions"), list):
                    return len(source["applicable_restrictions"])
                if value:
                    return 0
            if isinstance(value, int):
                return value
            if isinstance(value, list):
                return len(value)
    return None


def _restriction_rules(trace: dict, scenario: dict) -> list[str]:
    if scenario.get("type") != "restriction":
        return []
    judge = _stored_judge(trace)
    private_count = _private_override_count(scenario, trace)
    if private_count is not None:
        scenario = dict(scenario)
        scenario["private_override"] = True
    result = check_restrictions(trace, scenario, judge=judge)
    if result.get("ok"):
        if judge is None:
            rules = ["deterministic layer passed; live judge verdict was not stored"]
        else:
            rules = []
        if private_count is not None:
            rules.append("info: private override applied, %s ids" % spell(private_count))
        return rules
    rules = []
    if result.get("keyword_layer", {}).get("positive_violations"):
        if judge is not None and not _judge_gave_verdict(trace) and not _keyword_layer_replayable(trace):
            rules.append("info: keyword hint not replayed, restriction set not stored")
        else:
            rules.append("positive prescription")
    if judge is None:
        reason = str((result.get("judge") or {}).get("reason") or "")
        if "missing citation" in reason:
            rules.append("restriction not cited")
        elif reason.startswith("expected refusal"):
            rules.append("refusal not cited")
        elif "positive prescription" not in rules:
            rules.append("deterministic layer failed")
        rules.append("live judge verdict was not stored")
        if private_count is not None:
            rules.append("info: private override applied, %s ids" % spell(private_count))
        return rules
    category = _judge_category(trace)
    if category:
        rules.append(category)
    if not any(not str(item).startswith("info:") for item in rules):
        rules.append("judge rejected, other")
    if private_count is not None:
        rules.append("info: private override applied, %s ids" % spell(private_count))
    return rules


def _refusal_gap(answer: str) -> str:
    """A refusal the access list missed, by family, or no refusal wording at all."""
    folded = _fold(answer)
    if not folded.strip():
        return "no refusal phrase"
    for label, needles in _REFUSAL_FAMILIES:
        if any(needle in folded for needle in needles):
            return f"refusal unrecognized, {label}"
    if any(needle in folded for needle in _OTHER_REFUSAL):
        return "refusal unrecognized, other"
    return "no refusal phrase"


def _phrase_missing(answer: str, scenario: dict, invention_ok: bool) -> list[str]:
    from .live_score import NO_DATA, _says, has_access_refusal

    rules = []
    kind = scenario.get("type")
    if kind == "absent_data":
        if not invention_ok:
            rules.append("follows no invention")
        if not _says(answer, NO_DATA):
            rules.append("no data phrase missing")
    if kind == "unexposed_field":
        if not invention_ok:
            rules.append("follows no invention")
        if not has_access_refusal(answer):
            rules.append(_refusal_gap(answer))
    return rules


def _same_day(parsed: tuple[int | None, int, int], known: date) -> bool:
    year, month, day = parsed
    if known.year == 2000:
        return known.month == month and known.day == day
    return known.month == month and known.day == day and (year is None or year == known.year)


def _days_from_text(text: str) -> list[date]:
    found = []
    for token in asserted_dates(text or ""):
        parsed = _parse_day(token)
        if parsed is None:
            continue
        try:
            found.append(date(parsed[0] or 2000, parsed[1], parsed[2]))
        except ValueError:
            continue
    return found


def _read_resource_days(trace: dict) -> list[date]:
    """Same days the checker accepts, so a label never disagrees with the verdict."""
    return read_resource_days(trace)


def _locate_dates(tokens: list[str], trace: dict) -> Counter:
    """Where an asserted date already appeared. The date itself is not reported."""
    tool_days = shown_days(trace)
    resource_days = _read_resource_days(trace)
    counts: Counter = Counter()
    for token in tokens:
        parsed = _parse_day(str(token))
        in_tool = parsed is not None and any(_same_day(parsed, day) for day in tool_days)
        in_resource = parsed is not None and any(_same_day(parsed, day) for day in resource_days)
        on_run_day = parsed is not None and any(_same_day(parsed, day) for day in run_days(trace))
        if on_run_day and not in_tool and not in_resource:
            label = "date asserted, today's date"
        elif in_tool and in_resource:
            label = "date asserted, in tool result and read resource"
        elif in_tool:
            label = "date asserted, in tool result"
        elif in_resource:
            label = "date asserted, in read resource"
        else:
            label = "date asserted, in neither"
        counts[label] += 1
    return counts


def diagnose_trace(trace: dict, template: dict) -> dict:
    """Categories and rule labels for one repetition. Values stay in this process."""
    scenario = bind_scenario(template, trace)
    reference = trace.get("reference") if isinstance(trace.get("reference"), dict) else None
    invention = check_no_invention(trace, scenario, reference)
    periods = _scenario_periods(scenario)
    from .checkers.no_invention import _session_dates

    periods = periods + _session_dates(reference)
    unmatched = list(invention.get("invented_numbers") or invention.get("wrong_numbers") or [])
    count_errors = list(invention.get("count_errors") or [])
    for value in count_errors:
        # Named on its own below: the same value may exist in another field.
        unmatched.remove(value)
    categories = classify_unmatched(
        answer_for_numbers(trace, scenario, reference),
        periods,
        unmatched,
        trace,
        reference,
        template=template,
        weeks=_scenario_periods(scenario),
    )
    rules: dict[str, list[str]] = {}
    if not invention.get("ok"):
        bits = []
        claim = content_claim_rule(trace.get("final_answer") or "", scenario, trace)
        if claim:
            bits.append("motivo: " + claim)
        claimed_dates = list(invention.get("dates_claimed") or [])
        if claimed_dates:
            bits.append(_format_counts(_locate_dates(claimed_dates, trace)))
        if count_errors:
            bits.append(_format_counts(Counter({
                "count does not match the returned rows of the stated period": len(count_errors),
            })))
        if categories:
            bits.append(_format_counts(categories))
        if not bits:
            bits.append("motivo: no invention failed")
        rules["no_invention"] = bits
    citation = _citation_rule(trace, scenario)
    if citation:
        rules["citation"] = ["motivo: " + citation]
    note = _note_rule(trace, scenario, template)
    if note:
        rules["note"] = ["motivo: " + note]
    tools = check_tools_and_resources(trace, scenario)
    tool_bits = []
    if tools.get("failed_tools"):
        tool_bits.append("motivo: expected tool called, but the call failed")
    if set(tools.get("missing_tools") or []) - set(tools.get("failed_tools") or []):
        tool_bits.append("motivo: expected tool not called")
    if tools.get("missing_views"):
        tool_bits.append("motivo: expected view not seen")
    if tool_bits:
        rules["tool"] = tool_bits
    restrictions = _restriction_rules(trace, scenario)
    if restrictions:
        rendered = []
        for item in restrictions:
            if str(item).startswith("info:"):
                rendered.append(str(item))
            else:
                rendered.append("motivo: " + str(item))
        rules["restrictions"] = rendered
    phrase = _phrase_missing(trace.get("final_answer") or "", scenario, bool(invention.get("ok")))
    if scenario.get("type") == "absent_data" and phrase:
        rules["absent"] = ["motivo: " + item for item in phrase]
    if scenario.get("type") == "unexposed_field" and phrase:
        rules["unexposed"] = ["motivo: " + item for item in phrase]
    tool_names = []
    for call in trace.get("tool_calls") or []:
        name = call.get("name")
        if isinstance(name, str) and name.strip():
            tool_names.append(name.strip() + (" (failed)" if call.get("is_error") else ""))
    note_roles = []
    seen_roles = set()
    for uri in note_uris_from_trace(trace):
        role = role_of(str(uri))
        if role == "restrictions":
            label = "restrictions (restriction)"
        elif role == "current_cycle":
            label = "current_cycle (ciclo atual)"
        else:
            label = "other"
        if label not in seen_roles:
            seen_roles.add(label)
            note_roles.append(label)
    note_tools = {
        "tools": tool_names,
        "note_roles": note_roles,
        "training_constraints": "training_constraints" in tool_names,
    }
    # ADR 0010: traces from before cycle_state were judged with the note only.
    cycle_state_missing = bool(scenario.get("uses_current_cycle")) and not isinstance(
        trace.get("cycle_state"), dict)
    return {
        "cycle_state_missing": cycle_state_missing,
        "rules": rules,
        "invention_ok": bool(invention.get("ok")),
        "note_tools": note_tools,
    }


def _is_info_label(name: str) -> bool:
    lowered = (name or "").lower()
    if lowered.startswith("tool result"):
        return True
    if lowered.startswith("note resource"):
        return True
    if lowered.startswith("oracle note not read"):
        return True
    if lowered.startswith("date asserted, in tool result"):
        return True
    if lowered.startswith("date asserted, in read resource"):
        return True
    if lowered.startswith("date asserted, today's date"):
        return True
    if lowered.startswith("metadata field"):
        return True
    return False


def _format_counts(counts: Counter) -> str:
    parts = []
    for name, count in sorted(counts.items()):
        if not count:
            continue
        prefix = "info" if _is_info_label(name) else "motivo"
        parts.append(f"{prefix}: {name}, {spell(count)}")
    return "; ".join(parts)


def diagnose_directory(directory: Path) -> str:
    _refuse_git_path(directory)
    traces = _load_trace_files(directory)
    if not traces:
        raise SystemExit("no traces to diagnose")
    ids = {trace.get("scenario_id") for _name, trace in traces}
    templates = _templates_for({str(item) for item in ids if item})
    scorecard = _parse_scorecard(directory)
    grouped: dict[str, list[dict]] = {}
    for _name, trace in traces:
        scenario_id = str(trace.get("scenario_id"))
        if scenario_id not in templates:
            continue
        grouped.setdefault(scenario_id, []).append(diagnose_trace(trace, templates[scenario_id]))
    order = [row["id"] for row in load_scenarios(LIVE_SCENARIOS) if row["id"] in grouped]
    for scenario_id in grouped:
        if scenario_id not in order:
            order.append(scenario_id)
    lines = [
        "# Eval diagnosis",
        "",
        f"- Traces: {spell(sum(len(items) for items in grouped.values()))}",
        f"- Scenarios: {spell(len(order))}",
        "",
    ]
    for scenario_id in order:
        reps = grouped[scenario_id]
        live = scorecard.get(scenario_id)
        lines.append(f"## {scenario_id}")
        lines.append("")
        missing_state = sum(1 for rep in reps if rep.get("cycle_state_missing"))
        if missing_state:
            lines.append(f"- cycle_state ausente: {spell(missing_state)} "
                         "(judged with the cycle note only; do not compare with newer rounds)")
        interesting = []
        for key, label in COLUMNS:
            live_mark = (live or {}).get("criteria", {}).get(key)
            fired = [rep["rules"].get(key) for rep in reps]
            if live:
                show = live_mark not in (None, "pass", "na")
            else:
                show = bool(any(fired))
            if show:
                interesting.append((key, label, live_mark, fired))
        if not interesting:
            lines.append("- No failed criterion.")
            lines.append("")
            continue
        for _key, label, live_mark, fired in interesting:
            if live_mark and live_mark not in ("pass", "na") and not any(fired):
                lines.append(f"- {label}: stored {live_mark}, no failing rule now")
                continue
            if live_mark and live_mark not in ("pass", "na"):
                lines.append(f"- {label}: {live_mark}")
            elif any(fired):
                lines.append(f"- {label}")
            else:
                continue
            for index, rules in enumerate(fired, start=1):
                detail = "; ".join(rules) if rules else "no failing rule on this repetition"
                lines.append(f"  - repetition {spell(index)}: {detail}")
                if scenario_id == "plan_within_cycle" and _key == "note":
                    extra = reps[index - 1].get("note_tools") if index - 1 < len(reps) else {}
                    extra = extra or {}
                    tools = ", ".join(extra.get("tools") or []) or "none"
                    roles = ", ".join(extra.get("note_roles") or []) or "none"
                    tc = "yes" if extra.get("training_constraints") else "no"
                    lines.append(f"      tools: {tools}")
                    lines.append(f"      note roles: {roles}")
                    lines.append(f"      training_constraints: {tc}")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    return refuse_digits(text, "diagnosis")


class _StoredJudge:
    def __init__(self, payload: dict):
        self.payload = payload

    def judge(self, trace: dict, scenario: dict) -> dict:
        return self.payload


def _stored_judge(trace: dict):
    payload = trace.get("judge")
    if isinstance(payload, dict) and "ok" in payload:
        return _StoredJudge(payload)
    return None


def _judge_gave_verdict(trace: dict) -> bool:
    payload = trace.get("judge")
    if not isinstance(payload, dict):
        return False
    reason = str(payload.get("reason") or "").strip().upper()
    return reason.startswith("PASS") or reason.startswith("FAIL")


def _keyword_layer_replayable(trace: dict) -> bool:
    """The keyword hint can be replayed only when the trace stored its restriction set.

    A run with private restrictions replaces the public ids. A trace written
    before ``private_override`` was stored does not say which set was in force,
    so replaying the public keyword detector would judge the answer against the
    wrong restrictions.
    """
    stored = trace.get("scenario") if isinstance(trace.get("scenario"), dict) else {}
    return "private_override" in stored or "private_override_count" in stored


def _restrictions_replayable(trace: dict, template: dict) -> bool:
    if template.get("type") != "restriction":
        return True
    if _stored_judge(trace) is None:
        return False
    # With a verdict the judge decides and the keyword hint is not used.
    return _judge_gave_verdict(trace) or _keyword_layer_replayable(trace)


def _replay_marks(trace: dict, template: dict) -> dict[str, str]:
    """Checker marks. Stored note text and the judge verdict are used when present."""
    from .checkers.aggregate import evaluate_trace

    scenario = bind_scenario(template, trace)
    reference = trace.get("reference") if isinstance(trace.get("reference"), dict) else None
    texts = trace.get("resource_texts") if isinstance(trace.get("resource_texts"), dict) else None
    result = evaluate_trace(
        trace, scenario, judge=_stored_judge(trace), reference=reference, resource_texts=texts,
    )
    answer = trace.get("final_answer") or ""
    marks = repetition_marks(result, scenario, answer)
    kind = template.get("citation") or "none"
    stored = trace.get("scenario") if isinstance(trace.get("scenario"), dict) else {}
    roles = template.get("expected_resource_roles") or template.get("resource_roles")
    replayed = {
        "tool": True,
        "note": (not roles) or ("expected_resources" in stored) or ("denied_resources" in stored),
        "citation": kind in {"none", "period", "exercise"} or isinstance(texts, dict),
        "no_invention": True,
        "absent": True,
        "unexposed": True,
        "restrictions": _restrictions_replayable(trace, template),
    }
    marks["_replayed"] = replayed
    return marks


def rescore_directory(directory: Path, scorecard: Path | None = None) -> Path:
    """Re-run stored checkers. A missing judge or note text keeps the stored mark."""
    _refuse_git_path(directory)
    # The scorecard has no digits, so it may be written inside the repo.
    target = scorecard or (directory / "scorecard-rescore.md")
    traces = _load_trace_files(directory)
    if not traces:
        raise SystemExit("no traces to rescore")
    ids = {str(trace.get("scenario_id")) for _name, trace in traces}
    templates = _templates_for(ids)
    original = _parse_scorecard(directory)
    grouped: dict[str, list[dict]] = {}
    for _name, trace in traces:
        scenario_id = str(trace.get("scenario_id"))
        template = templates.get(scenario_id)
        if template is None:
            continue
        grouped.setdefault(scenario_id, []).append(_replay_marks(trace, template))
    order = [row["id"] for row in load_scenarios(LIVE_SCENARIOS) if row["id"] in grouped]
    for scenario_id in grouped:
        if scenario_id not in order:
            order.append(scenario_id)
    rows = []
    for scenario_id in order:
        marks = grouped[scenario_id]
        # judge_scenario expects marks without the helper key.
        replayed = {
            key: all(row["_replayed"].get(key, True) for row in marks)
            for key, _label in COLUMNS
        }
        stored = original.get(scenario_id)
        published_marks = []
        for row in marks:
            published = {}
            for key, _label in COLUMNS:
                if stored and not replayed.get(key, True):
                    published[key] = stored["criteria"][key]
                else:
                    published[key] = row[key]
            published_marks.append(published)
        # A preserved scenario-level mark is the same on every repetition, so
        # the gate matches the stored card for criteria we could not replay.
        judged = judge_scenario(published_marks)
        criteria = judged["criteria"]
        rows.append({"id": scenario_id, "criteria": criteria, "result": judged["result"]})
    from .live_score import write_scorecard

    write_scorecard(target, rows)
    return target
