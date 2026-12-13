"""Asserção de identidade do gateway para o transporte HTTP interno (ADR 0012).

Só stdlib. Formato do ADR 005 do gateway: o cabeçalho `X-Gateway-Assertion` traz
`base64url(payload).base64url(HMAC-SHA256(chave, payload))`, sem padding. A assinatura
cobre os bytes exatos do payload decodificado (nunca o JSON reserializado).

Ordem da verificação: assinatura antes de interpretar o JSON, depois `v` e `iss`,
`aud`, validade, método e nome contra o pedido, `jti` (replay) e, por último, o
escopo de leitura. Uma chamada a uma ferramenta do mapa TOOL_SCOPES também precisa do
escopo dela: `training:write` para as notas do agente (ADR 0013), `training:hevy:read`
para as leituras do Hevy e `training:hevy:write` para o envio de rotina (ADR 0014). A
asserção verificada fica no escopo ASGI para o servidor
conferir o escopo de novo e registrar `sub` e `jti`. Cada falha vira um código fixo; a asserção, o corpo e os argumentos nunca
vão para o log nem para a resposta.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import threading
import time

HEADER = "x-gateway-assertion"
VERSION = 1
ISSUER = "mcp-gateway"
DEFAULT_AUDIENCE = "training"
REQUIRED_SCOPE = "training:read"
WRITE_SCOPE = "training:write"
HEVY_READ_SCOPE = "training:hevy:read"
HEVY_WRITE_SCOPE = "training:hevy:write"
# Ferramenta -> escopo exigido além de `training:read`. Mesmos nomes de mcp_agent_notes e
# mcp_hevy; repetidos aqui para este módulo seguir só stdlib (um teste confere).
TOOL_SCOPES = {
    "write_agent_note": WRITE_SCOPE,
    "append_agent_note": WRITE_SCOPE,
    "hevy_list_routines": HEVY_READ_SCOPE,
    "hevy_get_routine": HEVY_READ_SCOPE,
    "hevy_find_exercise_templates": HEVY_READ_SCOPE,
    "hevy_preview_routine": HEVY_READ_SCOPE,
    "hevy_save_routine": HEVY_WRITE_SCOPE,
}
ASSERTION_SCOPE_KEY = "treino.gateway_assertion"
MAX_LIFETIME = 60  # segundos entre iat e exp
CLOCK_SKEW = 30  # segundos de tolerância de relógio
MIN_KEY_BYTES = 32
MAX_BODY_BYTES = 4 * 1024 * 1024  # mesmo limite padrão do SDK

KEY_VAR = "TREINO_GATEWAY_HMAC_KEY"
PREVIOUS_KEY_VAR = "TREINO_GATEWAY_HMAC_KEY_PREVIOUS"
AUDIENCE_VAR = "TREINO_MCP_AUDIENCE"

# código -> status HTTP. Os quatro primeiros vêm do ADR 005 do gateway; os outros
# três são acréscimos do ADR 0012 para casos que aquela lista não cobre.
CODES = {
    "identity.missing": 401,
    "identity.expired": 401,
    "identity.bad_signature": 401,
    "identity.wrong_audience": 401,
    "identity.wrong_call": 401,
    "identity.replayed": 401,
    "identity.insufficient_scope": 403,
}
# Métodos JSON-RPC cujo pedido nomeia um alvo, e o campo de params que o nomeia.
NAMED_METHODS = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}


class IdentityError(Exception):
    """Falha de identidade com código fixo; a mensagem é só o código."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code
        self.status = CODES[code]


class KeyConfigError(ValueError):
    """Chave HMAC ausente ou inválida. A mensagem nunca traz o valor."""


def _b64decode(text):
    if isinstance(text, str):
        text = text.encode("ascii")
    return base64.urlsafe_b64decode(text + b"=" * (-len(text) % 4))


def b64encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode_key(value, var):
    """Chave em base64url (com ou sem padding), com pelo menos 32 bytes decodificados."""
    value = (value or "").strip()
    if not value:
        raise KeyConfigError(f"{var} is not set")
    try:
        key = _b64decode(value)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise KeyConfigError(f"{var} is not valid base64url") from None
    if len(key) < MIN_KEY_BYTES:
        raise KeyConfigError(f"{var} must decode to at least {MIN_KEY_BYTES} bytes")
    return key


def keys_from_env(environ=None):
    """Chave atual e, durante uma rotação, a anterior. Levanta KeyConfigError sem a atual."""
    environ = os.environ if environ is None else environ
    keys = [decode_key(environ.get(KEY_VAR), KEY_VAR)]
    if (environ.get(PREVIOUS_KEY_VAR) or "").strip():
        keys.append(decode_key(environ.get(PREVIOUS_KEY_VAR), PREVIOUS_KEY_VAR))
    return keys


def sign(key, payload_bytes):
    """Monta o cabeçalho para os bytes do payload. Usado pelos testes e pelo vetor do ADR."""
    signature = hmac.new(key, payload_bytes, hashlib.sha256).digest()
    return f"{b64encode(payload_bytes)}.{b64encode(signature)}"


class Verifier:
    """Confere asserções. Guarda os `jti` vistos até vencerem (um processo, um worker)."""

    def __init__(self, keys, audience=DEFAULT_AUDIENCE, clock=time.time):
        if not keys:
            raise KeyConfigError("at least one key is required")
        self.keys = list(keys)
        self.audience = audience
        self.clock = clock
        self._seen = {}
        self._lock = threading.Lock()

    def verify(self, header, method, name):
        """Devolve o payload ou levanta IdentityError. `name` é None quando o método não nomeia alvo."""
        if not header:
            raise IdentityError("identity.missing")
        payload_bytes = self._check_signature(header)
        try:
            payload = json.loads(payload_bytes)
        except (ValueError, UnicodeDecodeError):
            raise IdentityError("identity.bad_signature") from None
        if not isinstance(payload, dict) or payload.get("v") != VERSION \
                or payload.get("iss") != ISSUER:
            raise IdentityError("identity.bad_signature")
        if payload.get("aud") != self.audience:
            raise IdentityError("identity.wrong_audience")
        self._check_validity(payload)
        if payload.get("method") != method or payload.get("name") != name:
            raise IdentityError("identity.wrong_call")
        self._check_replay(payload)
        scopes = payload.get("scopes")
        if not isinstance(scopes, list) or REQUIRED_SCOPE not in scopes:
            raise IdentityError("identity.insufficient_scope")
        return payload

    def _check_signature(self, header):
        try:
            encoded_payload, encoded_signature = header.split(".")
            payload_bytes = _b64decode(encoded_payload)
            signature = _b64decode(encoded_signature)
        except (ValueError, binascii.Error, UnicodeEncodeError):
            raise IdentityError("identity.bad_signature") from None
        matched = False
        for key in self.keys:
            expected = hmac.new(key, payload_bytes, hashlib.sha256).digest()
            # Confere todas as chaves para o tempo não revelar qual delas casou.
            matched = hmac.compare_digest(expected, signature) or matched
        if not matched:
            raise IdentityError("identity.bad_signature")
        return payload_bytes

    def _check_validity(self, payload):
        iat, exp = payload.get("iat"), payload.get("exp")
        if not all(isinstance(value, int) and not isinstance(value, bool) for value in (iat, exp)):
            raise IdentityError("identity.expired")
        now = self.clock()
        if exp <= iat or exp - iat > MAX_LIFETIME or now > exp + CLOCK_SKEW \
                or iat > now + CLOCK_SKEW:
            raise IdentityError("identity.expired")

    def _check_replay(self, payload):
        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti:
            raise IdentityError("identity.replayed")
        now = self.clock()
        with self._lock:
            for seen, until in list(self._seen.items()):
                if until < now:
                    del self._seen[seen]
            if jti in self._seen:
                raise IdentityError("identity.replayed")
            self._seen[jti] = payload["exp"] + CLOCK_SKEW


def call_target(body):
    """(método, nome) do corpo JSON-RPC. Levanta ValueError se não for um pedido único."""
    message = json.loads(body)
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        raise ValueError("not a single JSON-RPC message")
    method = message["method"]
    field = NAMED_METHODS.get(method)
    if field is None:
        return method, None
    params = message.get("params")
    name = params.get(field) if isinstance(params, dict) else None
    if not isinstance(name, str):
        raise ValueError("named method without a name")
    return method, name


_B64_SENTINEL = re.compile(r"^=\?base64\?(?P<payload>.*)\?=$")


def decode_header_value(value):
    """Valor de `Mcp-Name` como o SDK o codifica: literal, ou `=?base64?...?=` em UTF-8.

    Sentinela malformada vira None, para nunca casar com um nome por acaso.
    """
    match = _B64_SENTINEL.fullmatch(value)
    if match is None:
        return value
    payload = match.group("payload")
    try:
        decoded = base64.b64decode(payload, validate=True)
        if base64.b64encode(decoded).decode("ascii") != payload:
            return None
        return decoded.decode("utf-8")
    except (binascii.Error, ValueError):
        return None


async def _send_json(send, status, body):
    data = json.dumps(body).encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(data)).encode("ascii"))]})
    await send({"type": "http.response.body", "body": data})


# Mensagens de erro JSON-RPC fixas do SDK e do servidor; qualquer outra vira REQUEST_FAILED.
SAFE_ERROR_MESSAGES = frozenset({
    "Method not found", "Invalid request parameters", "Invalid params", "Invalid Request",
    "Invalid request", "Parse error", "Internal error", "Connection closed",
    "Handler returned an invalid result",
})
SAFE_ERROR_PREFIXES = ("resource_not_found:", "resource_unavailable:")
REQUEST_FAILED = "request_failed"


def sanitize_error(error):
    """Erro JSON-RPC sem `data` e só com mensagem fixa: nada do pedido volta ao cliente."""
    message = error.get("message")
    if not isinstance(message, str) or not (message in SAFE_ERROR_MESSAGES
                                            or message.startswith(SAFE_ERROR_PREFIXES)):
        message = REQUEST_FAILED
    code = error.get("code")
    return {"code": code if isinstance(code, int) and not isinstance(code, bool) else -32603,
            "message": message}


class _ErrorSanitizer:
    """`send` ASGI que reescreve erros JSON-RPC de respostas JSON (o SDK põe o método em `data`)."""

    def __init__(self, send):
        self.send = send
        self.start = None
        self.chunks = []

    async def __call__(self, message):
        if message["type"] == "http.response.start":
            headers = {k.lower(): v for k, v in message.get("headers", [])}
            if headers.get(b"content-type", b"").startswith(b"application/json"):
                self.start = message
                return
            await self.send(message)
            return
        if message["type"] != "http.response.body" or self.start is None:
            await self.send(message)
            return
        self.chunks.append(message.get("body", b""))
        if message.get("more_body", False):
            return
        body = self._clean(b"".join(self.chunks))
        headers = [(k, v) for k, v in self.start.get("headers", [])
                   if k.lower() != b"content-length"]
        headers.append((b"content-length", str(len(body)).encode("ascii")))
        await self.send({**self.start, "headers": headers})
        await self.send({"type": "http.response.body", "body": body, "more_body": False})

    @staticmethod
    def _clean(body):
        try:
            message = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return body
        if not isinstance(message, dict) or not isinstance(message.get("error"), dict):
            return body
        message["error"] = sanitize_error(message["error"])
        return json.dumps(message, separators=(",", ":")).encode("utf-8")


class IdentityMiddleware:
    """ASGI: só POST, corpo limitado, asserção válida e ligada ao pedido; senão 4xx com código fixo."""

    def __init__(self, app, verifier, max_body=MAX_BODY_BYTES, tool_scopes=None):
        self.app = app
        self.verifier = verifier
        self.max_body = max_body
        self.tool_scopes = dict(TOOL_SCOPES if tool_scopes is None else tool_scopes)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan passa direto
            await self.app(scope, receive, send)
            return
        if scope["method"] != "POST":
            await _send_json(send, 405, {"error": "method_not_allowed"})
            return
        headers = {}
        for raw_name, raw_value in scope.get("headers", []):
            headers.setdefault(raw_name.decode("latin-1").lower(), raw_value.decode("latin-1"))
        body = await self._read_body(receive)
        if body is None:
            await _send_json(send, 413, {"error": "body_too_large"})
            return
        try:
            method, name = call_target(body)
        except (ValueError, UnicodeDecodeError):
            await _send_json(send, 400, {"error": "invalid_request"})
            return
        try:
            # Com os cabeçalhos da revisão 2026-07-28, eles também precisam bater.
            if "mcp-method" in headers and headers["mcp-method"] != method:
                raise IdentityError("identity.wrong_call")
            if "mcp-name" in headers and decode_header_value(headers["mcp-name"]) != name:
                raise IdentityError("identity.wrong_call")
            payload = self.verifier.verify(headers.get(HEADER), method, name)
            required = self.tool_scopes.get(name) if method == "tools/call" else None
            if required is not None and required not in payload["scopes"]:
                raise IdentityError("identity.insufficient_scope")
        except IdentityError as error:
            await _send_json(send, error.status, {"error": error.code})
            return

        scope = dict(scope)
        scope[ASSERTION_SCOPE_KEY] = payload
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, _ErrorSanitizer(send))

    async def _read_body(self, receive):
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return b"".join(chunks)
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body:
                return None
            chunks.append(chunk)
            if not message.get("more_body", False):
                return b"".join(chunks)
