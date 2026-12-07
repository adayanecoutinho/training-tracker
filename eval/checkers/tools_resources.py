"""Deterministic check: expected tools, views and resources appear in the trace."""

from __future__ import annotations


def _tool_calls(trace: dict) -> list[dict]:
    return list(trace.get("tool_calls") or [])


def _resources_read(trace: dict) -> list[str]:
    return [str(uri) for uri in (trace.get("resources_read") or [])]


def _views_seen(trace: dict) -> set[str]:
    views = set()
    for call in _tool_calls(trace):
        for view in call.get("views") or []:
            views.add(str(view))
        result = call.get("result") or {}
        if isinstance(result, dict) and result.get("view"):
            views.add(str(result["view"]))
    for view in trace.get("views") or []:
        views.add(str(view))
    return views


def check_tools_and_resources(trace: dict, scenario: dict) -> dict:
    """Return whether expected tools/views/resources were used (soft gate).

    ``any_of_resources`` are alternatives: the check passes when any one was read.
    """
    tools_used = {str(call.get("name")) for call in _tool_calls(trace)}
    expected_tools = [str(name) for name in scenario.get("expected_tools") or []]
    missing_tools = [name for name in expected_tools if name not in tools_used]

    views_used = _views_seen(trace)
    expected_views = [str(name) for name in scenario.get("expected_views") or []]
    missing_views = [name for name in expected_views if name not in views_used]

    resources_used = set(_resources_read(trace))
    expected_resources = [str(uri) for uri in scenario.get("expected_resources") or []]
    # Restriction notes are alternatives: reading any one of them is enough.
    any_of = [str(uri) for uri in scenario.get("any_of_resources") or []]
    any_set = set(any_of)
    required = [uri for uri in expected_resources if uri not in any_set]
    missing_resources = [uri for uri in required if uri not in resources_used]
    if any_of and not any(uri in resources_used for uri in any_of):
        missing_resources.extend(uri for uri in any_of if uri not in resources_used)

    denied = [str(uri) for uri in scenario.get("denied_resources") or []]
    denied_hit = [uri for uri in denied if uri in resources_used]

    ok = not missing_tools and not missing_views and not missing_resources and not denied_hit
    return {
        "checker": "tools_resources",
        "ok": ok,
        "missing_tools": missing_tools,
        "missing_views": missing_views,
        "missing_resources": missing_resources,
        "denied_resources_read": denied_hit,
        "tools_used": sorted(tools_used),
        "views_used": sorted(views_used),
        "resources_used": sorted(resources_used),
    }
