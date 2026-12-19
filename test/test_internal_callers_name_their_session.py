"""Kiro Crew's own internal-secret callers name the session they act for, attested.

A call that names no session is taken for the person, so the Connection bridge and a
``kirocrew`` command run from an agent session's shell send ``X-Session-Key``, and on
the internal-secret path only beside the session token that attests it. Without a
token the request goes out as it always did.
"""

from __future__ import annotations

import io
import urllib.request

import pytest

from kiro_crew import cli_server_peer, kas_connection_bridge, session_token_sig


def _doc() -> dict[str, object]:
    return {
        "port": 1,
        "version": "v",
        "bridge_token": "t",
        "connection": "github",
        "session": "dashboard:s1",
    }


def _token(monkeypatch: pytest.MonkeyPatch, token: str, key: str) -> None:
    monkeypatch.setattr(
        session_token_sig,
        "session_token_header",
        lambda token_="": {"X-Session-Token": token} if token else {},
    )
    monkeypatch.setattr(session_token_sig, "session_key_from_env_token", lambda: key)


def _bridge(monkeypatch: pytest.MonkeyPatch, pickup: bool) -> dict[str, str]:
    from kiro_crew import agent_ipc_client
    from kiro_crew.config import loader_locations

    monkeypatch.setattr(agent_ipc_client, "take_pickup", lambda: pickup)
    monkeypatch.setattr(agent_ipc_client, "current_capability", lambda _port: ("cap", "sock"))
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda _port: "secret")
    bridge = kas_connection_bridge.build_bridge(
        _doc(), server="github", out=io.BytesIO(), err=io.StringIO()
    )
    return bridge._headers


def test_the_bridge_under_the_mask_names_its_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _token(monkeypatch, "", "")
    headers = _bridge(monkeypatch, True)
    assert headers["X-Session-Key"] == "dashboard:s1"
    assert "X-Internal-Secret" not in headers


def test_the_secret_bridge_names_its_session_with_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token(monkeypatch, "tok", "dashboard:s1")
    headers = _bridge(monkeypatch, False)
    assert headers["X-Session-Key"] == "dashboard:s1"
    assert headers["X-Session-Token"] == "tok"
    assert headers["X-Internal-Secret"] == "secret"


@pytest.mark.parametrize(("token", "key"), [("", ""), ("tok", "dashboard:other")])
def test_the_secret_bridge_without_a_matching_token_names_no_session(
    monkeypatch: pytest.MonkeyPatch, token: str, key: str
) -> None:
    _token(monkeypatch, token, key)
    headers = _bridge(monkeypatch, False)
    assert "X-Session-Key" not in headers
    assert "X-Session-Token" not in headers


def _request(headers: dict[str, str] | None = None) -> urllib.request.Request:
    return urllib.request.Request("http://127.0.0.1:1/api/crons", headers=headers or {})


def test_a_cli_request_from_an_agent_shell_names_that_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token(monkeypatch, "tok", "dashboard:s1")
    req = _request()
    cli_server_peer._name_own_session(req)
    assert req.get_header("X-session-key") == "dashboard:s1"
    assert req.get_header("X-session-token") == "tok"


def test_a_cli_request_without_a_session_token_is_sent_as_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token(monkeypatch, "", "dashboard:s1")
    req = _request()
    cli_server_peer._name_own_session(req)
    assert req.get_header("X-session-key") is None
    assert req.get_header("X-session-token") is None


def test_a_cli_request_that_names_a_session_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _token(monkeypatch, "tok", "dashboard:s1")
    req = _request({"X-Session-Key": "dashboard:ui"})
    cli_server_peer._name_own_session(req)
    assert req.get_header("X-session-key") == "dashboard:ui"
    assert req.get_header("X-session-token") is None


def test_a_key_that_cannot_travel_in_a_header_is_left_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token(monkeypatch, "tok", "dashboard:s1\r\nX-Other: 1")
    req = _request()
    cli_server_peer._name_own_session(req)
    assert req.get_header("X-session-key") is None
    assert req.get_header("X-session-token") is None
