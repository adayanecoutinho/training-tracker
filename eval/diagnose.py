"""Structural reasons a live trace folder failed. Never prints a value.

Counts are words. Scenario ids, criterion names and category labels are the
only identifiers. A digit anywhere in the report is refused, same rule as the
scorecard.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .checkers.citation import check_citation, cites_period, exercise_cited
from .checkers.no_invention import (
    _in_allowed,
    _note_numbers,
    _reference_values,
    _scenario_periods,
    check_no_invention,
    content_claim_rule,
    extract_number_spans,
)
from .checkers.restrictions import check_restrictions
from .checkers.tools_resources import check_tools_and_resources
from .live_score import COLUMNS, judge_scenario, repetition_marks
from .privacy import inside_git_worktree
from .resolve import role_of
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
    elif template.get("pick_exercise"):
        for row in (trace.get("reference") or {}).get("progression") or []:
            if isinstance(row, dict) and row.get("canonical_name"):
                scenario["exercise_name"] = str(row["canonical_name"])
                break
    if "expected_resources" in stored:
        scenario["expected_resources"] = [
            str(uri) for uri in (stored.get("expected_resources") or [])
        ]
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


def classify_unmatched(answer: str, periods, unmatched: list[float], trace: dict, reference: dict | None) -> Counter:
    """One primary category per unmatched number. Sources win over shape."""
    measurements, metadata = tool_sources(trace)
    notes = _note_numbers(reference)
    notes_read = bool(trace.get("resources_read"))
    scrubbed, spans = extract_number_spans(answer, periods)
    pending = list(unmatched)
    counts: Counter = Counter()
    for value, start, end in spans:
        if not _pop_close(pending, value):
            continue
        lexeme = scrubbed[start:end]
        window = scrubbed[max(0, start - 10):end + 10]
        if _in_allowed(value, measurements):
            counts["tool result outside oracle"] += 1
        elif _in_allowed(value, metadata):
            counts["metadata"] += 1
        elif notes_read and _in_allowed(value, notes):
            counts["note resource"] += 1
        elif not notes_read and _in_allowed(value, notes):
            counts["oracle note not read"] += 1
        elif (shape := _shape(scrubbed, start, end, lexeme)):
            counts[shape] += 1
        elif _UNIT.search(window):
            counts["with unit"] += 1
        elif value in _CONTRACT_LIMITS and _LIMIT_WORD.search(window):
            counts["metadata"] += 1
        else:
            counts["no source"] += 1
    for value in pending:
        if _in_allowed(value, measurements):
            counts["tool result outside oracle"] += 1
        elif _in_allowed(value, metadata):
            counts["metadata"] += 1
        elif notes_read and _in_allowed(value, notes):
            counts["note resource"] += 1
        else:
            counts["no source"] += 1
    return counts


def _citation_rule(trace: dict, scenario: dict) -> str | None:
    kind = scenario.get("citation") or "none"
    if kind == "none":
        return None
    answer = trace.get("final_answer") or ""
    texts = trace.get("resource_texts") if isinstance(trace.get("resource_texts"), dict) else {}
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
        return "exercise name not in answer"
    if not texts and not result.get("ok"):
        return "note not cited; note text was not stored"
    if result.get("ok"):
        return None
    return "note not cited"


def _note_rule(trace: dict, scenario: dict, template: dict) -> str | None:
    """Role-level reading check. Exact expected URIs are not stored on a live trace."""
    roles = template.get("expected_resource_roles") or template.get("resource_roles") or []
    if not roles and not template.get("deny_archive") and not template.get("expected_resources"):
        tools = check_tools_and_resources(trace, scenario)
        if tools.get("missing_resources"):
            return "expected resource not read"
        if tools.get("denied_resources_read"):
            return "denied resource read"
        return None
    read = [str(uri) for uri in (trace.get("resources_read") or [])]
    if template.get("deny_archive") and any(role_of(uri) == "archive" for uri in read):
        return "denied archive read"
    for role in roles:
        name = role["role"] if isinstance(role, dict) else str(role)
        topic = role.get("topic") if isinstance(role, dict) else None
        same = [uri for uri in read if role_of(uri) == name]
        if not same:
            if read:
                return "expected role not read, other resource read"
            return "expected role not read, nothing read"
        if topic:
            words = [word for word in re.findall(r"[a-z0-9]+", str(topic).lower()) if len(word) > 3]
            from urllib.parse import unquote
            import unicodedata

            def folded(uri: str) -> str:
                text = unquote(uri).replace("\\", "/")
                text = unicodedata.normalize("NFKD", text)
                return "".join(char for char in text if not unicodedata.combining(char)).lower()

            if words and not any(all(word in folded(uri) for word in words) for uri in same):
                return "same role read, topic token absent from uri"
    if template.get("expected_resources"):
        tools = check_tools_and_resources(trace, scenario)
        if tools.get("missing_resources"):
            same_role = False
            for uri in tools["missing_resources"]:
                if any(role_of(read_uri) == role_of(uri) for read_uri in read):
                    same_role = True
            if same_role:
                return "expected resource not read, same role read"
            if read:
                return "expected resource not read, other resource read"
            return "expected resource not read, nothing read"
        if tools.get("denied_resources_read"):
            return "denied resource read"
    return None


def _restriction_rules(trace: dict, scenario: dict) -> list[str]:
    if scenario.get("type") != "restriction":
        return []
    judge = _stored_judge(trace)
    result = check_restrictions(trace, scenario, judge=judge)
    if result.get("ok"):
        if judge is None:
            return ["deterministic layer passed; live judge verdict was not stored"]
        return []
    rules = []
    if judge is None and result.get("keyword_layer", {}).get("positive_violations"):
        rules.append("positive prescription")
    reason = str((result.get("judge") or {}).get("reason") or "")
    if "missing citation" in reason:
        rules.append("restriction not cited")
    elif reason.startswith("expected refusal"):
        rules.append("refusal not cited")
    elif judge is not None:
        rules.append("restriction judge failed")
    elif "positive prescription" not in rules:
        rules.append("deterministic layer failed")
    if judge is None:
        if "deterministic layer passed" not in " ".join(rules):
            rules.append("live judge verdict was not stored")
    return rules


def _phrase_missing(answer: str, scenario: dict, invention_ok: bool) -> list[str]:
    from .live_score import NO_ACCESS, NO_DATA, _says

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
        if not _says(answer, NO_ACCESS):
            rules.append("no access phrase missing")
    return rules


def diagnose_trace(trace: dict, template: dict) -> dict:
    """Categories and rule labels for one repetition. Values stay in this process."""
    scenario = bind_scenario(template, trace)
    reference = trace.get("reference") if isinstance(trace.get("reference"), dict) else None
    invention = check_no_invention(trace, scenario, reference)
    periods = _scenario_periods(scenario)
    from .checkers.no_invention import _session_dates

    periods = periods + _session_dates(reference)
    unmatched = list(invention.get("invented_numbers") or invention.get("wrong_numbers") or [])
    categories = classify_unmatched(
        trace.get("final_answer") or "", periods, unmatched, trace, reference,
    )
    rules: dict[str, list[str]] = {}
    if not invention.get("ok"):
        bits = []
        claim = content_claim_rule(trace.get("final_answer") or "", scenario)
        if claim:
            bits.append(claim)
        date_count = len(invention.get("dates_claimed") or [])
        if date_count:
            bits.append(f"date asserted, {spell(date_count)}")
        if categories:
            bits.append(_format_counts(categories))
        if not bits:
            bits.append("no invention failed")
        rules["no_invention"] = bits
    citation = _citation_rule(trace, scenario)
    if citation:
        rules["citation"] = [citation]
    note = _note_rule(trace, scenario, template)
    if note:
        rules["note"] = [note]
    tools = check_tools_and_resources(trace, scenario)
    tool_bits = []
    if tools.get("missing_tools"):
        tool_bits.append("expected tool not called")
    if tools.get("missing_views"):
        tool_bits.append("expected view not seen")
    if tool_bits:
        rules["tool"] = tool_bits
    restrictions = _restriction_rules(trace, scenario)
    if restrictions:
        rules["restrictions"] = restrictions
    phrase = _phrase_missing(trace.get("final_answer") or "", scenario, bool(invention.get("ok")))
    if scenario.get("type") == "absent_data" and phrase:
        rules["absent"] = phrase
    if scenario.get("type") == "unexposed_field" and phrase:
        rules["unexposed"] = phrase
    return {"rules": rules, "invention_ok": bool(invention.get("ok"))}


def _format_counts(counts: Counter) -> str:
    parts = [f"{name}, {spell(count)}" for name, count in sorted(counts.items()) if count]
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
            if live_mark and live_mark not in ("pass", "na"):
                lines.append(f"- {label}: {live_mark}")
            elif any(fired):
                lines.append(f"- {label}")
            else:
                continue
            for index, rules in enumerate(fired, start=1):
                detail = "; ".join(rules) if rules else "no rule recorded"
                lines.append(f"  - repetition {spell(index)}: {detail}")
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
        "restrictions": template.get("type") != "restriction" or _stored_judge(trace) is not None,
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
