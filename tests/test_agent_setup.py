# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for `gitlytics setup` coding-agent adapters, safe JSON merging, and hint rules."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gitlytics.cli.agent_adapters import (
    ADAPTERS,
    ServerEntry,
    build_server_entry,
    merge_json_server,
    remove_json_server,
)
from gitlytics.cli.agent_setup import maybe_print_hint, run_setup
from gitlytics.cli.parser import build_parser


def _cloud_entry(toolset: str | None = None) -> ServerEntry:
    return build_server_entry(mode="cloud", toolset=toolset, data_dir=None)


def test_build_server_entry_defaults_to_cloud_oauth_url():
    entry = _cloud_entry()
    assert entry.key == "gitlytics"
    assert entry.url == "https://api.gitlytics.dev/mcp-oauth"
    assert entry.command is None


def test_build_server_entry_toolset_uses_x_path():
    entry = _cloud_entry(toolset="security")
    assert entry.key == "gitlytics"
    assert entry.url == "https://api.gitlytics.dev/mcp/x/security"
    assert entry.command is None


def test_build_server_entry_local_mode_handles_spaces_in_data_dir(tmp_path: Path):
    data_dir = tmp_path / "my vault dir"
    entry = build_server_entry(mode="local", toolset=None, data_dir=str(data_dir))
    assert entry.key == "gitlytics-local"
    assert entry.url is None
    assert entry.command == [sys.executable, "-m", "gitlytics", "mcp", "--data-dir", str(data_dir)]


def test_cursor_adapter_adds_entry_to_empty_config(tmp_path: Path):
    home = tmp_path / "home"
    adapter = ADAPTERS["cursor"]
    res = adapter.apply(
        _cloud_entry(),
        scope="global",
        dry_run=False,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert res.status == "added"
    cfg_path = home / ".cursor" / "mcp.json"
    assert res.path == cfg_path
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data == {
        "mcpServers": {
            "gitlytics": {
                "url": "https://api.gitlytics.dev/mcp-oauth",
            }
        }
    }
    assert not any(k in json.dumps(data).lower() for k in ("token", "secret", "authorization", "apikey"))


def test_antigravity_adapter_uses_server_url_key(tmp_path: Path):
    home = tmp_path / "home"
    res = ADAPTERS["antigravity"].apply(
        _cloud_entry(),
        scope="global",
        dry_run=False,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert res.status == "added"
    cfg_path = home / ".gemini" / "config" / "mcp_config.json"
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["gitlytics"] == {"serverUrl": "https://api.gitlytics.dev/mcp-oauth"}


def test_opencode_adapter_nests_under_mcp_servers(tmp_path: Path):
    home = tmp_path / "home"
    res = ADAPTERS["opencode"].apply(
        _cloud_entry(),
        scope="global",
        dry_run=False,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert res.status == "added"
    cfg_path = home / ".config" / "opencode" / "opencode.json"
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data["mcp"]["servers"]["gitlytics"] == {
        "type": "remote",
        "url": "https://api.gitlytics.dev/mcp-oauth",
    }


def test_opencode_adapter_refuses_jsonc_file_with_comments(tmp_path: Path):
    home = tmp_path / "home"
    oc_dir = home / ".config" / "opencode"
    oc_dir.mkdir(parents=True)
    jsonc = oc_dir / "opencode.jsonc"
    original = '{\n  // user comment\n  "mcp": { "servers": {} }\n}\n'
    jsonc.write_text(original, encoding="utf-8")

    res = ADAPTERS["opencode"].apply(
        _cloud_entry(),
        scope="global",
        dry_run=False,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert res.status == "manual"
    assert jsonc.read_text(encoding="utf-8") == original


def test_merge_is_idempotent_and_backup_created_once(tmp_path: Path):
    cfg = tmp_path / "mcp.json"
    cfg.write_text('{"mcpServers": {"other": {"url": "https://other.example/mcp"}}}\n', encoding="utf-8")

    first = merge_json_server(cfg, ("mcpServers",), "gitlytics", {"url": "https://api.gitlytics.dev/mcp-oauth"}, dry_run=False)
    assert first.status == "added"
    bak = tmp_path / "mcp.json.gitlytics.bak"
    assert bak.exists()
    bak_bytes = bak.read_bytes()

    second = merge_json_server(cfg, ("mcpServers",), "gitlytics", {"url": "https://api.gitlytics.dev/mcp-oauth"}, dry_run=False)
    assert second.status == "unchanged"
    assert bak.read_bytes() == bak_bytes
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"]
    assert "gitlytics" in data["mcpServers"]


def test_malformed_json_is_never_overwritten(tmp_path: Path):
    cfg = tmp_path / "mcp.json"
    broken = '{"mcpServers": { // trailing comment or broken'
    cfg.write_text(broken, encoding="utf-8")

    res = merge_json_server(cfg, ("mcpServers",), "gitlytics", {"url": "https://api.gitlytics.dev/mcp-oauth"}, dry_run=False)
    assert res.status == "manual"
    assert cfg.read_text(encoding="utf-8") == broken
    assert not (tmp_path / "mcp.json.gitlytics.bak").exists()


def test_dry_run_writes_nothing(tmp_path: Path):
    cfg = tmp_path / "nested" / "mcp.json"
    res = merge_json_server(cfg, ("mcpServers",), "gitlytics", {"url": "https://api.gitlytics.dev/mcp-oauth"}, dry_run=True)
    assert res.status == "added"
    assert not cfg.exists()
    assert not cfg.parent.exists()


def test_remove_only_matching_entry_leaves_user_edited_alone(tmp_path: Path):
    cfg = tmp_path / "mcp.json"
    exact = {"url": "https://api.gitlytics.dev/mcp-oauth"}
    merge_json_server(cfg, ("mcpServers",), "gitlytics", exact, dry_run=False)

    # Matching entry is removed cleanly.
    rm_ok = remove_json_server(cfg, ("mcpServers",), "gitlytics", exact, dry_run=False)
    assert rm_ok.status == "removed"
    assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"] == {}

    # User-edited entry is preserved.
    edited = {"url": "https://custom.example/mcp", "headers": {"X-Custom": "1"}}
    merge_json_server(cfg, ("mcpServers",), "gitlytics", edited, dry_run=False)
    rm_skip = remove_json_server(cfg, ("mcpServers",), "gitlytics", exact, dry_run=False)
    assert rm_skip.status == "skipped"
    assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["gitlytics"] == edited


def test_cli_adapter_returns_manual_when_binary_missing_even_if_dir_exists(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    assert ADAPTERS["codex"].detect(home=home, which=lambda _cmd: None) is True

    res = ADAPTERS["codex"].apply(
        _cloud_entry(),
        scope="global",
        dry_run=False,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert res.status == "manual"
    assert "codex mcp add" in res.detail


def test_claude_project_scope_writes_dot_mcp_json_without_binary(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    res = ADAPTERS["claude"].apply(
        _cloud_entry(),
        scope="project",
        dry_run=False,
        home=tmp_path / "home",
        cwd=project,
        which=lambda _cmd: None,
    )
    assert res.status == "added"
    data = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["gitlytics"] == {
        "type": "http",
        "url": "https://api.gitlytics.dev/mcp-oauth",
    }


def _make_args(**overrides) -> SimpleNamespace:
    defaults = {
        "command": "setup",
        "target": None,
        "scope": "global",
        "mode": "cloud",
        "toolset": None,
        "yes": False,
        "dry_run": False,
        "print_config": False,
        "uninstall": False,
        "data_dir": "./data",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_setup_non_tty_without_yes_exits_2_and_prints_config(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    out = io.StringIO()
    err = io.StringIO()
    code = run_setup(
        _make_args(target="cursor"),
        stdin_is_tty=False,
        out=out,
        err=err,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert code == 2
    assert "https://api.gitlytics.dev/mcp-oauth" in out.getvalue()
    assert not (home / ".cursor" / "mcp.json").exists()


def test_setup_unknown_target_is_rejected(tmp_path: Path):
    out = io.StringIO()
    err = io.StringIO()
    code = run_setup(
        _make_args(target="nope", yes=True),
        stdin_is_tty=False,
        out=out,
        err=err,
        home=tmp_path / "home",
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert code == 1
    assert "nope" in err.getvalue()


def test_setup_print_config_writes_nothing(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    out = io.StringIO()
    err = io.StringIO()
    code = run_setup(
        _make_args(target="cursor", toolset="security", print_config=True),
        stdin_is_tty=False,
        out=out,
        err=err,
        home=home,
        cwd=tmp_path,
        which=lambda _cmd: None,
    )
    assert code == 0
    assert "https://api.gitlytics.dev/mcp/x/security" in out.getvalue()
    assert not (home / ".cursor" / "mcp.json").exists()


def test_parser_accepts_setup_and_install_mcp_alias():
    parser = build_parser()
    a1 = parser.parse_args(["setup", "--target", "cursor,claude", "--toolset", "security", "--yes"])
    assert a1.command == "setup"
    assert a1.target == "cursor,claude"
    assert a1.toolset == "security"
    assert a1.yes is True

    a2 = parser.parse_args(["install-mcp", "--print-config"])
    assert a2.command == "install-mcp"
    assert a2.print_config is True


def test_hint_prints_once_to_stderr(tmp_path: Path):
    home = tmp_path / "home"
    err = io.StringIO()
    assert maybe_print_hint("doctor", err=err, env={}, home=home, is_tty=True, json_output=False) is True
    assert "gitlytics setup" in err.getvalue()
    assert (home / ".gitlytics" / "hint-shown").exists()

    err2 = io.StringIO()
    assert maybe_print_hint("doctor", err=err2, env={}, home=home, is_tty=True, json_output=False) is False
    assert err2.getvalue() == ""


@pytest.mark.parametrize(
    "command,env,is_tty,json_output",
    [
        ("mcp", {}, True, False),
        ("setup", {}, True, False),
        ("install-mcp", {}, True, False),
        ("doctor", {"GITLYTICS_NO_HINTS": "1"}, True, False),
        ("doctor", {"CI": "true"}, True, False),
        ("doctor", {}, False, False),
        ("doctor", {}, True, True),
    ],
)
def test_hint_silenced_by_env_ci_non_tty_json_and_mcp(
    tmp_path: Path, command: str, env: dict[str, str], is_tty: bool, json_output: bool
):
    home = tmp_path / "home"
    err = io.StringIO()
    assert maybe_print_hint(command, err=err, env=env, home=home, is_tty=is_tty, json_output=json_output) is False
    assert err.getvalue() == ""
    assert not (home / ".gitlytics" / "hint-shown").exists()
