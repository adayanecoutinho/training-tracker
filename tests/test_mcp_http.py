"""Transporte HTTP interno com a asserção do gateway (ADR 0012). Chaves e notas fictícias."""

import json
import logging
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import cli, mcp_identity

try:
    from treino_evolucao import mcp_server
    # O TestClient do Starlette precisa do httpx, que vem com o extra [eval] (o CI instala).
    from starlette.testclient import TestClient
except ImportError:  # sem o extra [mcp], ou sem httpx
    TestClient = None

NOTES = Path(__file__).resolve().parents[1] / "examples" / "notes"
# Chave obviamente fictícia, só para testes e para o vetor do ADR 0012.
KEY = b"fictional-test-key-for-adr-0012!"
OTHER_KEY = b"another-fictional-key-for-tests!"
NOW = 1_800_000_000
TOOLS = {"session_summary", "weekly_volume_by_muscle", "exercise_progression", "weekly_cardio",
         "period_totals",
         "list_exercises", "training_constraints", "cycle_state"}
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
# Vetor de teste publicado no ADR 0012: o gateway prova que gera o mesmo cabeçalho.
VECTOR_PAYLOAD = (b'{"v":1,"iss":"mcp-gateway","aud":"training","sub":"example-client",'
                  b'"scopes":["training:read"],"iat":1800000000,"exp":1800000060,'
                  b'"jti":"example-jti-1","method":"tools/list"}')
VECTOR_HEADER = (
    "eyJ2IjoxLCJpc3MiOiJtY3AtZ2F0ZXdheSIsImF1ZCI6InRyYWluaW5nIiwic3ViIjoiZXhhbXBsZS1jbGllbnQi"
    "LCJzY29wZXMiOlsidHJhaW5pbmc6cmVhZCJdLCJpYXQiOjE4MDAwMDAwMDAsImV4cCI6MTgwMDAwMDA2MCwianRp"
    "IjoiZXhhbXBsZS1qdGktMSIsIm1ldGhvZCI6InRvb2xzL2xpc3QifQ."
    "1YjTd0AF3zyWehFI2dcxdNXW41XfWIgkSkWEv6HRcH0"
)
# Os mesmos campos como o gateway os serializa (chaves ordenadas): segundo vetor do ADR 0012.
SORTED_VECTOR_PAYLOAD = (b'{"aud":"training","exp":1800000060,"iat":1800000000,"iss":"mcp-gateway",'
                         b'"jti":"example-jti-1","method":"tools/list","scopes":["training:read"],'
                         b'"sub":"example-client","v":1}')
SORTED_VECTOR_HEADER = (
    "eyJhdWQiOiJ0cmFpbmluZyIsImV4cCI6MTgwMDAwMDA2MCwiaWF0IjoxODAwMDAwMDAwLCJpc3MiOiJtY3AtZ2F0"
    "ZXdheSIsImp0aSI6ImV4YW1wbGUtanRpLTEiLCJtZXRob2QiOiJ0b29scy9saXN0Iiwic2NvcGVzIjpbInRyYWlu"
    "aW5nOnJlYWQiXSwic3ViIjoiZXhhbXBsZS1jbGllbnQiLCJ2IjoxfQ."
    "JhwrALVdcf5cO3h7kuEolZNiF1_SGKO8rdsTQtpon-k"
)


def assertion(method, name=None, key=KEY, jti="jti-1", **overrides):
    payload = {"v": 1, "iss": "mcp-gateway", "aud": "training", "sub": "example-client",
               "scopes": ["training:read"], "iat": NOW, "exp": NOW + 60, "jti": jti,
               "method": method}
    if name is not None:
        payload["name"] = name
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    # Mesma serialização do gateway: JSON compacto com chaves ordenadas.
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return mcp_identity.sign(key, raw)


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        class Result:
            def fetchall(self):
                return [("Supino fictício", 3, None, None)]

            def fetchone(self):
                return (None,)

        return Result()


class VerifierTests(unittest.TestCase):
    def verifier(self, **kwargs):
        return mcp_identity.Verifier([KEY], clock=lambda: NOW, **kwargs)

    def code(self, header, method="tools/list", name=None, verifier=None):
        with self.assertRaises(mcp_identity.IdentityError) as caught:
            (verifier or self.verifier()).verify(header, method, name)
        return caught.exception.code, caught.exception.status

    def test_published_vector_matches(self):
        self.assertEqual(mcp_identity.sign(KEY, VECTOR_PAYLOAD), VECTOR_HEADER)
        payload = self.verifier().verify(VECTOR_HEADER, "tools/list", None)
        self.assertEqual(payload["sub"], "example-client")

    def test_sorted_keys_vector_matches_gateway_serialization(self):
        fields = json.loads(SORTED_VECTOR_PAYLOAD)
        self.assertEqual(json.dumps(fields, separators=(",", ":"), sort_keys=True).encode(),
                         SORTED_VECTOR_PAYLOAD)
        self.assertEqual(mcp_identity.sign(KEY, SORTED_VECTOR_PAYLOAD), SORTED_VECTOR_HEADER)
        self.verifier().verify(SORTED_VECTOR_HEADER, "tools/list", None)

    def test_mcp_name_header_decodes_the_sdk_sentinel(self):
        decode = mcp_identity.decode_header_value
        self.assertEqual(decode("list_exercises"), "list_exercises")
        self.assertEqual(decode("=?base64?bm90ZXM6Ly9tZXRob2RvbG9neS9Sw6l2aXPDo28ubWQ=?="),
                         "notes://methodology/Révisão.md")
        self.assertIsNone(decode("=?base64?not base64?="))

    def test_failures_have_fixed_codes(self):
        self.assertEqual(self.code(None), ("identity.missing", 401))
        self.assertEqual(self.code(""), ("identity.missing", 401))
        self.assertEqual(self.code(assertion("tools/list", iat=NOW - 200, exp=NOW - 140)),
                         ("identity.expired", 401))
        self.assertEqual(self.code(assertion("tools/list", exp=NOW + 600)),
                         ("identity.expired", 401))
        self.assertEqual(self.code(assertion("tools/list", key=OTHER_KEY)),
                         ("identity.bad_signature", 401))
        self.assertEqual(self.code("not-an-assertion"), ("identity.bad_signature", 401))
        self.assertEqual(self.code(assertion("tools/list", iss="someone-else")),
                         ("identity.bad_signature", 401))
        self.assertEqual(self.code(assertion("tools/list", aud="brain")),
                         ("identity.wrong_audience", 401))
        self.assertEqual(self.code(assertion("tools/list", scopes=["training:write"])),
                         ("identity.insufficient_scope", 403))
        self.assertEqual(self.code(assertion("tools/call", "cycle_state"), "tools/call",
                                   "session_summary"), ("identity.wrong_call", 401))

    def test_clock_skew_is_tolerated_up_to_30_seconds(self):
        header = assertion("tools/list", iat=NOW - 85, exp=NOW - 25)
        self.verifier().verify(header, "tools/list", None)

    def test_replay_is_refused(self):
        verifier = self.verifier()
        header = assertion("tools/list", jti="once")
        verifier.verify(header, "tools/list", None)
        self.assertEqual(self.code(header, verifier=verifier), ("identity.replayed", 401))

    def test_previous_key_is_accepted_during_rotation(self):
        verifier = mcp_identity.Verifier([OTHER_KEY, KEY], clock=lambda: NOW)
        verifier.verify(assertion("tools/list"), "tools/list", None)

    def test_key_from_env_needs_32_bytes_and_never_echoes_the_value(self):
        short = mcp_identity.b64encode(b"short-fictional")
        for env in ({}, {"TREINO_GATEWAY_HMAC_KEY": short},
                    {"TREINO_GATEWAY_HMAC_KEY": "@@not base64@@"}):
            with self.assertRaises(mcp_identity.KeyConfigError) as caught:
                mcp_identity.keys_from_env(env)
            for value in env.values():
                self.assertNotIn(value, str(caught.exception))
        env = {"TREINO_GATEWAY_HMAC_KEY": mcp_identity.b64encode(KEY),
               "TREINO_GATEWAY_HMAC_KEY_PREVIOUS": mcp_identity.b64encode(OTHER_KEY)}
        self.assertEqual(mcp_identity.keys_from_env(env), [KEY, OTHER_KEY])


@unittest.skipIf(TestClient is None, "SDK mcp ou httpx ausente (pip install -e .[mcp,eval])")
class HttpTransportTests(unittest.TestCase):
    def app(self):
        # Um app por teste: o gerenciador de sessões do SDK só roda uma vez por instância.
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES)}):
            server = mcp_server.build_server(connect=FakeConn)
        return mcp_server.build_http_app(server, [KEY], ["testserver"], clock=lambda: NOW)

    def post(self, message, header=None, extra=None):
        headers = dict(ACCEPT)
        if header is not None:
            headers["X-Gateway-Assertion"] = header
        headers.update(extra or {})
        with TestClient(self.app()) as client:
            return client.post("/mcp", content=json.dumps(message), headers=headers)

    def rpc(self, method, params=None):
        message = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        return message

    def test_proposal_cases_401_and_403(self):
        cases = [
            (None, 401, "identity.missing"),
            (assertion("tools/list", iat=NOW - 300, exp=NOW - 240), 401, "identity.expired"),
            (assertion("tools/list", aud="another-backend"), 401, "identity.wrong_audience"),
            (assertion("tools/list", key=OTHER_KEY), 401, "identity.bad_signature"),
            (assertion("tools/list", scopes=["brain:health:read"]), 403,
             "identity.insufficient_scope"),
        ]
        for header, status, code in cases:
            with self.subTest(code=code):
                response = self.post(self.rpc("tools/list"), header)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"error": code})

    def test_valid_assertion_lists_tools_and_resources(self):
        response = self.post(self.rpc("tools/list"), assertion("tools/list"))
        self.assertEqual(response.status_code, 200)
        tools = {tool["name"] for tool in response.json()["result"]["tools"]}
        self.assertEqual(tools, TOOLS)
        response = self.post(self.rpc("resources/list"), assertion("resources/list"))
        self.assertEqual(response.status_code, 200)
        uris = [item["uri"] for item in response.json()["result"]["resources"]]
        self.assertTrue(uris)
        self.assertTrue(all(uri.startswith("notes://methodology/") for uri in uris))

    def test_any_method_matching_its_assertion_passes_including_discover(self):
        # Na partida, o gateway descobre o backend com sub mcp-gateway.
        header = assertion("server/discover", sub="mcp-gateway")
        response = self.post(self.rpc("server/discover", {}), header,
                             extra={"X-Request-Id": "fictional-request-id"})
        self.assertEqual(response.status_code, 200)
        header = assertion("server/discover", jti="other", sub="mcp-gateway")
        response = self.post(self.rpc("tools/list"), header)
        self.assertEqual(response.json(), {"error": "identity.wrong_call"})

    def test_mcp_name_header_in_sdk_sentinel_form_is_accepted(self):
        params = {"name": "list_exercises"}
        encoded = "=?base64?bGlzdF9leGVyY2lzZXM=?="  # "list_exercises"
        response = self.post(self.rpc("tools/call", params),
                             assertion("tools/call", "list_exercises"),
                             extra={"Mcp-Method": "tools/call", "Mcp-Name": encoded})
        self.assertEqual(response.status_code, 200)

    def test_assertion_is_bound_to_the_tool_called(self):
        params = {"name": "session_summary", "arguments": {"weeks": 4}}
        response = self.post(self.rpc("tools/call", params),
                             assertion("tools/call", "cycle_state"))
        self.assertEqual((response.status_code, response.json()),
                         (401, {"error": "identity.wrong_call"}))
        response = self.post(self.rpc("tools/call", params),
                             assertion("tools/call", "session_summary"),
                             extra={"Mcp-Method": "tools/call", "Mcp-Name": "cycle_state"})
        self.assertEqual(response.json(), {"error": "identity.wrong_call"})
        response = self.post(self.rpc("tools/call", {"name": "list_exercises"}),
                             assertion("tools/call", "list_exercises"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("error", response.json())

    def test_replay_on_the_same_app_is_refused(self):
        header = assertion("tools/list", jti="single-use")
        with TestClient(self.app()) as client:
            first = client.post("/mcp", content=json.dumps(self.rpc("tools/list")),
                                headers={**ACCEPT, "X-Gateway-Assertion": header})
            second = client.post("/mcp", content=json.dumps(self.rpc("tools/list")),
                                 headers={**ACCEPT, "X-Gateway-Assertion": header})
        self.assertEqual(first.status_code, 200)
        self.assertEqual((second.status_code, second.json()),
                         (401, {"error": "identity.replayed"}))

    def test_only_post_and_single_messages(self):
        with TestClient(self.app()) as client:
            self.assertEqual(client.delete("/mcp").status_code, 405)
            batch = client.post("/mcp", content=json.dumps([self.rpc("tools/list")]),
                                headers={**ACCEPT, "X-Gateway-Assertion": assertion("tools/list")})
        self.assertEqual(batch.status_code, 400)

    def test_dns_rebinding_protection_stays_on(self):
        response = self.post(self.rpc("tools/list"), assertion("tools/list"),
                             extra={"Host": "rebinding.example.invalid"})
        self.assertEqual(response.status_code, 421)

    def test_logs_and_errors_never_carry_the_assertion_or_arguments(self):
        secret_argument = "fictional-argument-value"
        params = {"name": "exercise_progression", "arguments": {"exercise": secret_argument}}
        accepted = assertion("tools/call", "exercise_progression", jti="accepted")
        refused = assertion("tools/call", "cycle_state", jti="refused")
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("treino-test").debug("start")
            ok = self.post(self.rpc("tools/call", params), accepted)
            wrong = self.post(self.rpc("tools/call", params), refused)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(wrong.status_code, 401)
        logged = "\n".join(logs.output)
        for header in (accepted, refused):
            self.assertNotIn(header.split(".")[0], logged + wrong.text)
            self.assertNotIn(header.split(".")[1], logged + ok.text + wrong.text)
        self.assertNotIn(secret_argument, logged + wrong.text)


@unittest.skipIf(TestClient is None, "SDK mcp ou httpx ausente (pip install -e .[mcp,eval])")
class StartupTests(unittest.TestCase):
    def test_http_refuses_to_start_without_key(self):
        env = {"TREINO_NOTES_DIR": str(NOTES), "TREINO_GATEWAY_HMAC_KEY": ""}
        with patch.dict(os.environ, env), patch("uvicorn.run") as run, \
                patch.object(mcp_server, "build_server") as build:
            code = cli.main(["mcp", "--http"])
        self.assertEqual(code, 1)
        run.assert_not_called()
        build.assert_not_called()

    def test_http_starts_with_key_on_configured_port(self):
        env = {"TREINO_NOTES_DIR": str(NOTES),
               "TREINO_GATEWAY_HMAC_KEY": mcp_identity.b64encode(KEY),
               "TREINO_MCP_HTTP_HOST": "0.0.0.0", "TREINO_MCP_HTTP_PORT": "8123",
               "TREINO_MCP_ALLOWED_HOSTS": "treino-mcp:8123, localhost:8123"}
        with patch.dict(os.environ, env), patch("uvicorn.run") as run:
            self.assertEqual(cli.main(["mcp", "--http"]), 0)
        app = run.call_args.args[0]
        self.assertIsInstance(app, mcp_identity.IdentityMiddleware)
        self.assertEqual(run.call_args.kwargs["host"], "0.0.0.0")
        self.assertEqual(run.call_args.kwargs["port"], 8123)
        self.assertFalse(run.call_args.kwargs["access_log"])

    def test_empty_allowed_hosts_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            mcp_server.http_settings({"TREINO_MCP_ALLOWED_HOSTS": " , "})

    def test_stdio_stays_the_default(self):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES)}), \
                patch("mcp.server.mcpserver.MCPServer.run") as run, \
                patch("uvicorn.run") as http_run:
            self.assertEqual(cli.main(["mcp"]), 0)
        run.assert_called_once_with("stdio")
        http_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
