"""Neutral system prompt for any chat connected to the MCP (ADR 0007)."""

NEUTRAL_SYSTEM = (
    "You answer from the connected MCP tools and methodology resources only. "
    "Use list_methodology_resources and read_methodology_resource to load notes; "
    "do not assume note text without reading it."
)
