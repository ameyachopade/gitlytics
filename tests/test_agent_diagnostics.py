# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for offline coding-agent diagnostics and composable `doctor` selectors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gitlytics.cli.agent_checks import diagnose_agents
from gitlytics.cli.hooks import install_hooks
from gitlytics.cli.onboarding import apply_setup, compute_plan_digest, plan_setup
from gitlytics.core.diagnostics import run_doctor


def test_diagnose_agents_offline_makes_zero_network_calls(tmp_path: Path, monkeypatch):
    network_calls: list[str] = []

    def _forbid_network(*args, **kwargs):
        network_calls.append(str(args))
        raise AssertionError("Offline diagnostics must never make network calls")

    import gitlytics.core.client as client_mod

    monkeypatch.setattr(client_mod, "_http_get", _forbid_network)

    root = tmp_path / "repo"
    home = tmp_path / "fake-home"
    root.mkdir()
    home.mkdir()

    # Configure project-level cursor MCP and claude hook
    plan = plan_setup(root=root, agent="cursor", scope="project", mode="local", data_dir=str(root / "data"), home=home)
    apply_setup(plan, expected_digest=compute_plan_digest(plan), apply=True, home=home)
    install_hooks("claude", scope="project", cwd=root, home=home)

    results = diagnose_agents(root=root, offline=True, home=home, which=lambda _cmd: None)
    assert len(network_calls) == 0
    assert isinstance(results, list)
    by_agent = {item["agent"]: item for item in results}

    assert by_agent["cursor"]["config_status"] == "configured"
    assert by_agent["claude"]["hook_status"] == "installed"
    assert by_agent["cursor"]["local_mcp_handshake"]["ok"] is True
    assert by_agent["cursor"]["local_mcp_handshake"]["tool_count"] == 11
    assert by_agent["cursor"]["cloud_check_status"] == "skipped_offline"


def test_diagnose_agents_flags_malformed_json_and_jsonc_without_modifying_files(tmp_path: Path):
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()

    bad_cfg = root / ".cursor" / "mcp.json"
    bad_cfg.parent.mkdir(parents=True)
    raw_bad = '{"mcpServers": { // broken'
    bad_cfg.write_text(raw_bad, encoding="utf-8")

    results = diagnose_agents(root=root, offline=True, home=home, which=lambda _cmd: None)
    by_agent = {item["agent"]: item for item in results}
    assert by_agent["cursor"]["config_status"] in ("invalid_json", "jsonc_manual")
    assert bad_cfg.read_text(encoding="utf-8") == raw_bad


def test_run_doctor_supports_composable_selectors_and_offline_mode(tmp_path: Path, monkeypatch):
    network_calls: list[str] = []

    def _forbid_network(*args, **kwargs):
        network_calls.append(str(args))
        raise AssertionError("Offline doctor must never call GitHub API")

    import gitlytics.core.diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "_http_get", _forbid_network)

    root = tmp_path / "repo"
    home = tmp_path / "home"
    data_dir = root / "data"
    data_dir.mkdir(parents=True)
    home.mkdir()

    report = run_doctor(
        token="ghp_should_not_be_sent_offline",
        data_dir=data_dir,
        cwd=root,
        agents=True,
        mcp=True,
        hooks=True,
        offline=True,
        home=home,
        which=lambda _cmd: None,
    )
    assert len(network_calls) == 0
    assert report["token"]["status"] == "skipped_offline"
    assert "agents" in report
    assert "mcp" in report
    assert "hooks" in report
    assert report["mcp"]["handshake_ok"] is True
    assert report["mcp"]["tool_count"] == 11
    # Strictly JSON serializable
    json.dumps(report)


def test_diagnose_agents_hooks_jsonc_and_commented_toml(tmp_path: Path):
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()

    # JSONC hook config returns jsonc_manual instead of invalid_json.
    claude_cfg = root / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    claude_cfg.write_text('{\n  // user comment\n  "hooks": {}\n}\n', encoding="utf-8")

    # Commented-out TOML line is ignored.
    codex_cfg = root / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text('# [mcp_servers.gitlytics]\n# url = "https://api.gitlytics.dev/mcp-oauth"\n', encoding="utf-8")

    results = diagnose_agents(root=root, offline=True, home=home, which=lambda _cmd: None)
    by_agent = {item["agent"]: item for item in results}
    assert by_agent["claude"]["hook_status"] == "jsonc_manual"
    assert by_agent["codex"]["config_status"] == "not_configured"
