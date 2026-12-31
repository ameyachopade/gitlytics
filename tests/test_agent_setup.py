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


# ---------------------------------------------------------------------------
# Reversible onboarding: plan_setup / apply_setup / JSONC / scope isolation
# ---------------------------------------------------------------------------


def test_plan_and_apply_setup_reversible_idempotent_and_stale_digest_refused(tmp_path: Path):
    from gitlytics.cli.onboarding import apply_setup, compute_plan_digest, plan_setup

    root = tmp_path / "my project"
    home = tmp_path / "fake home"
    root.mkdir()
    home.mkdir()

    # Seed an existing sibling MCP server in project-scoped Cursor config.
    cursor_cfg = root / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    cursor_cfg.write_text(
        json.dumps({"mcpServers": {"sibling": {"url": "https://sibling.example/mcp"}}}, indent=2) + "\n",
        encoding="utf-8",
    )

    plan = plan_setup(root=root, agent="cursor", scope="project", mode="local", data_dir=str(root / "my data"), home=home)
    assert len(plan) == 1
    step = plan[0]
    assert step["agent"] == "cursor"
    assert step["scope"] == "project"
    assert step["action"] == "add"
    assert step["capability_status"] == "supported"
    assert "gitlytics-local" in step["diff_preview"]
    # Project scope must never read or create anything under home.
    assert list(home.iterdir()) == []

    digest = compute_plan_digest(plan)

    # Stale/wrong digest is refused without touching disk.
    with pytest.raises(ValueError, match="digest"):
        apply_setup(plan, expected_digest="0" * 64, apply=True, home=home)
    assert "gitlytics-local" not in cursor_cfg.read_text(encoding="utf-8")

    # Apply with matching digest succeeds, backs up once, and preserves sibling server.
    applied = apply_setup(plan, expected_digest=digest, apply=True, home=home)
    assert len(applied) == 1
    assert applied[0]["changed"] is True
    assert (root / ".cursor" / "mcp.json.gitlytics.bak").exists()
    data = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "sibling" in data["mcpServers"]
    assert "gitlytics-local" in data["mcpServers"]
    assert list(home.iterdir()) == []

    # Second plan + apply is a no-op (changed == 0).
    plan_twice = plan_setup(root=root, agent="cursor", scope="project", mode="local", data_dir=str(root / "my data"), home=home)
    apply_twice = apply_setup(plan_twice, expected_digest=compute_plan_digest(plan_twice), apply=True, home=home)
    assert sum(1 for r in apply_twice if r["changed"]) == 0

    # Target file modified after planning triggers stale-file-digest refusal.
    plan_rm = plan_setup(root=root, agent="cursor", scope="project", mode="local", data_dir=str(root / "my data"), home=home, uninstall=True)
    rm_digest = compute_plan_digest(plan_rm)
    cursor_cfg.write_text(cursor_cfg.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        apply_setup(plan_rm, expected_digest=rm_digest, apply=True, home=home)

    # Fresh uninstall plan removes only the managed entry and keeps sibling intact.
    plan_rm2 = plan_setup(root=root, agent="cursor", scope="project", mode="local", data_dir=str(root / "my data"), home=home, uninstall=True)
    rm_res = apply_setup(plan_rm2, expected_digest=compute_plan_digest(plan_rm2), apply=True, home=home)
    assert rm_res[0]["changed"] is True
    after_rm = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "sibling" in after_rm["mcpServers"]
    assert "gitlytics-local" not in after_rm["mcpServers"]


def test_plan_setup_preserves_jsonc_and_malformed_json_byte_for_byte(tmp_path: Path):
    from gitlytics.cli.onboarding import apply_setup, compute_plan_digest, plan_setup

    root = tmp_path / "proj"
    root.mkdir()
    # 1. JSONC comment inside .json file
    cursor_cfg = root / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    jsonc_text = '{\n  // keep this comment\n  "mcpServers": {}\n}\n'
    cursor_cfg.write_text(jsonc_text, encoding="utf-8")

    plan = plan_setup(root=root, agent="cursor", scope="project", mode="local", home=tmp_path / "home")
    assert plan[0]["action"] == "manual"
    assert plan[0]["before_preview"] == plan[0]["after_preview"]
    assert plan[0]["manual_instructions"]
    res = apply_setup(plan, expected_digest=compute_plan_digest(plan), apply=True, home=tmp_path / "home")
    assert res[0]["status"] == "manual"
    assert res[0]["changed"] is False
    assert cursor_cfg.read_text(encoding="utf-8") == jsonc_text

    # 2. OpenCode .jsonc sibling file
    oc_jsonc = root / "opencode.jsonc"
    oc_text = '{\n  /* block comment */\n  "mcp": { "servers": {} }\n}\n'
    oc_jsonc.write_text(oc_text, encoding="utf-8")
    oc_plan = plan_setup(root=root, agent="opencode", scope="project", mode="local", home=tmp_path / "home")
    assert oc_plan[0]["action"] == "manual"
    assert oc_plan[0]["before_preview"] == oc_plan[0]["after_preview"]
    oc_res = apply_setup(oc_plan, expected_digest=compute_plan_digest(oc_plan), apply=True, home=tmp_path / "home")
    assert oc_res[0]["status"] == "manual"
    assert oc_jsonc.read_text(encoding="utf-8") == oc_text


def test_host_capabilities_and_opencode_plugin_template(tmp_path: Path):
    from gitlytics.cli.agent_adapters import HOST_CAPABILITIES, get_host_capability
    from gitlytics.cli.onboarding import install_opencode_plugin, uninstall_opencode_plugin
    from gitlytics.integrations import OPENCODE_PLUGIN_TEMPLATE_PATH, read_opencode_plugin_template

    for host in (
        "opencode",
        "claude",
        "codex",
        "cursor",
        "antigravity",
        "copilot",
        "vscode",
        "windsurf",
        "gemini-cli",
        "cline",
        "roo-code",
    ):
        assert host in HOST_CAPABILITIES
        cap = get_host_capability(host)
        assert cap["capability_status"] in ("supported", "manual", "unsupported")

    # Accurate pre-edit vs post-edit hook capabilities
    assert get_host_capability("claude")["hooks"]["pre_edit"] is True
    assert get_host_capability("codex")["hooks"]["pre_edit"] is True
    assert get_host_capability("cursor")["hooks"]["post_edit"] is True
    assert get_host_capability("cursor")["hooks"]["pre_edit"] is False
    assert get_host_capability("nonexistent-client")["capability_status"] == "unsupported"

    # OpenCode V2 local plugin template exists, stores no secrets, installs & uninstalls cleanly
    assert OPENCODE_PLUGIN_TEMPLATE_PATH.is_file()
    tpl = read_opencode_plugin_template()
    assert "gitlytics" in tpl.lower()
    assert "authorization" not in tpl.lower()

    root = tmp_path / "oc proj"
    root.mkdir()
    preview = install_opencode_plugin(root, apply=False)
    assert preview["status"] == "preview"
    assert not (root / ".opencode" / "plugins" / "gitlytics.ts").exists()

    installed = install_opencode_plugin(root, apply=True)
    assert installed["status"] == "installed"
    assert (root / ".opencode" / "plugins" / "gitlytics.ts").is_file()

    removed = uninstall_opencode_plugin(root, apply=True)
    assert removed["status"] == "removed"
    assert not (root / ".opencode" / "plugins" / "gitlytics.ts").exists()


def test_handle_init_command_requires_apply_in_non_interactive_mode(tmp_path: Path):
    from gitlytics.cli.onboarding import handle_init_command

    root = tmp_path / "proj"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()

    out = io.StringIO()
    err = io.StringIO()
    args = SimpleNamespace(
        agent="cursor",
        scope="project",
        mode="local",
        dry_run=False,
        non_interactive=True,
        apply=False,
        uninstall=False,
        data_dir=str(root / "data"),
        toolset=None,
        as_json=True,
    )
    code = handle_init_command(args, stdin_is_tty=False, out=out, err=err, home=home, cwd=root, which=lambda _c: None)
    assert code == 2
    assert not (root / ".cursor" / "mcp.json").exists()
    payload = json.loads(out.getvalue())
    assert payload["applied"] is False
    assert payload["plan_digest"]

    out2 = io.StringIO()
    args.apply = True
    code2 = handle_init_command(args, stdin_is_tty=False, out=out2, err=err, home=home, cwd=root, which=lambda _c: None)
    assert code2 == 0
    assert (root / ".cursor" / "mcp.json").is_file()
    payload2 = json.loads(out2.getvalue())
    assert payload2["applied"] is True


def test_onboarding_symlink_ancestor_custom_plugin_guard_uninstall_and_rollback(tmp_path: Path, monkeypatch):
    from gitlytics.cli.onboarding import (
        _is_safe_path,
        apply_setup,
        compute_plan_digest,
        handle_init_command,
        install_opencode_plugin,
        plan_setup,
    )

    root = tmp_path / "proj"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()

    # 1. Intermediate symlinked ancestor segment between root and target is rejected.
    target = root / ".opencode" / "plugins" / "gitlytics.ts"
    target.parent.mkdir(parents=True)
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == root / ".opencode")
    safe, reason = _is_safe_path(target, root=root)
    assert safe is False
    assert "symlink" in (reason or "").lower()

    # 2. _plan_single_agent checks _is_safe_path BEFORE read_bytes on jsonc_sibling and target_path.
    oc_jsonc = root / "opencode.jsonc"
    oc_jsonc.write_text('{"mcp": {}}\n', encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == oc_jsonc)
    read_called = []
    real_read_bytes = Path.read_bytes

    def _spy_read_bytes(self):
        if self == oc_jsonc:
            read_called.append(self)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _spy_read_bytes)
    plan_oc = plan_setup(root=root, agent="opencode", scope="project", mode="local", home=home)
    assert read_called == []
    assert plan_oc[0]["action"] == "manual"
    monkeypatch.undo()
    oc_jsonc.unlink()

    # 3. install_opencode_plugin never overwrites a user-customized gitlytics.ts without managed marker.
    custom_plugin = "// user custom plugin\nexport default async () => ({});\n"
    target.write_text(custom_plugin, encoding="utf-8")
    res_skip = install_opencode_plugin(root, apply=True)
    assert res_skip["status"] == "skipped"
    assert target.read_text(encoding="utf-8") == custom_plugin

    # 4. Managed plugin IS removed when uninstall=True via apply_setup for opencode.
    target.unlink()
    inst = install_opencode_plugin(root, apply=True)
    assert inst["status"] == "installed"
    rm_plan = plan_setup(root=root, agent="opencode", scope="project", mode="local", home=home, uninstall=True)
    apply_setup(rm_plan, expected_digest=compute_plan_digest(rm_plan), apply=True, home=home)
    assert not target.exists()

    # 5. Multi-agent rollback on partial failure inside apply_setup.
    cursor_cfg = root / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True, exist_ok=True)
    orig_cursor = '{"mcpServers": {"keep": {"url": "https://keep.example"}}}\n'
    cursor_cfg.write_text(orig_cursor, encoding="utf-8")
    multi_plan = plan_setup(root=root, agent="cursor,claude", scope="project", mode="local", home=home)
    multi_digest = compute_plan_digest(multi_plan)

    import gitlytics.cli.onboarding as ob_mod

    real_write = ob_mod._atomic_write_text
    calls = {"n": 0}

    def _fail_second(path: Path, text: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("Simulated write failure on second agent")
        real_write(path, text)

    monkeypatch.setattr(ob_mod, "_atomic_write_text", _fail_second)
    with pytest.raises(OSError, match="Simulated write failure"):
        apply_setup(multi_plan, expected_digest=multi_digest, apply=True, home=home)
    assert cursor_cfg.read_text(encoding="utf-8") == orig_cursor
    monkeypatch.setattr(ob_mod, "_atomic_write_text", real_write)

    # 6. handle_init_command catches OSError cleanly and returns 1.
    def _raise_os(*args, **kwargs):
        raise OSError("Disk full")

    monkeypatch.setattr(ob_mod, "apply_setup", _raise_os)
    err = io.StringIO()
    out = io.StringIO()
    args = SimpleNamespace(
        agent="cursor",
        scope="project",
        mode="local",
        dry_run=False,
        non_interactive=True,
        apply=True,
        uninstall=False,
        data_dir=str(root / "data"),
        toolset=None,
        as_json=True,
    )
    assert handle_init_command(args, stdin_is_tty=False, out=out, err=err, home=home, cwd=root, which=lambda _c: None) == 1
    assert "Disk full" in err.getvalue()


def test_opencode_server_ts_rejects_dash_and_nul_target_path():
    from gitlytics.integrations import read_opencode_plugin_template

    tpl = read_opencode_plugin_template()
    assert 'startsWith("-")' in tpl
    assert 'includes("\\0")' in tpl


def test_agent_adapter_guards_empty_command():
    with pytest.raises(ValueError, match="command"):
        ADAPTERS["cursor"].render_snippet(
            ServerEntry(key="gitlytics-local", url=None, command=[]),
            "global",
        )
    with pytest.raises(ValueError, match="command"):
        ADAPTERS["antigravity"].render_snippet(
            ServerEntry(key="gitlytics-local", url=None, command=[]),
            "global",
        )
    with pytest.raises(ValueError, match="command"):
        ADAPTERS["vscode"].render_snippet(
            ServerEntry(key="gitlytics-local", url=None, command=[]),
            "global",
        )
    with pytest.raises(ValueError, match="command"):
        ADAPTERS["claude"]._json_value(
            ServerEntry(key="gitlytics-local", url=None, command=[]),
        )
    with pytest.raises(ValueError, match="command"):
        ADAPTERS["codex"].render_snippet(
            ServerEntry(key="gitlytics-local", url=None, command=[]),
            "project",
        )
