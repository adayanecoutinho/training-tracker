"""The live eval reaches the training MCP through the gateway (ADR 0008, amendment 1).

Headless Claude Code, the oracle and the API client all use the same URL
(``TREINO_EVAL_GATEWAY_URL``, for example ``https://<gateway>/mcp``) and the
same OAuth token, so they see the same tools, the same ``training_`` prefix and
the same server instructions as the owner's chat. The token never goes into a
log, a trace, the scorecard or an exception message.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .privacy import inside_git_worktree, write_private_file

GATEWAY_URL_VAR = "TREINO_EVAL_GATEWAY_URL"
SERVER_NAME = "treino"
PREFIX = "training_"

# Public names through the gateway: the backend prefix plus the tool name. The
# gateway does not prefix a name that already starts with it.
SESSION_SUMMARY = "training_session_summary"
PERIOD_TOTALS = "training_period_totals"
EXERCISE_PROGRESSION = "training_exercise_progression"
CONSTRAINTS = "training_constraints"
CYCLE_STATE = "training_cycle_state"
READ_TOOLS = (SESSION_SUMMARY, PERIOD_TOTALS, EXERCISE_PROGRESSION, CONSTRAINTS, CYCLE_STATE)
REQUIRED_TOOLS = (SESSION_SUMMARY, PERIOD_TOTALS, EXERCISE_PROGRESSION)
RESOURCE_TOOLS = ("ListMcpResourcesTool", "ReadMcpResourceTool")

GATEWAY_FAILED = (
    "The gateway call failed. Check TREINO_EVAL_GATEWAY_URL, "
    "or run python -m eval login again."
)


# JSON-RPC codes that the SDK also gives to a request without a usable answer: invalid
# request (redirect, wrong content type, lost session), parse error, connection closed
# and timeout. It raises the same ``MCPError`` class for these and for a server answer.
NO_ANSWER_CODES = frozenset({-32600, -32700, -32000, -32001})


def public_name(name: str) -> str:
    """``session_summary`` → ``training_session_summary``; a prefixed name stays."""
    return name if name.startswith(PREFIX) else PREFIX + name


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(raw: str, what: str) -> str:
    """https only, except a loopback host (the fake servers in tests). No userinfo."""
    parts = urlsplit(raw)
    if parts.username or parts.password:
        raise SystemExit(f"{what} must not carry a user or a password")
    if parts.scheme == "https" and parts.hostname:
        return raw
    if parts.scheme == "http" and is_loopback(parts.hostname):
        return raw
    raise SystemExit(f"{what} must be an https URL")


def gateway_url() -> str:
    raw = os.environ.get(GATEWAY_URL_VAR, "").strip()
    if not raw:
        raise SystemExit(f"{GATEWAY_URL_VAR} is required for --live (https://<gateway>/mcp)")
    return check_url(raw, GATEWAY_URL_VAR)


async def _is_server_answer(response) -> bool:
    """A 400 or 404 may carry the MCP server's own JSON-RPC error. No other status does.

    Same test as the SDK, with its own parser: for any other body the SDK makes up an error.
    """
    from mcp.types import JSONRPCError, jsonrpc_message_adapter

    if response.status_code not in (400, 404):
        return False
    if not response.headers.get("content-type", "").lower().startswith("application/json"):
        return False
    try:
        message = jsonrpc_message_adapter.validate_json(await response.aread(), by_name=False)
    except ValueError:
        return False
    return isinstance(message, JSONRPCError)


@asynccontextmanager
async def connect(token: str | None = None, http_failures: list[int] | None = None):
    """One MCP ``Client`` over Streamable HTTP with the eval's bearer token.

    ``http_failures`` receives the status of each refused request (expired token, gateway
    down). The SDK turns it into an ``MCPError`` that looks like an answer of the server.
    """
    try:
        import httpx2
        from mcp.client import Client
        from mcp.client.streamable_http import streamable_http_client
    except ImportError as error:
        raise SystemExit('Live mode needs the mcp package: pip install -e ".[mcp,eval]"') from error
    from .oauth import access_token

    # The HTTP client logs each request line at INFO. Keep the gateway URL out of the console.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    url = gateway_url()
    bearer = token if token is not None else access_token()

    async def note_failure(response):
        if http_failures is None or response.request.method != "POST" or response.status_code < 400:
            return
        if not await _is_server_answer(response):
            http_failures.append(response.status_code)

    http = httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {bearer}"},
        timeout=httpx2.Timeout(30.0, read=300.0),
        event_hooks={"response": [note_failure]},
    )
    async with http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


def allowed_tools(listed) -> list[str]:
    """The read tools the gateway listed, in a fixed order. Anything else is not allowed."""
    names = set(listed)
    return [name for name in READ_TOOLS if name in names]


def write_mcp_config(out_dir: Path, token: str) -> Path:
    """``mcp.json`` next to the traces: one HTTP server, the gateway, with the bearer token.

    The file holds the token, so it gets the same guard as the token file:
    outside any git checkout, mode 600 where the OS supports it.
    """
    path = Path(out_dir) / "mcp.json"
    if inside_git_worktree(path):
        raise SystemExit("TREINO_EVAL_OUT must be outside any git repository")
    payload = {"mcpServers": {SERVER_NAME: {
        "type": "http",
        "url": gateway_url(),
        "headers": {"Authorization": f"Bearer {token}"},
    }}}
    write_private_file(path, json.dumps(payload) + "\n")
    return path
