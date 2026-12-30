"""Turn Claude Code ``stream-json`` lines into the trace shape the checkers use."""

from __future__ import annotations

import json

RESOURCE_TOOLS = {"ReadMcpResourceTool", "ReadMcpResource"}
IGNORED_TOOLS = {"ListMcpResourcesTool", "ListMcpResources"}


def mcp_tool_name(name: str) -> str | None:
    """``mcp__treino__training_session_summary`` → ``training_session_summary``. Otherwise None."""
    parts = name.split("__")
    if len(parts) >= 3 and parts[0] == "mcp":
        return "__".join(parts[2:])
    return None


def result_views(parsed) -> list[str]:
    """``view`` of one tool result, or ``views`` when it reads several (``period_totals``)."""
    if not isinstance(parsed, dict):
        return []
    views = []
    if parsed.get("view"):
        views.append(str(parsed["view"]))
    many = parsed.get("views")
    if isinstance(many, list):
        views.extend(str(item) for item in many if isinstance(item, str) and item)
    return views


def _loads(line: str) -> dict:
    try:
        payload = json.loads(line)
    except json.JSONDecodeError as error:
        raise ValueError("claude stream-json contained a non-JSON line") from error
    if not isinstance(payload, dict):
        raise ValueError("claude stream-json contained a non-object line")
    return payload


def _result_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    if isinstance(content, dict):
        return json.dumps(content)
    return str(content)


def _parsed_result(text: str):
    stripped = text.strip()
    if not stripped:
        return {}
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return {"raw": stripped}
    return payload if isinstance(payload, dict) else {"raw": stripped}


def _outcome(uses: list, results: list) -> tuple[bool, str] | None:
    """``(is_error, text)`` of the one result of an id, or None when there is no safe pairing.

    The same block sent twice is one use or one result. An id that names two different
    calls, or that got two different results, does not say which one is right.
    """
    return results[0] if len(uses) == 1 and len(results) == 1 else None


def parse_stream(text: str) -> dict:
    """Tool calls, resource URIs and the final answer. No partial-message deltas.

    Each call keeps ``is_error`` and ``no_result``. A call has no result when none came with
    its id, when it has no id, or when ``_outcome`` cannot pair them; it does not count as
    done. ``resource_reads`` keeps every read and ``resource_lists`` every listing of the
    notes. A note never read, with an error on some attempt, goes to ``resources_failed``.
    An error text is not a note text.
    """
    attempts: list[tuple[str, str, dict]] = []
    uses: dict[str, list[tuple[str, dict]]] = {}
    results: dict[str, list[tuple[bool, str]]] = {}
    final = ""
    saw_result = False
    is_error = False
    subtype = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        event = _loads(line)
        if event.get("type") == "result":
            if event.get("is_error"):
                is_error = True
            if event.get("subtype"):
                subtype = str(event.get("subtype"))
            if not is_error and "result" in event and event.get("result") is not None:
                final = str(event.get("result") or "")
            saw_result = True
            continue
        message = event.get("message") or {}
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        role = message.get("role")
        if isinstance(content, str) and role == "assistant" and not saw_result:
            final = content
            continue
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind in {"tool_use", "server_tool_use"}:
                name = str(block.get("name") or "")
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                tool_id = str(block.get("id") or "")
                if tool_id:
                    known = uses.setdefault(tool_id, [])
                    if (name, tool_input) in known:
                        continue
                    known.append((name, tool_input))
                attempts.append((tool_id, name, tool_input))
            elif kind == "tool_result":
                tool_id = str(block.get("tool_use_id") or "")
                result = (bool(block.get("is_error")), _result_text(block.get("content")))
                if tool_id in uses and result not in results.setdefault(tool_id, []):
                    results[tool_id].append(result)
            elif kind == "text" and role == "assistant" and not saw_result:
                text_value = block.get("text")
                if isinstance(text_value, str):
                    final = text_value

    tool_calls: list[dict] = []
    reads: list[dict] = []
    lists: list[dict] = []
    resource_texts: dict[str, str] = {}
    views: list[str] = []
    for tool_id, name, tool_input in attempts:
        outcome = _outcome(uses.get(tool_id, []), results.get(tool_id, []))
        failed, result_text = outcome or (False, "")
        flags = {"is_error": failed, "no_result": outcome is None}
        uri = str(tool_input.get("uri") or "").strip()
        if name in RESOURCE_TOOLS or "notes://" in uri:
            reads.append({"uri": uri, **flags})
            if uri and outcome and not failed:
                resource_texts[uri] = result_text
            continue
        if name in IGNORED_TOOLS:
            lists.append(flags)
            continue
        parsed = _parsed_result(result_text)
        call_views = [] if failed else result_views(parsed)
        tool_calls.append({
            "name": mcp_tool_name(name) or name,
            "arguments": tool_input,
            "views": call_views,
            "result": parsed,
            **flags,
        })
        views.extend(view for view in call_views if view not in views)

    resources = list(resource_texts)
    failed_resources = dict.fromkeys(
        read["uri"] for read in reads
        if read["is_error"] and read["uri"] and read["uri"] not in resource_texts)
    return {
        "tool_calls": tool_calls,
        "resources_read": resources,
        "resources_failed": list(failed_resources),
        "resource_reads": reads,
        "resource_lists": lists,
        "resource_texts": resource_texts,
        "views": views,
        "final_answer": "" if is_error else final,
        "is_error": is_error,
        "subtype": subtype,
    }
