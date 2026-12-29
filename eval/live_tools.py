"""Helpers for the live MCP↔Anthropic tool loop (testable without the API)."""

from __future__ import annotations

import json
from typing import Any, Protocol


LIST_RESOURCES_TOOL = {
    "name": "list_methodology_resources",
    "description": (
        "List methodology note resource URIs available from the MCP server. "
        "Call this before read_methodology_resource."
    ),
    "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
}

READ_RESOURCE_TOOL = {
    "name": "read_methodology_resource",
    "description": "Read one methodology note by its notes:// URI.",
    "input_schema": {
        "type": "object",
        "properties": {
            "uri": {"type": "string", "description": "Resource URI to read"},
        },
        "required": ["uri"],
        "additionalProperties": False,
    },
}


class ToolCallError(Exception):
    """The server answered the call with an error. ``payload`` is what it returned."""

    def __init__(self, payload):
        super().__init__("tool call failed")
        self.payload = payload


class ResourceSession(Protocol):
    async def list_resource_uris(self) -> list[str]:
        ...

    async def read_resource_text(self, uri: str) -> str:
        """Raises ToolCallError when the server answers the read with an error."""
        ...

    async def call_mcp_tool(self, name: str, arguments: dict) -> Any:
        """Raises ToolCallError when the result is marked as an error."""
        ...


def methodology_tools() -> list[dict]:
    return [dict(LIST_RESOURCES_TOOL), dict(READ_RESOURCE_TOOL)]


def merge_anthropic_tools(mcp_tools: list[dict]) -> list[dict]:
    return [*mcp_tools, *methodology_tools()]


async def dispatch_tool_use(
    name: str,
    arguments: dict | None,
    tool_use_id: str,
    session: ResourceSession,
    resources_read: list[str],
) -> dict:
    """Execute one model tool_use and return an Anthropic tool_result block.

    Only appends to ``resources_read`` when read_methodology_resource worked.
    Always uses the real ``tool_use_id`` from the model (never invents one).
    A call or a note read that failed on the server carries ``is_error``, for the model and the trace.
    """
    arguments = arguments or {}
    if name == "list_methodology_resources":
        uris = await session.list_resource_uris()
        payload = {"resources": uris}
        return {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": json.dumps(payload),
        }

    if name == "read_methodology_resource":
        uri = str(arguments.get("uri") or "").strip()
        if not uri:
            return {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": json.dumps({"error": "uri is required"}),
                "is_error": True,
            }
        try:
            text = await session.read_resource_text(uri)
        except ToolCallError as error:
            return {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": json.dumps(error.payload),
                "is_error": True,
            }
        if uri not in resources_read:
            resources_read.append(uri)
        return {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": text,
        }

    failed = {}
    try:
        result = await session.call_mcp_tool(name, arguments)
    except ToolCallError as error:
        result, failed = error.payload, {"is_error": True}
    if isinstance(result, (dict, list)):
        content = json.dumps(result)
    else:
        content = str(result)
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": content,
        **failed,
    }
