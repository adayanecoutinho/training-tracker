"""Live eval through the gateway: OAuth, mcp.json, prefixed names, secrets (ADR 0008, amendment 1).

Offline: a fake gateway on 127.0.0.1 with fictional data. No real gateway, no network.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from eval import gateway, oauth
from eval.checkers.tools_resources import check_tools_and_resources
from eval.oracle import _require_complete
from eval.resolve import role_of
from eval.stream_json import parse_stream
from tests.fakes.fake_gateway import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_REFRESH,
    FAKE_REFRESHED_TOKEN,
    FAKE_TOKEN,
    FakeGateway,
)

SECRETS = (FAKE_TOKEN, FAKE_REFRESHED_TOKEN, FAKE_REFRESH, FAKE_CLIENT_SECRET)


def _browser(url: str) -> None:
    threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(),
                     daemon=True).start()


def _env(monkeypatch, tmp_path: Path, fake: FakeGateway, *, credentials=True) -> Path:
    out = tmp_path / "out"
    monkeypatch.setenv("TREINO_EVAL_OUT", str(out))
    monkeypatch.setenv("TREINO_EVAL_GATEWAY_URL", fake.url)
    monkeypatch.delenv("TREINO_EVAL_OAUTH_METADATA_URL", raising=False)
    monkeypatch.delenv("TREINO_EVAL_CLIENT_FILE", raising=False)
    monkeypatch.delenv("TREINO_EVAL_LOGIN_PORT", raising=False)
    if credentials:
        monkeypatch.setenv("TREINO_EVAL_CLIENT_ID", FAKE_CLIENT_ID)
        monkeypatch.setenv("TREINO_EVAL_CLIENT_SECRET", FAKE_CLIENT_SECRET)
    else:
        monkeypatch.delenv("TREINO_EVAL_CLIENT_ID", raising=False)
        monkeypatch.delenv("TREINO_EVAL_CLIENT_SECRET", raising=False)
    return out


def test_login_stores_a_read_only_token_outside_git(monkeypatch, tmp_path, capsys):
    with FakeGateway() as fake:
        out = _env(monkeypatch, tmp_path, fake)
        assert oauth.login(open_browser=_browser, timeout=20) == {"scope": "training:read"}
        stored = json.loads((out / oauth.TOKEN_FILE).read_text(encoding="utf-8"))
        assert stored["access_token"] == FAKE_TOKEN
        assert stored["refresh_token"] == FAKE_REFRESH
        assert stored["scope"] == "training:read"
        assert "client_secret" not in stored
        if os.name != "nt":
            assert (out / oauth.TOKEN_FILE).stat().st_mode & 0o777 == 0o600
        # The authorize request asked for training:read and named the gateway as resource.
        assert fake.token_requests[0]["grant_type"] == "authorization_code"
        assert fake.token_requests[0]["resource"] == fake.url
    captured = capsys.readouterr()
    for secret in SECRETS:
        assert secret not in captured.out + captured.err


def test_client_file_and_explicit_metadata_url(monkeypatch, tmp_path):
    with FakeGateway() as fake:
        out = _env(monkeypatch, tmp_path, fake, credentials=False)
        out.mkdir(parents=True)
        (out / oauth.CLIENT_FILE).write_text(json.dumps({
            "client_id": FAKE_CLIENT_ID, "client_secret": FAKE_CLIENT_SECRET,
        }), encoding="utf-8")
        monkeypatch.setenv("TREINO_EVAL_OAUTH_METADATA_URL",
                           f"{fake.origin}/.well-known/oauth-authorization-server")
        assert oauth.login(open_browser=_browser, timeout=20)["scope"] == "training:read"


def test_missing_client_is_a_fixed_message(monkeypatch, tmp_path):
    with FakeGateway() as fake:
        _env(monkeypatch, tmp_path, fake, credentials=False)
        with pytest.raises(SystemExit) as caught:
            oauth.login(open_browser=_browser, timeout=5)
        assert str(caught.value) == oauth.NO_CLIENT


@pytest.mark.parametrize("granted", ["training:read training:write", "training:hevy:read",
                                     "training:read training:hevy:write"])
def test_login_refuses_any_scope_besides_read(monkeypatch, tmp_path, granted):
    with FakeGateway(granted_scope=granted) as fake:
        out = _env(monkeypatch, tmp_path, fake)
        with pytest.raises(SystemExit) as caught:
            oauth.login(open_browser=_browser, timeout=20)
        assert str(caught.value) == oauth.SCOPE_REFUSED
        assert not (out / oauth.TOKEN_FILE).exists()
        for secret in SECRETS:
            assert secret not in str(caught.value)


def test_absent_scope_means_the_requested_one(monkeypatch, tmp_path):
    with FakeGateway(granted_scope=None) as fake:
        _env(monkeypatch, tmp_path, fake)
        assert oauth.login(open_browser=_browser, timeout=20)["scope"] == "training:read"


def test_expired_token_is_refreshed_and_scope_checked_again(monkeypatch, tmp_path):
    with FakeGateway(expires_in=1) as fake:
        out = _env(monkeypatch, tmp_path, fake)
        oauth.login(open_browser=_browser, timeout=20)
        assert oauth.access_token() == FAKE_REFRESHED_TOKEN
        assert fake.token_requests[-1] == {"grant_type": "refresh_token",
                                           "scope": "training:read", "resource": fake.url}
        stored = json.loads((out / oauth.TOKEN_FILE).read_text(encoding="utf-8"))
        assert stored["refresh_token"] == FAKE_REFRESH
        fake.granted_scope = "training:read training:write"
        with pytest.raises(SystemExit) as caught:
            oauth.access_token()
        assert str(caught.value) == oauth.SCOPE_REFUSED


def test_missing_or_unrefreshable_token_asks_to_log_in_again(monkeypatch, tmp_path):
    with FakeGateway() as fake:
        out = _env(monkeypatch, tmp_path, fake)
        with pytest.raises(SystemExit) as caught:
            oauth.access_token()
        assert str(caught.value) == oauth.LOGIN_AGAIN
        out.mkdir(parents=True, exist_ok=True)
        (out / oauth.TOKEN_FILE).write_text(json.dumps({
            "access_token": FAKE_TOKEN, "scope": "training:read",
            "expires_at": int(time.time()) - 10,
        }), encoding="utf-8")
        with pytest.raises(SystemExit) as caught:
            oauth.access_token()
        assert str(caught.value) == oauth.LOGIN_AGAIN
        (out / oauth.TOKEN_FILE).write_text(json.dumps({
            "access_token": FAKE_TOKEN, "scope": "training:read",
            "refresh_token": "fake-refresh-the-server-rejects",
            "expires_at": int(time.time()) - 10,
        }), encoding="utf-8")
        with pytest.raises(SystemExit) as caught:
            oauth.access_token()
        assert str(caught.value) == oauth.LOGIN_AGAIN
        # A stored token with a write scope is refused before it is used.
        (out / oauth.TOKEN_FILE).write_text(json.dumps({
            "access_token": FAKE_TOKEN, "scope": "training:read training:write",
        }), encoding="utf-8")
        with pytest.raises(SystemExit) as caught:
            oauth.access_token()
        assert str(caught.value) == oauth.SCOPE_REFUSED


def test_token_and_client_file_inside_git_are_refused(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    monkeypatch.setenv("TREINO_EVAL_GATEWAY_URL", "https://gateway.invalid/mcp")
    monkeypatch.setenv("TREINO_EVAL_OUT", str(repo / "out"))
    with pytest.raises(SystemExit, match="outside any git"):
        oauth.token_path()
    with pytest.raises(SystemExit, match="outside any git"):
        oauth.login(open_browser=_browser, timeout=1)
    with pytest.raises(SystemExit, match="outside any git"):
        gateway.write_mcp_config(repo / "out", FAKE_TOKEN)
    assert not (repo / "out" / "mcp.json").exists()
    monkeypatch.setenv("TREINO_EVAL_OUT", str(tmp_path / "outside"))
    monkeypatch.delenv("TREINO_EVAL_CLIENT_ID", raising=False)
    monkeypatch.delenv("TREINO_EVAL_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("TREINO_EVAL_CLIENT_FILE", str(repo / "client.json"))
    with pytest.raises(SystemExit, match="outside any git"):
        oauth.client_credentials()


def test_mcp_config_names_the_gateway_over_http(monkeypatch, tmp_path):
    monkeypatch.setenv("TREINO_EVAL_GATEWAY_URL", "https://gateway.invalid/mcp")
    path = gateway.write_mcp_config(tmp_path, FAKE_TOKEN)
    assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {"treino": {
        "type": "http",
        "url": "https://gateway.invalid/mcp",
        "headers": {"Authorization": f"Bearer {FAKE_TOKEN}"},
    }}}
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("url", ["http://gateway.invalid/mcp", "https://user:pw@gateway.invalid/mcp",
                                 "ftp://gateway.invalid/mcp", ""])
def test_gateway_url_must_be_https(monkeypatch, url):
    monkeypatch.setenv("TREINO_EVAL_GATEWAY_URL", url)
    with pytest.raises(SystemExit):
        gateway.gateway_url()


def test_oracle_without_the_token_gets_a_fixed_message(monkeypatch, tmp_path, capsys):
    from eval.oracle import load_snapshot
    from eval.runner import _gateway_call

    with FakeGateway() as fake:
        out = _env(monkeypatch, tmp_path, fake)
        out.mkdir(parents=True)
        (out / oauth.TOKEN_FILE).write_text(json.dumps({
            "access_token": "fake-token-the-gateway-rejects", "scope": "training:read",
        }), encoding="utf-8")
        with pytest.raises(SystemExit) as caught:
            _gateway_call(load_snapshot)
        assert str(caught.value) == gateway.GATEWAY_FAILED
        assert fake.mcp_requests == 0
    captured = capsys.readouterr()
    assert "fake-token-the-gateway-rejects" not in captured.out + captured.err


def test_anthropic_client_runs_through_the_gateway(monkeypatch, tmp_path):
    from eval.runner import run_live

    class Block:
        type = "text"
        text = "No figures."

    class Response:
        content = [Block()]
        stop_reason = "end_turn"

    seen = {}

    class Messages:
        def create(self, **kwargs):
            seen["tools"] = [tool["name"] for tool in kwargs["tools"]]
            return Response()

    class Client:
        messages = Messages()

    with FakeGateway() as fake:
        out = _env(monkeypatch, tmp_path, fake)
        oauth.login(open_browser=_browser, timeout=20)
        traces = run_live([{"id": "week_before_history", "question": "Hello"}], 1,
                          "model", out, client=Client())
        assert fake.mcp_requests > 0
    assert traces[0]["final_answer"] == "No figures."
    assert seen["tools"][:5] == list(gateway.READ_TOOLS)
    for secret in SECRETS:
        assert secret not in json.dumps(traces)


def test_period_totals_views_and_truncation_flags():
    payload = {"views": ["v_daily_volume_by_muscle", "v_daily_cardio_by_sport"],
               "truncated": {"exercises": False, "muscles": False}}
    _require_complete(payload, "training_period_totals")
    with pytest.raises(ValueError, match="truncated"):
        _require_complete({"truncated": {"muscles": True}}, "training_period_totals")
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__treino__training_period_totals",
             "input": {"since": "2026-04-06", "until": "2026-04-12"}},
        ]}},
        {"type": "user", "message": {"content": [{
            "type": "tool_result", "tool_use_id": "t1", "content": json.dumps(payload),
        }]}},
        {"type": "result", "result": "No figures."},
    ]
    trace = parse_stream("\n".join(json.dumps(event) for event in events))
    assert trace["tool_calls"][0]["name"] == "training_period_totals"
    assert trace["views"] == ["v_daily_volume_by_muscle", "v_daily_cardio_by_sport"]
    check = check_tools_and_resources(trace, {
        "expected_tools": ["training_period_totals"],
        "expected_views": ["v_daily_cardio_by_sport"],
    })
    assert check["ok"], check


def test_training_constraints_keeps_its_name_through_the_gateway():
    assert gateway.public_name("session_summary") == "training_session_summary"
    assert gateway.public_name("training_constraints") == "training_constraints"
    trace = {"tool_calls": [{"name": "training_constraints", "result": {
        "restrictions": [{"uri": "notes://methodology/rules/operational-restrictions.md",
                          "text": "Fictional restriction."}],
        "current_cycle": [],
    }}]}
    check = check_tools_and_resources(trace, {"expected_resource_roles": [{"role": "restrictions"}]})
    assert check["ok"], check


def test_gateway_prefixed_resource_uris_keep_their_role():
    assert role_of("training+notes://methodology/rules/operational-restrictions.md") == "restrictions"
    assert role_of("training/notes://methodology/archive/old-cycle.md") == "archive"
    assert role_of("training+notes://methodology/rules/progression.md") == "methodology"
    trace = parse_stream(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "ReadMcpResourceTool",
         "input": {"server": "treino", "uri": "training+notes://methodology/current-cycle.md"}},
    ]}}))
    assert trace["resources_read"] == ["training+notes://methodology/current-cycle.md"]
    assert trace["tool_calls"] == []


def test_login_command_prints_only_the_scope(monkeypatch, capsys):
    from eval.runner import main

    monkeypatch.setattr("eval.oauth.login", lambda **_kwargs: {"scope": "training:read"})
    assert main(["login", "--no-browser"]) == 0
    assert json.loads(capsys.readouterr().out) == {"login": "ok", "scope": "training:read"}


def test_cardio_total_across_sports_is_a_derivative():
    from eval.checkers.no_invention import oracle_derivatives

    reference = {"cardio": [
        {"sport_type": "Run", "sessions": 1, "moving_minutes": 30, "km": 5},
        {"sport_type": "Ride", "sessions": 2, "moving_minutes": 60, "km": 20},
    ]}
    derived = oracle_derivatives(reference)
    assert {3.0, 90.0, 1.5, 25.0} <= derived
    assert 35.0 not in oracle_derivatives({"cardio": reference["cardio"][:1]})
