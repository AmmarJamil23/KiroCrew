"""An MCP sync over an agent spec the rebuild could not read does not report success.

The real ``install_agent`` merge runs over files under ``tmp_path``; the read failure is
injected at the rebuild's own reader (``read_bytes_with_retry``), as
``test_agent_unreadable_main_spec.py`` does, so it counts the same on Windows.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _payload, _request, _write_global
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from kiro_crew import atomic_write as aw
from kiro_crew import mcp_discovery
from kiro_crew.agent import CrewConfigUnreadable, install_agent
from kiro_crew.dashboard.handlers import mcp as mcp_mod

_SERVERS = {
    "alpha": {"command": "alpha-srv", "args": ["a"]},
    "beta": {"url": "https://mcp.example.invalid/mcp"},
}


def _seeded(tmp_path: Path, monkeypatch, kiro_mcp: Path) -> Path:
    written = install_agent()
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (kiro_mcp,))
    monkeypatch.setattr("kiro_crew.mcp_discovery.Path.home", lambda: tmp_path)
    assert [s.name for s in mcp_discovery.discover_servers_to_sync()] == []
    return written


def _add_source_server(kiro_mcp: Path, name: str) -> None:
    data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
    data["mcpServers"][name] = {"command": f"{name}-srv", "args": [name]}
    kiro_mcp.write_text(json.dumps(data), encoding="utf-8")


def _denied_for(spec: Path):
    def _read(path, **kwargs):
        if Path(path) == spec:
            raise PermissionError(13, "Permission denied", str(path))
        return aw.read_bytes_with_retry(path, **kwargs)

    return _read


@pytest.mark.parametrize("runs", [1, 3])
def test_a_sync_over_an_unreadable_spec_reports_no_synced_server(
    tmp_path, monkeypatch, held_flag, runs
) -> None:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        before = spec.read_bytes()
        reported: list[list[str]] = []
        raised = 0
        with patch("kiro_crew.agent.read_bytes_with_retry", _denied_for(spec)):
            for _ in range(runs):
                try:
                    reported.append([s.name for s in mcp_discovery.sync_discovered_servers()])
                except mcp_discovery.AgentSpecNotSynced:
                    raised += 1
        assert spec.read_bytes() == before
        assert "gamma" not in json.loads(before)["mcpServers"]
        assert reported == []
        assert raised == runs


def test_a_readable_spec_still_syncs_and_returns_the_flagged_server(
    tmp_path, monkeypatch, held_flag
) -> None:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        got = [s.name for s in mcp_discovery.sync_discovered_servers()]
        assert got == ["gamma"]
        assert "gamma" in json.loads(spec.read_text(encoding="utf-8"))["mcpServers"]


def test_a_shared_home_decline_is_reported_as_on_the_pin(tmp_path, monkeypatch, held_flag) -> None:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        with patch("kiro_crew.agent._decline_shared_agent_home", return_value=spec):
            got = [s.name for s in mcp_discovery.sync_discovered_servers()]
        assert got == ["gamma"]


def test_a_rebuild_that_reports_nothing_is_read_as_before(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.agent.install_agent", lambda **kw: tmp_path / "kirocrew.json")
    srv = mcp_discovery.McpServerInfo(name="srv", command="x")
    assert mcp_discovery.sync_to_agent_config([srv]) is True


@pytest.mark.parametrize(
    ("wrote", "held", "raises"),
    [
        (False, True, True),  # the skip, for an unreadable spec or config.json alike
        (False, False, False),  # a shared-home decline
        (True, False, False),
        (True, True, False),  # written, with a conductor spec held
    ],
)
def test_only_the_kept_spec_verdict_raises(tmp_path, monkeypatch, wrote, held, raises) -> None:

    def _rebuild(*, _wrote_out, _held_out):
        _wrote_out.append(wrote)
        _held_out.append(held)
        return tmp_path / "kirocrew.json"

    monkeypatch.setattr("kiro_crew.agent.install_agent", _rebuild)
    srv = mcp_discovery.McpServerInfo(name="srv", command="x")
    if not raises:
        assert mcp_discovery.sync_to_agent_config([srv]) is True
        return
    with pytest.raises(mcp_discovery.AgentSpecNotSynced) as caught:
        mcp_discovery.sync_to_agent_config([srv])
    assert str(tmp_path / "kirocrew.json") in str(caught.value)
    assert "config.json" not in str(caught.value)


def test_the_sidecar_is_still_registered_when_the_spec_was_kept(
    tmp_path, monkeypatch, held_flag
) -> None:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        with (
            patch("kiro_crew.agent.read_bytes_with_retry", _denied_for(spec)),
            pytest.raises(mcp_discovery.AgentSpecNotSynced),
        ):
            mcp_discovery.sync_discovered_servers()
        sidecar = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
        assert "gamma" in sidecar["mcpServers"]


def _restart_request() -> MagicMock:
    state = MagicMock()
    state.sessions = MagicMock()
    state.sessions.count = 0
    state.sessions._lock = asyncio.Lock()
    state.sessions._sessions = {}
    state.sessions._pool_started = False
    state.sessions.drain_all_providers = AsyncMock(return_value=[])
    state.sessions.start_pool = AsyncMock()
    state._background_tasks = set()
    state._mcp_gateway_manager = None
    request = MagicMock(spec=web.Request)
    request.app = {"state": state}
    return request


@pytest.mark.asyncio
async def test_the_restart_route_does_not_say_the_sync_applied(
    tmp_path, monkeypatch, held_flag
) -> None:
    from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        with (
            patch("kiro_crew.agent.read_bytes_with_retry", _denied_for(spec)),
            patch(
                "kiro_crew.dashboard.handlers.sessions._reset_all_sessions",
                new_callable=AsyncMock,
                return_value=1,
            ),
        ):
            resp = await api_sessions_restart(_restart_request())
    body = json.loads(resp.body)
    assert body["sessions_reset"] == 1
    assert (body["mcp_sync_ok"], body["mcp_synced"]) == (False, 0)


@pytest.mark.asyncio
async def test_post_mcp_sync_answers_unreadable_before_any_global_write(
    tmp_path, monkeypatch, held_flag, sandbox
) -> None:
    monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda _name: None)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sessions._reset_all_sessions", AsyncMock(return_value=0)
    )
    _write_global(sandbox, {})
    before = sandbox.global_json.read_bytes()
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=dict(_SERVERS)) as kiro_mcp:
        spec = _seeded(tmp_path, monkeypatch, kiro_mcp)
        _add_source_server(kiro_mcp, "gamma")
        with patch("kiro_crew.agent.read_bytes_with_retry", _denied_for(spec)):
            resp = await mcp_mod.api_mcp_sync(_request(None))
    assert (resp.status, _payload(resp)["code"]) == (500, "config_unreadable")
    assert sandbox.global_json.read_bytes() == before
    assert sandbox.batched == []


@pytest.mark.asyncio
async def test_post_mcp_sync_answers_unreadable_for_a_raised_crew_config(
    tmp_path, monkeypatch, sandbox
) -> None:
    monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda _name: None)

    def _raises() -> list[str]:
        raise CrewConfigUnreadable(tmp_path / "config.json")

    monkeypatch.setattr(mcp_discovery, "sync_discovered_servers", _raises)
    _write_global(sandbox, {})
    before = sandbox.global_json.read_bytes()
    resp = await mcp_mod.api_mcp_sync(_request(None))
    assert (resp.status, _payload(resp)["code"]) == (500, "config_unreadable")
    assert sandbox.global_json.read_bytes() == before
