# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""End-to-end offline workflow tests for the local CLI, vault, context builder, and MCP server."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from gitlytics.cli.agent_checks import diagnose_agents
from gitlytics.cli.onboarding import plan_setup
from gitlytics.core.vault_maintenance import inspect_vault
from gitlytics.intelligence.context import build_local_context
from gitlytics.mcp.diagnostics import run_mcp_check
from gitlytics.mcp.server import LocalMcpServer
from gitlytics.mcp.vault_tools import query_csv_vault

SRC_DIR = Path(__file__).resolve().parent.parent / "src"


def _forbid_outbound_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    attempts: list[str] = []

    def _blocked(label: str):
        def _raiser(*args: Any, **kwargs: Any) -> Any:
            attempts.append(label)
            raise AssertionError(f"Offline workflow attempted outbound network call via {label}")

        return _raiser

    monkeypatch.setattr(socket, "create_connection", _blocked("socket.create_connection"))
    monkeypatch.setattr(urllib.request, "urlopen", _blocked("urllib.request.urlopen"))
    import requests

    monkeypatch.setattr(requests.Session, "request", _blocked("requests.Session.request"))
    return attempts


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Test Author",
        "GIT_COMMITTER_EMAIL": "author@example.invalid",
    }
    subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _create_temp_repo(base: Path) -> Path:
    repo = base / "repo_a"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("def greet(name: str) -> str:\n    return f'hello {name}'\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(
        "from src.app import greet\n\ndef test_greet():\n    assert greet('world') == 'hello world'\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Initial commit")
    return repo


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _create_vault_fixture(base: Path) -> tuple[Path, Path, bytes]:
    vault = base / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    csv_path = vault / "traffic_2026-01.csv"
    csv_text = (
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "org-a/repo-a,2026-01-01,10,5,2,1,50,4\n"
        "org-a/repo-a,2026-01-01,10,5,2,1,50,4\n"
        "org-a/repo-a,2026-01-03,20,8,4,2,51,4\n"
        "org-a/repo-a,2026-01-03,25,9,4,2,51,4\n"
    )
    csv_path.write_text(csv_text, encoding="utf-8", newline="\n")
    return vault, csv_path, csv_path.read_bytes()


def test_offline_agent_journey_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    network_attempts = _forbid_outbound_network(monkeypatch)
    repo = _create_temp_repo(tmp_path)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    vault, csv_path, original_bytes = _create_vault_fixture(tmp_path)

    repo_before = _snapshot_tree(repo)
    home_before = _snapshot_tree(fake_home)

    # 1. Read-only setup preview in project scope leaves both repo and user home untouched.
    plan = plan_setup(
        root=repo,
        agent="cursor",
        scope="project",
        mode="local",
        data_dir=str(vault),
        home=fake_home,
    )
    assert len(plan) == 1
    assert plan[0]["agent"] == "cursor"
    assert plan[0]["scope"] == "project"
    assert plan[0]["action"] == "add"
    assert plan[0]["before_preview"] == ""
    assert "gitlytics-local" in plan[0]["after_preview"]
    assert _snapshot_tree(repo) == repo_before
    assert _snapshot_tree(fake_home) == home_before

    # 2. Offline tool discovery reports all 11 local tools and enforces readonly mode.
    check = run_mcp_check(data_dir=vault, allowed_root=repo)
    assert check["ok"] is True
    assert check["tool_count"] == 11
    assert check["readonly_enforced"] is True

    diagnostics = diagnose_agents(
        root=repo,
        offline=True,
        home=fake_home,
        which=lambda _cmd: None,
    )
    by_agent = {entry["agent"]: entry for entry in diagnostics}
    assert by_agent["cursor"]["cloud_check_status"] == "skipped_offline"
    assert by_agent["cursor"]["local_mcp_handshake"]["ok"] is True
    assert by_agent["cursor"]["local_mcp_handshake"]["tool_count"] == 11
    assert _snapshot_tree(repo) == repo_before
    assert _snapshot_tree(fake_home) == home_before

    # 3. Local context stays contained to repo root and handles tiny budgets transparently.
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("do not include\n", encoding="utf-8")

    context = build_local_context(
        repo,
        files=("src/app.py", "../outside.txt", str(outside_file)),
        budget=4000,
    )
    assert context["path"] == str(repo.resolve())
    assert context["target_files"] == ["src/app.py"]
    assert any("outside_root" in item for item in context["omissions"])
    assert context["budget_exceeded"] is False
    assert context["truncated"] is False
    assert "git_history" in context["sources"]
    assert "risk_gate" in context["sources"]

    tiny_context = build_local_context(
        repo,
        files=("src/app.py",),
        budget=20,
    )
    assert tiny_context["truncated"] is True
    assert tiny_context["budget_exceeded"] is True
    tiny_serialized = json.dumps(tiny_context, separators=(",", ":"), default=str)
    tiny_cap = int(tiny_context.get("char_cap") or 80)
    assert len(tiny_serialized) <= tiny_cap

    # 4. Vault inspection and querying are strictly read-only, preserving gaps and flagging conflicts.
    inspection = inspect_vault(vault)
    assert inspection["exists"] is True
    assert inspection["status"] == "needs_attention"
    assert inspection["file_count"] == 1
    assert inspection["missing_dates"]["org-a/repo-a"] == ["2026-01-02"]
    assert len(inspection["identical_duplicates"]) == 1
    assert len(inspection["conflicting_observations"]) == 1
    assert csv_path.read_bytes() == original_bytes

    vault_query = query_csv_vault(
        vault,
        repo_name="org-a/repo-a",
        days=3650,
        granularity="summary",
    )
    assert vault_query["meta"]["source"] == "local_csv_vault"
    assert vault_query["files_read"] == 1
    assert csv_path.read_bytes() == original_bytes

    # 5. Readonly MCP server blocks mutating sync tool cleanly.
    server = LocalMcpServer(data_dir=str(vault), allowed_root=repo, readonly=True)
    blocked = server.call_tool("local_sync_archive", {})
    assert blocked["isError"] is True
    assert blocked["structuredContent"]["code"] == "readonly_blocked"

    # Zero outbound network traffic occurred across the entire offline workflow.
    assert network_attempts == []
    assert _snapshot_tree(repo) == repo_before
    assert _snapshot_tree(fake_home) == home_before


def test_plan_setup_project_scope_preserves_existing_config_bytes(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b"
    fake_home = tmp_path / "home"
    repo.mkdir()
    fake_home.mkdir()

    cfg_path = repo / ".cursor" / "mcp.json"
    cfg_path.parent.mkdir(parents=True)
    before = json.dumps({"mcpServers": {"other": {"url": "https://example.invalid"}}}, indent=2) + "\n"
    cfg_path.write_text(before, encoding="utf-8", newline="\n")
    home_marker = fake_home / ".cursor" / "mcp.json"
    home_marker.parent.mkdir(parents=True)
    home_before = json.dumps({"mcpServers": {}}, indent=2) + "\n"
    home_marker.write_text(home_before, encoding="utf-8", newline="\n")

    plan = plan_setup(
        root=repo,
        agent="cursor",
        scope="project",
        mode="local",
        data_dir=str(repo / "data"),
        home=fake_home,
    )
    assert len(plan) == 1
    assert plan[0]["action"] == "add"
    assert plan[0]["before_preview"] == before
    assert cfg_path.read_text(encoding="utf-8") == before
    assert home_marker.read_text(encoding="utf-8") == home_before

    # Re-previewing after matching config is already present reports before == after and unchanged.
    cfg_path.write_text(plan[0]["after_preview"], encoding="utf-8", newline="\n")
    second_plan = plan_setup(
        root=repo,
        agent="cursor",
        scope="project",
        mode="local",
        data_dir=str(repo / "data"),
        home=fake_home,
    )
    assert second_plan[0]["action"] == "unchanged"
    assert second_plan[0]["before_preview"] == second_plan[0]["after_preview"]
    assert home_marker.read_text(encoding="utf-8") == home_before


def test_base_cli_imports_no_heavy_or_server_dependencies() -> None:
    code = (
        "import json, sys\n"
        "import gitlytics\n"
        "from gitlytics.cli.parser import build_parser\n"
        "from gitlytics.mcp.server import LocalMcpServer\n"
        "parser = build_parser()\n"
        "assert parser.prog == 'gitlytics'\n"
        "server = LocalMcpServer(readonly=True)\n"
        "resp = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})\n"
        "assert len(resp['result']['tools']) == 11\n"
        "blocked = ('pandas', 'numpy', 'fastapi', 'uvicorn')\n"
        "print(json.dumps({name: (name in sys.modules) for name in blocked}))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    out = subprocess.check_output(
        [sys.executable, "-c", code],
        text=True,
        env=env,
        timeout=60,
    )
    loaded = json.loads(out)
    assert loaded == {
        "pandas": False,
        "numpy": False,
        "fastapi": False,
        "uvicorn": False,
    }


def test_local_mcp_readonly_blocks_sync_archive_via_jsonrpc(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    repo = tmp_path / "repo_a"
    vault.mkdir()
    repo.mkdir()

    server = LocalMcpServer(data_dir=str(vault), allowed_root=repo, readonly=True)
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "local_sync_archive", "arguments": {}},
        }
    )
    assert resp is not None
    result = resp["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["code"] == "readonly_blocked"
