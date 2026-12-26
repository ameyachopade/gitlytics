"""Contract tests for modular local MCP schemas, outputSchema, risk-gate mode, and meta envelope."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gitlytics.mcp.intelligence_tools import local_analyze_repo
from gitlytics.mcp.schemas import (
    LOCAL_PROMPT_DEFINITIONS,
    LOCAL_TOOL_ALLOWED_ARGS,
    LOCAL_TOOL_DEFINITIONS,
)
from gitlytics.mcp.server import LocalMcpServer
from gitlytics.mcp.vault_tools import query_csv_vault
from gitlytics.mcp.widget_tools import build_widget_embed


def _git_commit(
    repo_dir: Path,
    files: dict[str, str],
    *,
    author: str = "Alice",
    email: str = "alice@example.com",
    message: str = "commit",
    commit_dt: datetime | None = None,
) -> None:
    for rel_path, content in files.items():
        target = repo_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo_dir), "add", "--", rel_path], check=True, capture_output=True)

    dt = commit_dt or datetime.now(timezone.utc)
    iso = dt.astimezone(timezone.utc).isoformat()
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = iso
    env["GIT_COMMITTER_DATE"] = iso
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "-c",
            f"user.name={author}",
            "-c",
            f"user.email={email}",
            "commit",
            "-m",
            message,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def test_every_local_mcp_tool_declares_input_and_output_schema_without_tokens():
    assert len(LOCAL_TOOL_DEFINITIONS) == 11
    assert len(LOCAL_PROMPT_DEFINITIONS) >= 4
    assert len(LOCAL_TOOL_ALLOWED_ARGS) == 11

    server = LocalMcpServer()
    resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = resp["result"]["tools"]
    assert len(tools) == 11
    for tool in tools:
        assert "inputSchema" in tool and tool["inputSchema"]["type"] == "object"
        assert "outputSchema" in tool and tool["outputSchema"]["type"] == "object"
        props = tool["inputSchema"].get("properties", {})
        assert "token" not in props
        assert "github_token" not in props
        assert "api_key" not in props


def test_local_analyze_repo_risk_gate_concise_mode_is_compact_with_meta(tmp_path: Path, monkeypatch):
    repo_dir = tmp_path / "coupled-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    (repo_dir / ".gitlytics.yml").write_text(
        "rules:\n"
        "  - id: auth-check\n"
        "    pattern: app/auth/**\n"
        "    severity: high\n"
        "    message: Verify auth tests before editing.\n",
        encoding="utf-8",
    )

    now = datetime.now(timezone.utc)
    for idx in range(4):
        _git_commit(
            repo_dir,
            {
                "app/auth/session.py": f"SESSION = {idx}\n",
                "app/auth/token.py": f"TOKEN = {idx}\n",
                "README.md": f"# Doc {idx}\n",
            },
            author="Alice",
            email="alice@example.com",
            message=f"Update auth {idx}",
            commit_dt=now - timedelta(days=6 - idx),
        )

    monkeypatch.chdir(tmp_path)
    server = LocalMcpServer()
    res = server.call_tool(
        "analyze_local_repo",
        {
            "path": "coupled-repo",
            "days": 30,
            "files": ["app/auth/session.py"],
            "bucket_filter": "source_code",
            "profile_mode": "solo_oss",
            "response_format": "concise",
        },
    )
    assert res["isError"] is False
    text = res["content"][0]["text"]
    assert len(text) < 2500

    sc = res["structuredContent"]
    assert sc["risk_level"] == "high"
    assert sc["missing_cochange_files"][0]["file"] == "app/auth/token.py"
    assert sc["matched_rules"][0]["id"] == "auth-check"
    assert "meta" in sc
    assert sc["meta"]["response_format"] == "concise"
    assert sc["meta"]["window_days"] == 30

    # Detailed repo analysis also returns compact top-level meta envelope
    full_res = server.call_tool(
        "analyze_local_repo",
        {
            "path": "coupled-repo",
            "days": 30,
            "response_format": "detailed",
        },
    )
    assert full_res["isError"] is False
    full_sc = full_res["structuredContent"]
    assert full_sc["meta"]["response_format"] == "detailed"
    assert full_sc["health_score_breakdown"]["profile_mode"] == "solo_oss"
    assert callable(local_analyze_repo)


def test_modular_vault_and_widget_tools_expose_meta_and_embeds(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    sample_date = datetime.now(timezone.utc).date() - timedelta(days=3)
    (tmp_path / f"traffic_{sample_date.strftime('%Y-%m')}.csv").write_text(
        "date,repo,views,unique_visitors,clones,unique_cloners\n"
        f"{sample_date.isoformat()},ameyachopade/gitlytics,120,60,15,10\n",
        encoding="utf-8",
    )
    vault_data = query_csv_vault(tmp_path, days=30, granularity="summary")
    assert vault_data["summary"]["total_views"] == 120
    assert vault_data["meta"]["source"] == "local_csv_vault"
    assert vault_data["meta"]["files_read"] == 1

    embed = build_widget_embed(
        api_base="https://api.gitlytics.dev",
        kind="tech_badge",
        slug="python",
        theme="gitlytics-dark",
        variant="clay",
    )
    assert "/api/badge/tech.svg?" in embed["url"]
    assert json.loads(json.dumps(embed))["kind"] == "tech_badge"
