"""OAuth for the eval's own gateway client (ADR 0008, amendment 1).

Authorization code with PKCE (S256) and a client secret, with a loopback
redirect ``http://127.0.0.1:<port>/callback``. The eval asks for
``training:read`` only and refuses a token that carries any other scope.

- Client id and secret: ``TREINO_EVAL_CLIENT_ID`` and ``TREINO_EVAL_CLIENT_SECRET``,
  or a JSON file (``TREINO_EVAL_CLIENT_FILE``, default ``gateway-client.json`` in
  ``TREINO_EVAL_OUT``) with ``client_id`` and ``client_secret``.
- Authorization server metadata: ``TREINO_EVAL_OAUTH_METADATA_URL``, or discovery
  from the gateway URL (RFC 9728, then RFC 8414).
- Token: ``gateway-token.json`` in ``TREINO_EVAL_OUT``, outside any git checkout,
  mode 600 where the OS supports it.

Only the standard library. Errors are fixed messages: no token, secret, code,
response body or URL goes into a message, a log or a trace.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .gateway import check_url, gateway_url
from .privacy import inside_git_worktree, require_live_out, write_private_file

SCOPE = "training:read"
TOKEN_FILE = "gateway-token.json"
CLIENT_FILE = "gateway-client.json"
CLIENT_ID_VAR = "TREINO_EVAL_CLIENT_ID"
CLIENT_SECRET_VAR = "TREINO_EVAL_CLIENT_SECRET"
CLIENT_FILE_VAR = "TREINO_EVAL_CLIENT_FILE"
METADATA_VAR = "TREINO_EVAL_OAUTH_METADATA_URL"
PORT_VAR = "TREINO_EVAL_LOGIN_PORT"
CALLBACK_PATH = "/callback"
# Refresh when less than this is left, so one headless turn does not outlive the token.
REFRESH_MARGIN = 600
HTTP_TIMEOUT = 30

LOGIN_AGAIN = "The gateway login is missing or expired. Run python -m eval login again."
SCOPE_REFUSED = (
    "The gateway granted a scope other than training:read. The eval refuses the token; "
    "the eval client must allow training:read only."
)
TOKEN_FAILED = "The gateway token request failed."
METADATA_FAILED = (
    "The gateway OAuth metadata could not be read. Set TREINO_EVAL_OAUTH_METADATA_URL."
)
NO_CLIENT = (
    "The eval client id and secret are missing. Set TREINO_EVAL_CLIENT_ID and "
    "TREINO_EVAL_CLIENT_SECRET, or put them in TREINO_EVAL_CLIENT_FILE."
)
CALLBACK_FAILED = "The login did not come back with a valid code."
ISSUER_MISMATCH = (
    "The OAuth metadata names another issuer or another resource than the one it was "
    "fetched for. The eval refuses it."
)
NO_S256 = "The authorization server does not support PKCE with S256. The eval refuses it."


class OAuthError(SystemExit):
    """A fixed message. It never carries a token, a secret or a response body."""


# --- files -------------------------------------------------------------------------


def _outside_git(path: Path, name: str) -> Path:
    if inside_git_worktree(path):
        raise OAuthError(f"{name} must be outside any git repository")
    return path


def token_path() -> Path:
    return _outside_git(require_live_out() / TOKEN_FILE, "the token file")


def client_credentials() -> tuple[str, str]:
    """Client id and secret from the environment, else from the client file."""
    client_id = os.environ.get(CLIENT_ID_VAR, "").strip()
    secret = os.environ.get(CLIENT_SECRET_VAR, "").strip()
    if client_id and secret:
        return client_id, secret
    raw = os.environ.get(CLIENT_FILE_VAR, "").strip()
    path = Path(raw) if raw else require_live_out() / CLIENT_FILE
    _outside_git(path, CLIENT_FILE_VAR)
    if not path.is_file():
        raise OAuthError(NO_CLIENT)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise OAuthError(NO_CLIENT) from None
    if not isinstance(payload, dict):
        raise OAuthError(NO_CLIENT)
    client_id = client_id or str(payload.get("client_id") or "").strip()
    secret = secret or str(payload.get("client_secret") or "").strip()
    if not client_id or not secret:
        raise OAuthError(NO_CLIENT)
    return client_id, secret


def _load_token() -> dict | None:
    path = token_path()
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _save_token(payload: dict) -> None:
    write_private_file(token_path(), json.dumps(payload, sort_keys=True) + "\n")


# --- HTTP --------------------------------------------------------------------------


class _NoRedirect(HTTPRedirectHandler):
    """Every OAuth call refuses a redirect.

    urllib follows 301/302/303 on a POST and copies the headers, Basic
    authentication included, to the new location; an https metadata URL could
    also be sent on to http. A 3xx answer is an error instead.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ARG002
        return None


_OPENER = build_opener(_NoRedirect)


def _open(request: Request):
    return _OPENER.open(request, timeout=HTTP_TIMEOUT)


def _get_json(url: str) -> dict | None:
    try:
        with _open(Request(url, headers={"Accept": "application/json"})) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _post_form(url: str, fields: dict, client_id: str, secret: str, method: str) -> dict:
    """POST to the token endpoint. ``basic`` or ``post`` client authentication."""
    body = dict(fields)
    headers = {"Accept": "application/json",
               "Content-Type": "application/x-www-form-urlencoded"}
    if method == "post":
        body["client_id"] = client_id
        body["client_secret"] = secret
    else:
        pair = f"{_form(client_id)}:{_form(secret)}".encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode("ascii")
        body["client_id"] = client_id
    data = urlencode(body).encode("ascii")
    try:
        with _open(Request(url, data=data, headers=headers, method="POST")) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, OSError, ValueError):
        raise OAuthError(TOKEN_FAILED) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise OAuthError(TOKEN_FAILED)
    token_type = str(payload.get("token_type") or "bearer").lower()
    if token_type != "bearer":
        raise OAuthError(TOKEN_FAILED)
    return payload


def _form(value: str) -> str:
    """RFC 6749 2.3.1: the id and secret are form-encoded inside Basic."""
    return urlencode({"v": value})[2:]


# --- metadata ----------------------------------------------------------------------


def _well_known(url: str, suffix: str) -> list[tuple[str, str]]:
    """RFC 8414 / 9728: the well-known path goes before the resource path.

    Each candidate comes with the identifier its document must name: the
    issuer (RFC 8414 3.3) or the resource (RFC 9728 3.3).
    """
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    path = parts.path.rstrip("/")
    found = [(f"{origin}/.well-known/{suffix}{path}", origin + path)] if path else []
    found.append((f"{origin}/.well-known/{suffix}", origin))
    return found


def _same(left, right: str) -> bool:
    return isinstance(left, str) and left.rstrip("/") == right.rstrip("/")


def _authorization_servers() -> list[str]:
    """``authorization_servers`` of the gateway, whose ``resource`` must be the gateway URL."""
    url = gateway_url()
    for candidate, _identifier in _well_known(url, "oauth-protected-resource"):
        resource = _get_json(candidate)
        if resource is None:
            continue
        if not _same(resource.get("resource"), url):
            raise OAuthError(ISSUER_MISMATCH)
        servers = resource.get("authorization_servers")
        if isinstance(servers, list) and servers:
            return [str(item) for item in servers if isinstance(item, str)]
    return []


def metadata() -> dict:
    """Authorization server metadata, with https endpoints (loopback only in tests)."""
    explicit = os.environ.get(METADATA_VAR, "").strip()
    payload = None
    if explicit:
        payload = _get_json(check_url(explicit, METADATA_VAR))
        # The owner gives this URL; the document must still name an https issuer.
        if payload is not None:
            issuer = payload.get("issuer")
            if not isinstance(issuer, str) or not issuer:
                raise OAuthError(ISSUER_MISMATCH)
            check_url(issuer, "the OAuth issuer")
    else:
        for issuer in _authorization_servers()[:1] or [gateway_url()]:
            check_url(issuer, "the authorization server")
            for suffix in ("oauth-authorization-server", "openid-configuration"):
                for candidate, expected in _well_known(issuer, suffix):
                    payload = _get_json(candidate)
                    if payload and payload.get("token_endpoint"):
                        if not _same(payload.get("issuer"), expected):
                            raise OAuthError(ISSUER_MISMATCH)
                        break
                    payload = None
                if payload:
                    break
    if not payload:
        raise OAuthError(METADATA_FAILED)
    for key in ("authorization_endpoint", "token_endpoint"):
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            raise OAuthError(METADATA_FAILED)
        check_url(value, "the OAuth " + key.replace("_", " "))
    methods = payload.get("code_challenge_methods_supported")
    if methods is not None and (not isinstance(methods, list) or "S256" not in methods):
        raise OAuthError(NO_S256)
    return payload


def _auth_method(meta: dict) -> str:
    supported = meta.get("token_endpoint_auth_methods_supported")
    if isinstance(supported, list) and "client_secret_basic" not in supported \
            and "client_secret_post" in supported:
        return "post"
    return "basic"


# --- scope -------------------------------------------------------------------------


def granted_scope(payload: dict) -> str:
    """The scope the server granted, or the requested one when the field is absent."""
    raw = payload.get("scope")
    if raw is None:
        return SCOPE
    if isinstance(raw, list):
        raw = " ".join(str(item) for item in raw)
    return str(raw)


def require_read_only(scope: str) -> None:
    if set(scope.split()) != {SCOPE}:
        raise OAuthError(SCOPE_REFUSED)


def _stored(payload: dict, previous: dict | None = None) -> dict:
    scope = granted_scope(payload)
    require_read_only(scope)
    stored = {"access_token": payload["access_token"], "scope": scope}
    refresh = payload.get("refresh_token") or (previous or {}).get("refresh_token")
    if isinstance(refresh, str) and refresh:
        stored["refresh_token"] = refresh
    expires_in = payload.get("expires_in")
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool):
        stored["expires_at"] = int(time.time() + float(expires_in))
    return stored


# --- login -------------------------------------------------------------------------


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class _Callback(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        parts = urlsplit(self.path)
        if parts.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        query = {key: values[0] for key, values in parse_qs(parts.query).items() if values}
        self.server.result = query
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Login received. You can close this tab.\n")
        self.server.done.set()

    def log_message(self, *_args):  # the callback query carries the code: never log it
        return


def _port() -> int:
    raw = os.environ.get(PORT_VAR, "").strip()
    try:
        return int(raw) if raw else 0
    except ValueError:
        raise OAuthError(f"{PORT_VAR} must be a port number") from None


def login(open_browser=webbrowser.open, timeout: float = 300.0) -> dict:
    """Run the browser login and store the token. Returns only the granted scope."""
    token_path()  # refuse a token file inside git before anything else
    client_id, secret = client_credentials()
    meta = metadata()
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(32)
    server = HTTPServer(("127.0.0.1", _port()), _Callback)
    server.result = None
    server.done = threading.Event()
    redirect = f"http://127.0.0.1:{server.server_address[1]}{CALLBACK_PATH}"
    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": gateway_url(),
    })
    endpoint = meta["authorization_endpoint"]
    url = endpoint + ("&" if "?" in endpoint else "?") + query
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        print("Open this URL to log in to the gateway (training:read only):",
              file=sys.stderr)
        print(url, file=sys.stderr)
        try:
            open_browser(url)
        except Exception:  # noqa: BLE001 - the printed URL is the fallback
            pass
        if not server.done.wait(timeout):
            raise OAuthError(CALLBACK_FAILED)
    finally:
        server.shutdown()
        server.server_close()
    result = server.result or {}
    returned = str(result.get("state") or "")
    code = str(result.get("code") or "")
    if result.get("error") or not code or not hmac.compare_digest(returned, state):
        raise OAuthError(CALLBACK_FAILED)
    payload = _post_form(meta["token_endpoint"], {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect,
        "code_verifier": verifier,
        "resource": gateway_url(),
    }, client_id, secret, _auth_method(meta))
    stored = _stored(payload)
    _save_token(stored)
    return {"scope": stored["scope"]}


# --- use ---------------------------------------------------------------------------


def refresh(stored: dict) -> dict:
    refresh_token = stored.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise OAuthError(LOGIN_AGAIN)
    client_id, secret = client_credentials()
    meta = metadata()
    try:
        payload = _post_form(meta["token_endpoint"], {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": SCOPE,
            "resource": gateway_url(),
        }, client_id, secret, _auth_method(meta))
    except OAuthError as error:
        if str(error) == TOKEN_FAILED:
            raise OAuthError(LOGIN_AGAIN) from None
        raise
    renewed = _stored(payload, stored)
    _save_token(renewed)
    return renewed


def access_token(margin: float = REFRESH_MARGIN) -> str:
    """A valid access token with ``training:read`` only, refreshed when it is close to expiry."""
    stored = _load_token()
    if not stored or not isinstance(stored.get("access_token"), str):
        raise OAuthError(LOGIN_AGAIN)
    require_read_only(str(stored.get("scope") or ""))
    expires_at = stored.get("expires_at")
    if isinstance(expires_at, (int, float)) and time.time() >= float(expires_at) - margin:
        stored = refresh(stored)
    return stored["access_token"]
