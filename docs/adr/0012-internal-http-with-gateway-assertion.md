---
description: "`treino mcp --http` serves stateless Streamable HTTP on an internal port for the gateway only; every request needs the gateway's signed HMAC assertion with `aud` training and `training:read`."
---

# 0012. Internal HTTP transport with the gateway's signed identity

Status: accepted. Extends [0006](0006-read-only-mcp-server.md) §7 (never trust the internal network). The gateway proposal called this ADR 0011; that number went to the vault decision. The assertion format is the gateway's (mcp-gateway ADR 005, scopes in ADR 002); this ADR records how the training server checks it.

## Context

The phone reaches the training data only through the MCP gateway, a separate service on the same host. The gateway needs an HTTP endpoint on an internal network. The training server must not trust a caller for being on that network, and the spec forbids passing the client's OAuth token through. The stdio path (SSH tunnel, live eval, Claude Desktop) must stay exactly as it is.

## Decision

1. **Transport.** `treino mcp` stays stdio. `treino mcp --http` serves Streamable HTTP through the pinned SDK's `streamable_http_app`, with `stateless_http=True` and `json_response=True`, at `/mcp`. Bind address and port come from `TREINO_MCP_HTTP_HOST` (default `127.0.0.1`) and `TREINO_MCP_HTTP_PORT` (default `8000`). One uvicorn worker, no access log.
2. **DNS rebinding protection stays on.** `TransportSecuritySettings` is always passed explicitly, with `allowed_hosts` from `TREINO_MCP_ALLOWED_HOSTS` (comma-separated; default `127.0.0.1:<port>,localhost:<port>`) and no allowed origin. An empty list refuses to start.
3. **Key.** `TREINO_GATEWAY_HMAC_KEY` is base64url (padding optional) of at least 32 random bytes; `TREINO_GATEWAY_HMAC_KEY_PREVIOUS` is optional during a rotation. Without a valid current key, `--http` refuses to start and prints a fixed message that never contains the value.
4. **Assertion.** Header `X-Gateway-Assertion: base64url(payload).base64url(HMAC-SHA256(key, payload))`, no padding. The HMAC covers the exact decoded payload bytes, so the verifier accepts any key order; the gateway serializes compact JSON with sorted keys. Payload fields: `v` = 1, `iss` = `mcp-gateway`, `aud` (default `training`, `TREINO_MCP_AUDIENCE`), `sub`, `scopes`, `iat`, `exp`, `jti`, `method`, and `name` for `tools/call` and `prompts/get` (`params.name`) and `resources/read` (`params.uri`); other methods carry no `name`. Any JSON-RPC method passes when the assertion matches the body, including the gateway's `server/discover` at start (with `sub` `mcp-gateway`). `X-Request-Id` from the gateway is accepted and not used.
5. **Check order** (`mcp_identity.py`, stdlib only), after refusing any HTTP method but POST (405), bodies over 4 MiB (413) and anything but one JSON-RPC message (400):
   1. no header: `identity.missing` (401);
   2. no key matches in constant time, undecodable, or wrong `v`/`iss`: `identity.bad_signature` (401);
   3. other `aud`: `identity.wrong_audience` (401);
   4. `exp − iat > 60`, `exp ≤ iat`, `now > exp + 30` or `iat > now + 30`: `identity.expired` (401);
   5. `method`/`name` differ from the body, or from `Mcp-Method`/`Mcp-Name` when present (`Mcp-Name` decoded from the SDK's `=?base64?…?=` form): `identity.wrong_call` (401);
   6. `jti` already seen inside its window (in-memory cache): `identity.replayed` (401);
   7. no `training:read` in `scopes`: `identity.insufficient_scope` (403).
   The response body is `{"error": "<code>"}`. The last three codes are additions to the four of gateway ADR 005, which does not cover a call mismatch, a replay or the 403. Neither the assertion, the body nor the arguments are logged.
6. **`training:write` stays reserved.** No write tool exists.
   - Note, 2026-12-23: superseded by [0013](0013-agent-writes-notes-in-its-own-folder.md), which adds two note tools behind `training:write`, and by [0014](0014-agent-sends-approved-routines-to-hevy.md), which adds the Hevy routine tools behind `training:hevy:read` and `training:hevy:write`.

**Test vector** (fictional key, also in `tests/test_mcp_http.py`): key = ASCII `fictional-test-key-for-adr-0012!` (env value `ZmljdGlvbmFsLXRlc3Qta2V5LWZvci1hZHItMDAxMiE`); payload bytes `{"v":1,"iss":"mcp-gateway","aud":"training","sub":"example-client","scopes":["training:read"],"iat":1800000000,"exp":1800000060,"jti":"example-jti-1","method":"tools/list"}`; signature part `1YjTd0AF3zyWehFI2dcxdNXW41XfWIgkSkWEv6HRcH0`. The same fields with sorted keys, as the gateway serializes them: payload bytes `{"aud":"training","exp":1800000060,"iat":1800000000,"iss":"mcp-gateway","jti":"example-jti-1","method":"tools/list","scopes":["training:read"],"sub":"example-client","v":1}`; signature part `JhwrALVdcf5cO3h7kuEolZNiF1_SGKO8rdsTQtpon-k`.

## Alternatives considered

- **Check identity with the SDK's `token_verifier`.** It speaks OAuth bearer tokens and resource metadata, not this header, and would pull the client-token model into the backend.
- **Trust the internal network.** Rejected by ADR 0006.
- **A shared cache for `jti`.** Not needed with one worker; a second worker would need one.

## Consequences

- The gateway (its stage 3) must sign with the same byte rule and field names; the test vector proves it.
- A bad `Host` without an assertion gets 401, not 421: the identity middleware runs before the SDK. With a valid assertion, a bad `Host` still gets 421.
- A healthcheck needs no open route: a POST to `/mcp` without the header must answer 401.
- Deploy needs the `[mcp]` extra, no host port, the key in the environment of both containers, and `TREINO_MCP_HTTP_HOST=0.0.0.0` inside the container.
