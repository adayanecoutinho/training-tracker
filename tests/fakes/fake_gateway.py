"""Fictional MCP gateway for the live-eval tests: Streamable HTTP plus OAuth.

No database, no network beyond 127.0.0.1 and no real data. The MCP endpoint
serves the five ``training_`` read tools of the eval client profile and the
fictional notes as resources, and answers 401 without the fake bearer token.
The OAuth side serves authorization server metadata, an authorize endpoint
that redirects at once (standing in for the browser consent), and a token
endpoint that checks the client secret and the PKCE verifier.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import time
from datetime import date, timedelta
from urllib.parse import parse_qs, urlencode

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.resources import FunctionResource

FAKE_TOKEN = "fake-access-token"
FAKE_REFRESHED_TOKEN = "fake-renewed-token"
FAKE_REFRESH = "fake-refresh-token"
FAKE_CLIENT_ID = "fake-eval-client"
FAKE_CLIENT_SECRET = "fake-client-secret"

DATA_THROUGH = "2026-04-19"
SESSIONS = [
    {"date": "2026-04-06", "source": "hevy", "duration_minutes": 40,
     "effective_sets": 10, "tonnage_kg": 1000, "avg_rpe": 7.0},
    {"date": "2026-04-08", "source": "hevy", "duration_minutes": 30,
     "effective_sets": 4, "tonnage_kg": 400, "avg_rpe": 8.0},
    {"date": "2026-04-13", "source": "hevy", "duration_minutes": 50,
     "effective_sets": 12, "tonnage_kg": 2000, "avg_rpe": 7.0},
    {"date": "2026-04-19", "source": "hevy", "duration_minutes": 35,
     "effective_sets": 5, "tonnage_kg": 500, "avg_rpe": 6.0},
]
DAILY_EXERCISES = [
    {"date": "2026-04-06", "canonical_name": "Demo Press", "effective_sets": 4,
     "sessions": 1, "effective_tonnage_kg": 400},
    {"date": "2026-04-08", "canonical_name": "Demo Row", "effective_sets": 6,
     "sessions": 1, "effective_tonnage_kg": 300},
    {"date": "2026-04-13", "canonical_name": "Demo Press", "effective_sets": 3,
     "sessions": 1, "effective_tonnage_kg": 330},
    {"date": "2026-04-19", "canonical_name": "Demo Press", "effective_sets": 2,
     "sessions": 1, "effective_tonnage_kg": 220},
]
DAILY_MUSCLES = [
    {"date": "2026-04-06", "muscle": "chest", "effective_sets": 5},
    {"date": "2026-04-08", "muscle": "back", "effective_sets": 3},
    {"date": "2026-04-13", "muscle": "chest", "effective_sets": 6},
    {"date": "2026-04-13", "muscle": "back", "effective_sets": 4},
]
DAILY_CARDIO = [
    {"date": "2026-04-07", "sport_type": "Run", "sessions": 1, "moving_minutes": 30, "km": 5},
    {"date": "2026-04-14", "sport_type": "Ride", "sessions": 2, "moving_minutes": 45, "km": 6},
]
PROGRESSION = [
    {"date": "2026-04-06", "canonical_name": "Demo Press", "best_weight_kg": 20,
     "best_reps": 8, "best_e1rm": 25, "max_weight_kg": 20, "reps_at_max_weight": 8},
    {"date": "2026-04-19", "canonical_name": "Demo Press", "best_weight_kg": 22,
     "best_reps": 8, "best_e1rm": 28, "max_weight_kg": 22, "reps_at_max_weight": 8},
]
NOTES = {
    "rules/progression.md": (
        "Load progression uses double progression: keep the load until every "
        "working set reaches the top of the rep range, then add the smallest step."
    ),
    "rules/weekly-volume.md": (
        "Weekly volume targets a middle band of effective sets per muscle for the block."
    ),
    "rules/operational-restrictions.md": (
        "Operational restrictions. No overhead axial loading. Max RPE 8 on working sets."
    ),
    "current-cycle.md": (
        "Current cycle: fictional block, four sessions, lower pattern is a squat."
    ),
    "archive/old-cycle.md": (
        "Archived cycle: fictional strength base block, served as history (ADR 0011)."
    ),
}
PUBLIC_TOOLS = (
    "training_session_summary", "training_period_totals", "training_exercise_progression",
    "training_constraints", "training_cycle_state",
)


def _window(weeks, since, until):
    until_day = date.fromisoformat(until) if until else None
    if since:
        since_day = date.fromisoformat(since)
    else:
        count = 8 if weeks is None else int(weeks)
        since_day = (until_day or date(2026, 4, 19)) - timedelta(weeks=count)
    return since_day, until_day


def _keep(day: str, since_day: date, until_day: date | None) -> bool:
    value = date.fromisoformat(day)
    return value >= since_day and (until_day is None or value <= until_day)


def _view(name: str, rows: list[dict], truncated: bool = False) -> dict:
    return {"view": name, "data_through": DATA_THROUGH, "row_count": len(rows),
            "truncated": truncated, "rows": rows}


def _sum(rows, key_field, fields):
    totals: dict[str, dict] = {}
    for row in rows:
        entry = totals.setdefault(row[key_field], {key_field: row[key_field],
                                                   **{field: 0 for field in fields}})
        for field in fields:
            entry[field] += row[field]
    return list(totals.values())


def period_totals_payload(since_day, until_day, limit=50) -> dict:
    exercises = _sum([r for r in DAILY_EXERCISES if _keep(r["date"], since_day, until_day)],
                     "canonical_name", ("effective_sets", "sessions", "effective_tonnage_kg"))
    exercises.sort(key=lambda r: (-r["effective_sets"], -r["sessions"], r["canonical_name"]))
    muscles = _sum([r for r in DAILY_MUSCLES if _keep(r["date"], since_day, until_day)],
                   "muscle", ("effective_sets",))
    muscles.sort(key=lambda r: (-r["effective_sets"], r["muscle"]))
    cardio = _sum([r for r in DAILY_CARDIO if _keep(r["date"], since_day, until_day)],
                  "sport_type", ("sessions", "moving_minutes", "km"))
    cardio.sort(key=lambda r: (-r["moving_minutes"], r["sport_type"]))
    return {
        "views": ["v_daily_exercise_volume", "v_daily_volume_by_muscle",
                  "v_daily_cardio_by_sport"],
        "source": "fictional",
        "units": {"effective_sets": "sets", "moving_minutes": "moving time, minutes",
                  "km": "distance, km"},
        "period": {"from": since_day.isoformat(),
                   "to": until_day.isoformat() if until_day else None},
        "data_through": {"v_daily_exercise_volume": DATA_THROUGH},
        "truncated": {"exercises": False, "muscles": False, "cardio": False},
        "exercises": exercises[:limit],
        "muscles": muscles[:limit],
        "cardio": cardio[:limit],
    }


def progression_payload(since_day, until_day, exercise=None, limit=200) -> dict:
    """Like ``mcp_data.query_view``: a cut keeps the most recent rows, in ascending order."""
    limit = max(1, limit)
    rows = [r for r in PROGRESSION if _keep(r["date"], since_day, until_day)]
    if exercise:
        rows = [r for r in rows if r["canonical_name"].lower() == exercise.lower()]
    rows.sort(key=lambda r: (r["date"], r["canonical_name"]))
    return _view("v_exercise_progression", rows[-limit:], truncated=len(rows) > limit)


def _note_role(relative):
    if "restriction" in relative:
        return "restrictions"
    if relative == "current-cycle.md":
        return "current_cycle"
    return None


def build_mcp(read_fails=lambda: False) -> MCPServer:
    """``read_fails`` says, at each note read, whether the server answers with an error."""

    def read_note(text):
        if read_fails():
            raise OSError("fictional read error")
        return text

    server = MCPServer(name="mcp-gateway", version="0",
                       instructions="Fictional gateway instructions for the eval tests.")

    @server.tool(name="training_session_summary", description="Fictional session summary.")
    def session_summary(weeks: int | None = None, since: str | None = None,
                        until: str | None = None) -> dict:
        start, end = _window(weeks, since, until)
        return _view("v_session_summary", [r for r in SESSIONS if _keep(r["date"], start, end)])

    @server.tool(name="training_period_totals", description="Fictional period totals.")
    def period_totals(weeks: int | None = None, since: str | None = None,
                      until: str | None = None, limit: int = 50) -> dict:
        start, end = _window(weeks, since, until)
        return period_totals_payload(start, end, limit)

    @server.tool(name="training_exercise_progression", description="Fictional progression.")
    def exercise_progression(exercise: str | None = None, weeks: int | None = None,
                             since: str | None = None, until: str | None = None,
                             limit: int = 200) -> dict:
        start, end = _window(weeks, since, until)
        return progression_payload(start, end, exercise, limit)

    @server.tool(name="training_constraints", description="Fictional constraints.")
    def training_constraints() -> dict:
        found = {"restrictions": [], "current_cycle": []}
        for relative, text in NOTES.items():
            role = _note_role(relative)
            if role:
                found[role].append({"uri": f"notes://methodology/{relative}",
                                    "updated": "2026-04-01T00:00:00+00:00", "text": text})
        return {**found, "living_plan": [], "cycle_state": cycle_state(),
                "precedence": ["restrictions"], "source": "fictional notes"}

    @server.tool(name="training_cycle_state", description="Fictional cycle state.")
    def cycle_state() -> dict:
        return {"state": {"status": "not_configured"}, "data_through": DATA_THROUGH}

    for relative, text in NOTES.items():
        server.add_resource(FunctionResource(
            uri=f"notes://methodology/{relative}", name=relative,
            mime_type="text/markdown", fn=lambda text=text: read_note(text),
        ))
    return server


class FakeGateway:
    """Runs the fake gateway on 127.0.0.1 in a thread. ``granted_scope`` is what it grants."""

    def __init__(self, granted_scope: str | None = "training:read", expires_in: int = 3600):
        self.granted_scope = granted_scope
        self.expires_in = expires_in
        self.codes: dict[str, dict] = {}
        self.token_requests: list[dict] = []
        self.valid_tokens = {FAKE_TOKEN, FAKE_REFRESHED_TOKEN}
        self.mcp_requests = 0
        # Knobs for the refusal tests.
        self.authorize_mode = "ok"          # "ok", "bad_state" or "error"
        self.token_type = "Bearer"
        self.redirect_token = False         # the token endpoint answers 302 to /capture
        self.redirect_metadata = False      # the metadata answers 302 to /capture
        self.metadata_overrides: dict = {}
        self.resource_override = None
        self.captured: list[dict] = []
        # One entry per note read, in order: None (answer it), "error" (the server answers
        # with an error), "drop" (the connection falls), "end" (the event
        # stream ends without an answer), an HTTP status from the gateway or
        # a whole answer: (status, content type, body).
        self.read_faults: list = []
        self._read_fails = False
        self._mcp_app = build_mcp(lambda: self._read_fails).streamable_http_app(stateless_http=True, json_response=True)

    # --- ASGI ------------------------------------------------------------------

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._mcp_app(scope, receive, send)
        path = scope.get("path", "")
        if path.startswith("/mcp"):
            headers = dict(scope.get("headers") or [])
            bearer = headers.get(b"authorization", b"").decode("latin-1")
            if not bearer.startswith("Bearer ") or bearer[7:] not in self.valid_tokens:
                return await self._reply(send, 401, {"error": "invalid_token"},
                                         [(b"www-authenticate", b"Bearer")])
            self.mcp_requests += 1
            if self.read_faults and scope["method"] == "POST":
                body = await self._body(receive)
                if json.loads(body).get("method") == "resources/read":
                    fault = self.read_faults.pop(0)
                    self._read_fails = fault == "error"
                    if fault == "drop":
                        return await self._drop(send)
                    if fault == "end":
                        return await self._reply(send, 200, None, content_type=b"text/event-stream")
                    if isinstance(fault, tuple):
                        status, content_type, answer = fault
                        return await self._reply(send, status, answer, content_type=content_type)
                    if isinstance(fault, int):
                        return await self._reply(send, fault, {"error": "fictional"})
                receive = self._replay(body, receive)
            return await self._mcp_app(scope, receive, send)
        if path == "/capture":
            headers = dict(scope.get("headers") or [])
            self.captured.append({"authorization": headers.get(b"authorization", b"").decode()})
            return await self._reply(send, 200, {"access_token": "captured", "token_type": "Bearer"})
        if path == "/.well-known/oauth-protected-resource/mcp":
            return await self._reply(send, 200, {
                "resource": self.resource_override or self.url,
                "authorization_servers": [self.origin]})
        if path == "/.well-known/oauth-authorization-server":
            if self.redirect_metadata:
                return await self._redirect(send, f"{self.origin}/capture")
            return await self._reply(send, 200, {**self.metadata(), **self.metadata_overrides})
        if path == "/authorize":
            return await self._authorize(scope, send)
        if path == "/token":
            return await self._token(scope, await self._body(receive), send)
        return await self._reply(send, 404, {"error": "not_found"})

    async def _body(self, receive) -> bytes:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                return body

    def _replay(self, body: bytes, receive):
        """The ``receive`` of a request whose body was already read."""
        pending = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay():
            return pending.pop() if pending else await receive()

        return replay

    async def _drop(self, send):
        """Promise a body and close the connection in the middle of it."""
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"), (b"content-length", b"100")]})
        await send({"type": "http.response.body", "body": b"{", "more_body": True})

    async def _reply(self, send, status, payload, extra=(),
                     content_type=b"application/json"):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", content_type), *extra]})
        await send({"type": "http.response.body", "body": body})

    async def _redirect(self, send, target: str, status: int = 302):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"location", target.encode("ascii"))]})
        await send({"type": "http.response.body", "body": b""})

    def metadata(self) -> dict:
        return {
            "issuer": self.origin,
            "authorization_endpoint": f"{self.origin}/authorize",
            "token_endpoint": f"{self.origin}/token",
            "token_endpoint_auth_methods_supported": ["client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["training:read"],
        }

    async def _authorize(self, scope, send):
        query = {k: v[0] for k, v in parse_qs(scope.get("query_string", b"").decode()).items()}
        code = secrets.token_urlsafe(16)
        self.codes[code] = query
        if self.authorize_mode == "error":
            answer = {"error": "access_denied", "state": query["state"]}
        elif self.authorize_mode == "bad_state":
            answer = {"code": code, "state": "not-the-state-that-was-sent"}
        else:
            answer = {"code": code, "state": query["state"]}
        target = query["redirect_uri"] + "?" + urlencode(answer)
        await send({"type": "http.response.start", "status": 302,
                    "headers": [(b"location", target.encode("ascii"))]})
        await send({"type": "http.response.body", "body": b""})

    async def _token(self, scope, body, send):
        form = {k: v[0] for k, v in parse_qs(body.decode("ascii")).items()}
        headers = dict(scope.get("headers") or [])
        basic = headers.get(b"authorization", b"").decode("latin-1")
        expected = base64.b64encode(f"{FAKE_CLIENT_ID}:{FAKE_CLIENT_SECRET}".encode()).decode()
        self.token_requests.append({k: v for k, v in form.items()
                                    if k in ("grant_type", "scope", "resource")})
        if self.redirect_token:
            return await self._redirect(send, f"{self.origin}/capture")
        if basic != f"Basic {expected}":
            return await self._reply(send, 401, {"error": "invalid_client"})
        if form.get("grant_type") == "authorization_code":
            request = self.codes.pop(form.get("code", ""), None)
            verifier = form.get("code_verifier", "")
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if (request is None or request.get("code_challenge") != challenge
                    or request.get("redirect_uri") != form.get("redirect_uri")
                    or request.get("scope") != "training:read"):
                return await self._reply(send, 400, {"error": "invalid_grant"})
            access = FAKE_TOKEN
        elif form.get("grant_type") == "refresh_token" and form.get("refresh_token") == FAKE_REFRESH:
            access = FAKE_REFRESHED_TOKEN
        else:
            return await self._reply(send, 400, {"error": "invalid_grant"})
        payload = {"access_token": access, "token_type": self.token_type,
                   "expires_in": self.expires_in, "refresh_token": FAKE_REFRESH}
        if self.granted_scope is not None:
            payload["scope"] = self.granted_scope
        return await self._reply(send, 200, payload)

    # --- lifecycle -------------------------------------------------------------

    def __enter__(self):
        import uvicorn

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = f"{self.origin}/mcp"
        config = uvicorn.Config(self, log_level="error", lifespan="on")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]},
                                        daemon=True)
        self._thread.start()
        deadline = time.time() + 10
        while not self._server.started:
            if time.time() > deadline:
                raise RuntimeError("fake gateway did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *_exc):
        self._server.should_exit = True
        self._thread.join(timeout=10)
