# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for MCP 2026-07-28 protocol alignment, tool annotations, progressToken, and local_test_impact."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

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


def _init_sample_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Dev")
    _git(repo_dir, "config", "user.email", "dev@example.org")
    (repo_dir / "src").mkdir()
    (repo_dir / "tests").mkdir()
    (repo_dir / "src" / "math_ops.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (repo_dir / "tests" / "test_math_ops.py").write_text(
        "from src.math_ops import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial")


def test_protocol_version_2026_07_28_and_backward_compatibility(tmp_path: Path):
    from gitlytics.mcp.server import (
        DEFAULT_PROTOCOL_VERSION,
        SUPPORTED_PROTOCOL_VERSIONS,
        LocalMcpServer,
    )

    assert "2026-07-28" in SUPPORTED_PROTOCOL_VERSIONS
    assert DEFAULT_PROTOCOL_VERSION == "2025-06-18"

    server = LocalMcpServer(data_dir=str(tmp_path))

    resp_2026 = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2026-07-28"},
        }
    )
    assert resp_2026["result"]["protocolVersion"] == "2026-07-28"

    resp_2025 = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    assert resp_2025["result"]["protocolVersion"] == "2025-06-18"


def test_tools_list_sorted_explicit_annotations_and_no_token_args(tmp_path: Path):
    from gitlytics.mcp.server import LocalMcpServer

    server = LocalMcpServer(data_dir=str(tmp_path))
    resp = server.handle_message({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]

    assert names == sorted(names)
    assert "local_test_impact" in names

    by_name = {t["name"]: t for t in tools}
    for name, tool in by_name.items():
        ann = tool.get("annotations")
        assert isinstance(ann, dict), f"{name} missing annotations"
        for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert isinstance(ann.get(key), bool), f"{name}.annotations.{key} must be bool"
        props = tool["inputSchema"].get("properties", {})
        assert not any("token" in k.lower() for k in props), f"{name} exposes token arg"

    assert by_name["local_sync_archive"]["annotations"] == {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    }
    for net_ro in ("local_fetch_traffic", "local_star_history"):
        assert by_name[net_ro]["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        }
    for local_ro in (
        "local_vault_summary",
        "local_query_csv_vault",
        "local_repo_analyze",
        "local_gate_check",
        "local_release_check",
        "local_repo_audit",
        "local_test_impact",
        "local_widget_embed",
    ):
        assert by_name[local_ro]["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }


def test_local_test_impact_execution_validation_and_containment(tmp_path: Path):
    from gitlytics.mcp.intelligence_tools import local_test_impact
    from gitlytics.mcp.schemas import LocalMcpToolError
    from gitlytics.mcp.server import LocalMcpServer

    workspace = tmp_path / "ws"
    repo = workspace / "demo"
    _init_sample_repo(repo)

    res = local_test_impact(
        path="demo",
        files=["src/math_ops.py"],
        days=30,
        max_tests=20,
        allowed_root=workspace,
    )
    assert res["repo_name"] == "demo"
    assert res["impacted_count"] >= 1
    assert any(t["path"] == "tests/test_math_ops.py" for t in res["impacted_tests"])
    assert res["meta"] == {
        "source": "local_git",
        "window_days": 30,
        "response_format": "detailed",
        "truncated": False,
    }

    # Bool rejected for integer args
    with pytest.raises(LocalMcpToolError) as exc_info:
        local_test_impact(path="demo", days=True, allowed_root=workspace)  # type: ignore[arg-type]
    assert exc_info.value.code == "invalid_arguments"

    # Path escape rejected
    with pytest.raises(LocalMcpToolError) as exc_escape:
        local_test_impact(path="../outside", allowed_root=workspace)
    assert exc_escape.value.code == "path_outside_workspace"

    # Wired into server.call_tool
    server = LocalMcpServer(data_dir=str(tmp_path / "data"), allowed_root=workspace)
    call_res = server.call_tool(
        "local_test_impact",
        {"path": "demo", "files": ["src/math_ops.py"]},
    )
    assert call_res["isError"] is False
    parsed = json.loads(call_res["content"][0]["text"])
    assert parsed["impacted_count"] >= 1


def test_stdio_progress_token_notifications_and_cacheable_resources(tmp_path: Path):
    from gitlytics.mcp.server import LocalMcpServer, run_stdio_server

    workspace = tmp_path / "ws"
    repo = workspace / "demo"
    _init_sample_repo(repo)

    req_lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "local_test_impact",
                    "arguments": {"path": "demo", "files": ["src/math_ops.py"]},
                    "_meta": {"progressToken": "tok-42"},
                },
            }
        ),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "resources/list"}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "gitlytics://local/files"},
            }
        ),
    ]
    stdin_buf = io.StringIO("\n".join(req_lines) + "\n")
    stdout_buf = io.StringIO()

    run_stdio_server(
        data_dir=str(tmp_path / "vault"),
        allowed_root=workspace,
        stdin=stdin_buf,
        stdout=stdout_buf,
    )

    frames = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    progress_frames = [f for f in frames if f.get("method") == "notifications/progress"]
    assert len(progress_frames) >= 2
    for pf in progress_frames:
        assert pf["jsonrpc"] == "2.0"
        assert pf["params"]["progressToken"] == "tok-42"
        assert pf["params"]["total"] == 100
        assert isinstance(pf["params"]["progress"], (int, float))

    resp_1 = next(f for f in frames if f.get("id") == 1)
    assert resp_1["result"]["isError"] is False

    resp_2 = next(f for f in frames if f.get("id") == 2)
    for res_def in resp_2["result"]["resources"]:
        assert res_def["annotations"] == {"cacheable": True, "maxAgeSeconds": 60}
        assert res_def["_meta"] == {"cacheable": True, "ttlSeconds": 60}

    resp_3 = next(f for f in frames if f.get("id") == 3)
    assert resp_3["result"]["_meta"] == {"cacheable": True, "ttlSeconds": 60}

    # Verify invalid bool progressToken does NOT emit progress frames
    server = LocalMcpServer(data_dir=str(tmp_path / "vault"), allowed_root=workspace)
    emitted: list[dict] = []
    server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "local_vault_summary",
                "arguments": {},
                "_meta": {"progressToken": True},
            },
        },
        notify=emitted.append,
    )
    assert emitted == []


def test_remediation_gitdir_escape_progress_all_tools_lockdown_and_token_bounds(tmp_path: Path):
    from gitlytics.mcp.intelligence_tools import local_test_impact
    from gitlytics.mcp.schemas import LocalMcpToolError
    from gitlytics.mcp.server import (
        LOCKDOWN_REDACTED_MARKER,
        LocalMcpServer,
        _apply_lockdown,
    )

    # 1. .git file pointing outside allowed_root must be rejected
    outside = tmp_path / "outside_gitdir"
    _init_sample_repo(outside)
    workspace = tmp_path / "ws"
    fake_repo = workspace / "fake"
    fake_repo.mkdir(parents=True)
    (fake_repo / ".git").write_text(f"gitdir: {outside / '.git'}\n", encoding="utf-8")

    with pytest.raises(LocalMcpToolError) as exc_gitdir:
        local_test_impact(path="fake", allowed_root=workspace)
    assert exc_gitdir.value.code == "path_outside_workspace"

    # 2. progress=100 emitted for ALL tools (e.g. local_vault_summary) with no duplicate 100
    server = LocalMcpServer(data_dir=str(tmp_path / "vault"), allowed_root=workspace)
    events: list[dict] = []
    server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {
                "name": "local_vault_summary",
                "arguments": {},
                "_meta": {"progressToken": "p-vault"},
            },
        },
        notify=events.append,
    )
    progress_vals = [e["params"]["progress"] for e in events]
    assert progress_vals == [10, 100]

    # 3. Oversized string and int progressTokens are ignored
    for bad_tok in ("x" * 257, 2**63):
        bad_events: list[dict] = []
        server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "local_vault_summary",
                    "arguments": {},
                    "_meta": {"progressToken": bad_tok},
                },
            },
            notify=bad_events.append,
        )
        assert bad_events == []

    # 4. Lockdown redacts suggested_commands and warning
    scrubbed = _apply_lockdown(
        {
            "suggested_commands": ["pytest -- tests/test_a.py"],
            "test_deletion_guard": {
                "triggered": True,
                "warning": "Untrusted note from repo",
            },
        }
    )
    assert scrubbed["suggested_commands"] == [LOCKDOWN_REDACTED_MARKER]
    assert scrubbed["test_deletion_guard"]["warning"] == LOCKDOWN_REDACTED_MARKER


def test_format_result_profiles_retain_mandatory_blockers_and_raise_when_budget_too_small():
    from gitlytics.mcp.schemas import LocalMcpToolError, format_result

    payload = {
        "decision": "block",
        "blockers": ["Forbidden import cycle detected in src/core.py"],
        "risk_level": "high",
        "omissions": ["binary_file.bin"],
        "sources": ["src/core.py"],
        "coverage": {"window_days": 90, "truncated": False},
        "next_cursor": "cur-123",
        "revision": "abc1234",
        "supporting_rows": [{"file": f"src/f{i}.py", "churn": i} for i in range(50)],
        "meta": {"source": "local_git", "truncated": False},
    }

    minimal = format_result(payload, profile="minimal")
    assert minimal["blockers"] == payload["blockers"]
    assert minimal["decision"] == "block"
    assert "supporting_rows" not in minimal

    custom = format_result(payload, profile="custom", fields=("decision", "revision"))
    assert custom["decision"] == "block"
    assert custom["revision"] == "abc1234"
    assert custom["blockers"] == payload["blockers"]

    budgeted = format_result(payload, profile="detailed", budget=320)
    assert budgeted["blockers"] == payload["blockers"]
    assert budgeted["meta"]["truncated"] is True
    assert "omissions" in budgeted
    assert any(
        str(item).startswith(("budget_trimmed:", "budget_trimmed_count:"))
        for item in budgeted["omissions"]
    )
    assert len(json.dumps(budgeted, separators=(",", ":"), default=str)) <= 320

    # With room for explicit omission keys, exact budget_trimmed:<key> entries are preserved.
    budgeted_explicit = format_result(payload, profile="detailed", budget=400)
    assert "budget_trimmed:supporting_rows" in budgeted_explicit["omissions"]
    assert len(json.dumps(budgeted_explicit, separators=(",", ":"), default=str)) <= 400

    with pytest.raises(LocalMcpToolError) as exc_info:
        format_result(payload, profile="minimal", budget=10)
    assert exc_info.value.code == "response_budget_exceeded"


def test_local_repo_analyze_token_budget_and_format_result_routing(tmp_path: Path):
    import subprocess
    from gitlytics.mcp.intelligence_tools import local_repo_analyze

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # Default analyze (repo mode) routes through format_result (minimal drops hotspots).
    minimal_repo = local_repo_analyze(
        path=str(repo),
        action="analyze",
        response_format="minimal",
        allowed_root=tmp_path,
    )
    assert minimal_repo["meta"]["response_format"] == "minimal"
    assert "hotspots" not in minimal_repo

    # Risk mode also routes through format_result.
    minimal_risk = local_repo_analyze(
        path=str(repo),
        action="analyze",
        files=["app.py"],
        response_format="minimal",
        allowed_root=tmp_path,
    )
    assert minimal_risk["meta"]["response_format"] == "minimal"
    assert "risk_level" in minimal_risk
    assert "file_profiles" not in minimal_risk

    # Token budget=200 (=800 chars) succeeds across all actions without false overflow.
    for action in ("analyze", "context", "ownership", "compare", "workspace_summary"):
        res = local_repo_analyze(
            path=str(repo),
            action=action,
            budget=200,
            allowed_root=tmp_path,
        )
        assert len(json.dumps(res, separators=(",", ":"), default=str)) <= 800, action
