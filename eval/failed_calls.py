"""Counts of tool calls and note reads that failed, for the scorecard and the terminal.

Counts only: no tool result, error text, note URI or note name. They never change a mark.
A trace that did not record a count gives "not recorded", never zero.
"""

from __future__ import annotations

NOT_RECORDED = "not recorded"
# The API client keeps a note read in ``tool_calls`` too. It is counted as a read only.
READ_TOOL = "read_methodology_resource"

METRICS = (
    ("tool_errors", "tool calls with an error"),
    ("tool_no_result", "tool calls without a result"),
    ("read_errors", "note reads with an error"),
    ("read_no_result", "note reads without a result"),
)

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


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


def _count(attempts, field: str) -> int | None:
    """Attempts with ``field`` set. None when the list or the field of any attempt is missing."""
    if not isinstance(attempts, list):
        return None
    if any(not isinstance(item, dict) or not isinstance(item.get(field), bool) for item in attempts):
        return None
    return sum(item[field] for item in attempts)


def _tool_attempts(trace: dict) -> list | None:
    """Tool calls without the note reads, plus the listings the headless client keeps apart.

    None when a list is missing, or when a call has no name and could be a note read.
    """
    calls, lists = trace.get("tool_calls"), trace.get("resource_lists")
    if not isinstance(calls, list) or not isinstance(lists, list):
        return None
    if any(not isinstance(call, dict) or not call.get("name") for call in calls):
        return None
    return [call for call in calls if call["name"] != READ_TOOL] + lists


def count_trace(trace: dict) -> dict[str, int | None]:
    """Every attempt that failed in one repetition, also when another attempt worked.

    None means not recorded: the client failed and left no list of calls, or the trace
    lacks a field that this count needs. A missing field is never read as an empty list.
    """
    if trace.get("error"):
        return {key: None for key, _label in METRICS}
    tools, reads = _tool_attempts(trace), trace.get("resource_reads")
    return {
        "tool_errors": _count(tools, "is_error"),
        "tool_no_result": _count(tools, "no_result"),
        "read_errors": _count(reads, "is_error"),
        "read_no_result": _count(reads, "no_result"),
    }


def add_up(traces: list[dict]) -> dict:
    """For each metric: attempts, repetitions with at least one, repetitions not recorded."""
    counted = [count_trace(trace) for trace in traces]
    summary = {}
    for key, _label in METRICS:
        known = [row[key] for row in counted if row[key] is not None]
        summary[key] = {
            "count": sum(known),
            "repetitions": sum(value > 0 for value in known),
            "not_recorded": len(counted) - len(known),
        } if known else NOT_RECORDED
    return summary


def _describe_metric(value) -> str:
    if not isinstance(value, dict):
        return NOT_RECORDED
    def repetitions(count: int) -> str:
        return f"{spell(count)} repetition{'' if count == 1 else 's'}"

    text = spell(value["count"])
    if value["count"]:
        text += f" in {repetitions(value['repetitions'])}"
    if value["not_recorded"]:
        text += f" ({NOT_RECORDED} in {repetitions(value['not_recorded'])})"
    return text


def describe(summary: dict | None) -> str:
    """One line, in words. A missing summary is not recorded."""
    summary = summary or {}
    return "; ".join(f"{label}: {_describe_metric(summary.get(key))}" for key, label in METRICS)
