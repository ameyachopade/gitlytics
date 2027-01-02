# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for init first-run summary, expected base SHA, local-view flags, and context budget."""

from __future__ import annotations

import io
import json
import math
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _git(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Alice Dev")
    _git(repo_dir, "config", "user.email", "alice@example.org")
    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "core.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _init_args(**overrides):
    values = {
        "agent": "cursor",
        "scope": "project",
        "mode": "local",
        "dry_run": False,
        "non_interactive": True,
        "apply": False,
        "uninstall": False,
        "data_dir": None,
        "toolset": None,
        "as_json": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_init_apply_prints_summary_and_preview_does_not_write(tmp_path: Path, capsys):
    from gitlytics.cli.onboarding import handle_init_command

    repo = _init_repo(tmp_path / "repo")
    preview_args = _init_args(apply=False)
    apply_args = _init_args(apply=True)

    preview_code = handle_init_command(
        preview_args,
        stdin_is_tty=False,
        home=tmp_path / "home",
        cwd=repo,
        which=lambda _c: None,
    )
    preview_out = capsys.readouterr().out
    assert preview_code == 2
    assert not (repo / ".cursor" / "mcp.json").exists()
    assert "Repository:" not in preview_out

    apply_code = handle_init_command(
        apply_args,
        stdin_is_tty=False,
        home=tmp_path / "home",
        cwd=repo,
        which=lambda _c: None,
    )
    apply_out = capsys.readouterr().out
    assert apply_code == 0
    assert (repo / ".cursor" / "mcp.json").is_file()
    assert "Hotspots" in apply_out or "Repository" in apply_out


def test_init_apply_skips_summary_when_directory_is_not_a_git_repo(tmp_path: Path):
    from gitlytics.cli.onboarding import handle_init_command

    root = tmp_path / "plain"
    root.mkdir()
    out = io.StringIO()
    err = io.StringIO()
    code = handle_init_command(
        _init_args(apply=True),
        stdin_is_tty=False,
        out=out,
        err=err,
        home=tmp_path / "home",
        cwd=root,
        which=lambda _c: None,
    )
    text = out.getvalue()
    assert code == 0
    assert (root / ".cursor" / "mcp.json").is_file()
    assert "Repository:" not in text
    assert "Hotspots" not in text


def test_release_check_cli_accepts_expected_base_sha_and_rejects_moved_base(tmp_path: Path):
    from gitlytics.cli.parser import build_parser

    repo = _init_repo(tmp_path / "repo")
    first = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v1.0.0", first)
    (repo / "src" / "core.py").write_text("def compute(x):\n    return x * 3\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second commit")

    parsed = build_parser().parse_args(
        ["release-check", "--path", str(repo), "--expected-base-sha", "deadbeef", "--json"]
    )
    assert parsed.expected_base_sha == "deadbeef"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gitlytics",
            "release-check",
            "--path",
            str(repo),
            "--since-tag",
            "v1.0.0",
            "--expected-base-sha",
            "deadbeef",
            "--require-ready",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["verdict"] == "outdated"


def test_mcp_local_release_check_passes_expected_base_sha(tmp_path: Path):
    from gitlytics.mcp.schemas import LOCAL_TOOL_BY_NAME
    from gitlytics.mcp.server import LocalMcpServer

    repo = _init_repo(tmp_path / "repo")
    first = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v1.0.0", first)
    (repo / "src" / "core.py").write_text("def compute(x):\n    return x * 4\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second commit")

    schema = LOCAL_TOOL_BY_NAME["local_release_check"]["inputSchema"]["properties"]
    assert "expected_base_sha" in schema

    server = LocalMcpServer(allowed_root=repo)
    result = server.call_tool(
        "local_release_check",
        {
            "path": ".",
            "since_tag": "v1.0.0",
            "expected_base_sha": "deadbeef",
        },
    )
    assert result.get("isError") is not True
    payload = json.loads(result["content"][0]["text"])
    assert payload["verdict"] == "outdated"
    assert payload.get("expected_base_sha") == "deadbeef"


def test_unused_local_view_flags_are_rejected():
    from gitlytics.cli.parser import build_parser

    parser = build_parser()
    parser.parse_args(["hotspots", "--days", "30", "--json"])
    with pytest.raises(SystemExit):
        parser.parse_args(["hotspots", "--staged"])
    with pytest.raises(SystemExit):
        parser.parse_args(["summary", "--budget", "20"])
    with pytest.raises(SystemExit):
        parser.parse_args(["compare", "--days", "7"])
    parser.parse_args(["context", "--staged", "--budget", "2000", "--json"])
    parser.parse_args(["compare", "--base-ref", "HEAD~1", "--json"])


def test_tiny_context_budget_stays_within_documented_cap(tmp_path: Path):
    from gitlytics.intelligence.context import build_local_context

    repo = _init_repo(tmp_path / "tiny_repo")
    tiny = build_local_context(repo, files=("src/core.py",), budget=20)
    serialized = json.dumps(tiny, separators=(",", ":"), default=str)
    char_cap = int(tiny.get("char_cap") or (4 * tiny.get("token_budget", 20)))
    token_budget = int(tiny.get("token_budget") or 20)
    assert tiny["budget_exceeded"] is True
    assert tiny["truncated"] is True
    assert len(serialized) <= char_cap
    assert tiny["estimated_tokens"] == max(1, math.ceil(len(serialized) / 4.0))
    assert tiny["estimated_tokens"] <= token_budget


def test_release_check_expected_base_sha_exits_nonzero_without_require_ready(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    first = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v1.0.0", first)
    (repo / "src" / "core.py").write_text("def compute(x):\n    return x * 5\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second commit")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gitlytics",
            "release-check",
            "--path",
            str(repo),
            "--since-tag",
            "v1.0.0",
            "--expected-base-sha",
            "deadbeef",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["verdict"] == "outdated"


def test_init_apply_prints_summary_in_subdirectory_and_linked_worktree(tmp_path: Path):
    from gitlytics.cli.onboarding import handle_init_command

    repo = _init_repo(tmp_path / "repo")
    subdir = repo / "src"

    out_sub = io.StringIO()
    err_sub = io.StringIO()
    code_sub = handle_init_command(
        _init_args(apply=True),
        stdin_is_tty=False,
        out=out_sub,
        err=err_sub,
        home=tmp_path / "home",
        cwd=subdir,
        which=lambda _c: None,
    )
    assert code_sub == 0
    assert "Repository:" in out_sub.getvalue()

    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "wt-init", str(worktree))
    out_wt = io.StringIO()
    err_wt = io.StringIO()
    code_wt = handle_init_command(
        _init_args(apply=True),
        stdin_is_tty=False,
        out=out_wt,
        err=err_wt,
        home=tmp_path / "home",
        cwd=worktree,
        which=lambda _c: None,
    )
    assert code_wt == 0
    assert "Repository:" in out_wt.getvalue()


def test_init_apply_skips_summary_when_agent_needs_manual_setup(tmp_path: Path):
    from gitlytics.cli.onboarding import handle_init_command

    repo = _init_repo(tmp_path / "repo")
    out = io.StringIO()
    err = io.StringIO()
    code = handle_init_command(
        _init_args(apply=True, agent="vscode", scope="global"),
        stdin_is_tty=False,
        out=out,
        err=err,
        home=tmp_path / "home",
        cwd=repo,
        which=lambda _c: None,
    )
    assert code == 2
    assert "Repository:" not in out.getvalue()
