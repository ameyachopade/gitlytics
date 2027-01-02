# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for local MCP context prompts, extended actions, diagnostics, and security policies."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Dev",
        "GIT_AUTHOR_EMAIL": "dev@example.org",
        "GIT_COMMITTER_NAME": "Dev",
        "GIT_COMMITTER_EMAIL": "dev@example.org",
    }
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Dev")
    _git(repo_dir, "config", "user.email", "dev@example.org")
    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def test_local_mcp_prompts_include_six_new_context_prompts_and_preserve_aliases(tmp_path: Path):
    from gitlytics.mcp.server import LocalMcpServer

    server = LocalMcpServer(data_dir=str(tmp_path / "vault"), allowed_root=tmp_path)
    resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
    assert resp is not None
    prompt_names = {p["name"] for p in resp["result"]["prompts"]}

    for required_prompt in (
        "understand_repository",
        "prepare_commit",
        "explain_changes",
        "recommend_tests",
        "investigate_hotspot",
        "prepare_release",
    ):
        assert required_prompt in prompt_names
        got = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "prompts/get",
                "params": {"name": required_prompt, "arguments": {"path": "."}},
            }
        )
        assert got is not None and "result" in got
        assert got["result"]["messages"][0]["content"]["text"]

    # Legacy prompts remain callable.
    for legacy_prompt in ("pre_commit_guard", "release_readiness_audit"):
        got = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "prompts/get",
                "params": {"name": legacy_prompt, "arguments": {"path": "."}},
            }
        )
        assert got is not None and "result" in got


def test_local_mcp_extended_actions_context_ownership_compare_workspace_and_vault_status(
    tmp_path: Path,
):
    from gitlytics.mcp.server import LocalMcpServer

    ws = tmp_path / "ws"
    repo = _init_repo(ws / "demo")
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "traffic_2026-06.csv").write_text(
        "date,repository,views,unique_visitors,clones,unique_cloners\n"
        "2026-06-15,acme/demo,10,5,2,1\n",
        encoding="utf-8",
    )

    server = LocalMcpServer(data_dir=str(vault), allowed_root=ws)

    for action in ("context", "ownership", "compare", "workspace_summary"):
        res = server.call_tool("local_repo_analyze", {"path": "demo", "action": action})
        assert res["isError"] is False, f"action={action} failed: {res}"

    v_status = server.call_tool("local_vault_summary", {"action": "vault_status"})
    assert v_status["isError"] is False
    sc = v_status["structuredContent"]
    assert sc["files_count"] == 1
    assert "schema_versions" in sc
    assert "missing_dates_count" in sc
    assert "identical_duplicates_count" in sc
    assert "conflicts_count" in sc
    assert "invalid_rows_count" in sc


def test_mcp_diagnostic_command_formats_text_and_json_differently(tmp_path: Path, capsys):
    from gitlytics.mcp.diagnostics import handle_mcp_diagnostic_command

    args_text = SimpleNamespace(data_dir=str(tmp_path), allowed_root=None, as_json=False)
    assert handle_mcp_diagnostic_command("check", args_text) == 0
    text_out = capsys.readouterr().out

    args_json = SimpleNamespace(data_dir=str(tmp_path), allowed_root=None, as_json=True)
    assert handle_mcp_diagnostic_command("check", args_json) == 0
    json_out = capsys.readouterr().out

    parsed = json.loads(json_out)
    assert parsed["ok"] is True
    assert text_out.strip() != json_out.strip()


def test_mcp_readonly_lockdown_cursor_context_and_hostile_path_guards(tmp_path: Path):
    from gitlytics.mcp.server import LocalMcpServer, run_stdio_server

    ws = tmp_path / "ws"
    _init_repo(ws / "demo")
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "traffic_2026-06.csv").write_text(
        "date,repository,views,unique_visitors,clones,unique_cloners\n"
        "2026-06-01,acme/a,10,5,1,1\n"
        "2026-06-02,acme/a,12,6,1,1\n"
        "2026-06-03,acme/b,20,9,2,2\n",
        encoding="utf-8",
    )

    # Readonly blocks mutation
    ro_server = LocalMcpServer(data_dir=str(vault), allowed_root=ws, readonly=True)
    ro_res = ro_server.call_tool("local_sync_archive", {})
    assert ro_res["isError"] is True
    assert ro_res["structuredContent"]["code"] == "readonly_blocked"

    # Cursor from another query context is rejected
    page1 = ro_server.call_tool(
        "local_query_csv_vault",
        {"repo_name": "acme/a", "days": 3650, "granularity": "daily", "limit": 1},
    )
    assert page1["isError"] is False
    cursor = page1["structuredContent"]["next_cursor"]
    assert cursor
    wrong_ctx = ro_server.call_tool(
        "local_query_csv_vault",
        {"repo_name": "acme/b", "days": 3650, "granularity": "daily", "limit": 1, "cursor": cursor},
    )
    assert wrong_ctx["isError"] is True
    assert wrong_ctx["structuredContent"]["code"] == "invalid_cursor"

    # Hostile path rejected
    hostile = ro_server.call_tool("local_repo_analyze", {"path": "../../etc", "action": "context"})
    assert hostile["isError"] is True
    assert hostile["structuredContent"]["code"] == "path_outside_workspace"

    # Stdin closure exits cleanly and emits only standalone JSON-RPC frames
    out = io.StringIO()
    run_stdio_server(
        data_dir=str(vault),
        allowed_root=ws,
        stdin=io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"),
        stdout=out,
    )
    lines = [ln for ln in out.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["id"] == 1


def test_mcp_diagnostics_check_list_capabilities_and_diagnose(tmp_path: Path):
    from gitlytics.mcp.diagnostics import (
        run_mcp_capabilities,
        run_mcp_check,
        run_mcp_diagnose,
        run_mcp_list_tools,
    )

    ws = tmp_path / "ws"
    _init_repo(ws / "demo")

    chk = run_mcp_check(data_dir=tmp_path / "vault", allowed_root=ws)
    assert chk["ok"] is True
    assert chk["readonly_enforced"] is True
    assert chk["tool_count"] == 11

    listed = run_mcp_list_tools(data_dir=tmp_path / "vault", allowed_root=ws)
    assert len(listed["tools"]) == 11

    caps = run_mcp_capabilities(data_dir=tmp_path / "vault", allowed_root=ws)
    assert "tools" in caps["capabilities"]
    assert "prompts" in caps["capabilities"]
    assert "resources" in caps["capabilities"]

    diag = run_mcp_diagnose(data_dir=tmp_path / "vault", allowed_root=ws)
    assert diag["ok"] is True
    assert diag["stdout_clean"] is True
