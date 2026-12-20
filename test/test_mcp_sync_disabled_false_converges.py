"""A source ``"disabled": false`` (Kiro's documented shape) is not re-offered after a rebuild.

Each case drives the real ``install_agent`` merge, then the real discovery over its output.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from kiro_crew import mcp_discovery
from kiro_crew.agent import install_agent


def _flagged_after_rebuild(
    tmp_path: Path, monkeypatch, kiro_servers: dict, kirocrew_servers: dict | None = None
) -> tuple[list[str], dict]:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(
        tmp_path,
        cfg_dir,
        cc_servers={},
        kiro_servers=kiro_servers,
        kirocrew_servers=kirocrew_servers,
    ) as kiro_mcp:
        written = install_agent()
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        paths = (kiro_mcp,)
        if kirocrew_servers is not None:
            paths = (tmp_path / "kirocrew_home" / "mcp.json", kiro_mcp)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", paths)
        agent_servers = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
        flagged = [s.name for s in mcp_discovery.discover_servers_to_sync()]
    return flagged, agent_servers


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param({"command": "srv", "disabled": False}, id="local"),
        pytest.param(
            {
                "command": "srv",
                "args": ["a"],
                "env": {"K": "v"},
                "disabled": False,
                "autoApprove": [],
            },
            id="local-kiro-doc-shape",
        ),
        pytest.param({"url": "https://mcp.example.com/mcp", "disabled": False}, id="remote"),
    ],
)
def test_an_explicit_disabled_false_is_not_re_synced(tmp_path, monkeypatch, spec) -> None:
    flagged, agent_servers = _flagged_after_rebuild(tmp_path, monkeypatch, {"srv": spec})
    assert "srv" in agent_servers
    assert "disabled" not in agent_servers["srv"]
    assert flagged == []


def test_no_disabled_key_control(tmp_path, monkeypatch) -> None:
    flagged, _ = _flagged_after_rebuild(tmp_path, monkeypatch, {"srv": {"command": "srv"}})
    assert flagged == []


def test_a_muted_source_is_never_offered(tmp_path, monkeypatch) -> None:
    flagged, agent_servers = _flagged_after_rebuild(
        tmp_path, monkeypatch, {"srv": {"command": "srv", "disabled": True}}
    )
    assert flagged == []


def test_a_timeout_edit_is_still_flagged(tmp_path, monkeypatch) -> None:
    flagged, _ = _flagged_after_rebuild(
        tmp_path, monkeypatch, {"srv": {"command": "srv", "timeout": 5000}}
    )
    assert flagged == []
    with monkeypatch.context() as m:
        m.setattr(
            mcp_discovery,
            "_load_mcp_json",
            lambda: {"srv": {"command": "srv", "timeout": 9000}},
        )
        assert [s.name for s in mcp_discovery.discover_servers_to_sync()] == ["srv"]


def test_a_spec_muted_by_another_scope_is_compared_as_on_the_pin() -> None:
    info = mcp_discovery.McpServerInfo(name="srv", command="srv", source_owned={"disabled": False})
    assert mcp_discovery._source_owned_diverged({"command": "srv", "disabled": True}, info)
