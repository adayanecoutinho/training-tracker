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


def parse_stream(text: str) -> dict:
    """Tool calls, resource URIs and the final answer. No partial-message deltas.

    Each call keeps ``is_error``. A note whose every read failed goes to
    ``resources_failed``, not to ``resources_read``, and its error text is not a note text.
    """
    calls: dict[str, dict] = {}
    order: list[str] = []
    resources: list[str] = []
    pending_resources: dict[str, str] = {}
    reads: list[tuple[str, str]] = []
    failed_reads: set[str] = set()
    resource_texts: dict[str, str] = {}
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
                uri = str(tool_input.get("uri") or "").strip()
                if name in RESOURCE_TOOLS or "notes://" in uri:
                    tool_id = str(block.get("id") or "")
                    if uri:
                        reads.append((tool_id, uri))
                    if tool_id and uri:
                        pending_resources[tool_id] = uri
                    continue
                if name in IGNORED_TOOLS:
                    continue
                tool_id = str(block.get("id") or f"call-{len(order)}")
                calls[tool_id] = {
                    "name": mcp_tool_name(name) or name,
                    "arguments": tool_input,
                    "views": [],
                    "result": {},
                    "is_error": False,
                }
                order.append(tool_id)
            elif kind == "tool_result":
                tool_id = str(block.get("tool_use_id") or "")
                failed = bool(block.get("is_error"))
                if tool_id in pending_resources:
                    if failed:
                        failed_reads.add(tool_id)
                        continue
                    resource_texts[pending_resources[tool_id]] = _result_text(block.get("content"))
                    continue
                parsed = _parsed_result(_result_text(block.get("content")))
                target = calls.get(tool_id)
                if target is None:
                    continue
                target["result"] = parsed if isinstance(parsed, dict) else {"raw": parsed}
                target["is_error"] = failed
                target["views"] = [] if failed else result_views(parsed)
            elif kind == "text" and role == "assistant" and not saw_result:
                text_value = block.get("text")
                if isinstance(text_value, str):
                    final = text_value

    failed_resources: list[str] = []
    for tool_id, uri in reads:
        target_list = failed_resources if tool_id in failed_reads else resources
        if uri not in target_list:
            target_list.append(uri)
    failed_resources = [uri for uri in failed_resources if uri not in resources]

    tool_calls = [calls[tool_id] for tool_id in order]
    views: list[str] = []
    for call in tool_calls:
        for view in call["views"]:
            if view not in views:
                views.append(view)
    return {
        "tool_calls": tool_calls,
        "resources_read": resources,
        "resources_failed": failed_resources,
        "resource_texts": resource_texts,
        "views": views,
        "final_answer": "" if is_error else final,
        "is_error": is_error,
        "subtype": subtype,
    }
