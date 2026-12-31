# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for offline local context builder, path containment, budget truncation, and local views."""

from __future__ import annotations

import json
import math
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
    (repo_dir / "tests").mkdir()
    (repo_dir / "src" / "core.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    (repo_dir / "tests" / "test_core.py").write_text(
        "from src.core import compute\n\ndef test_compute():\n    assert compute(2) == 4\n",
        encoding="utf-8",
    )
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def test_build_local_context_enforces_path_containment_and_budget_truncation(tmp_path: Path):
    from gitlytics.intelligence.context import build_local_context

    repo = _init_repo(tmp_path / "repo")
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")

    # Normal budget: excludes outside_root path and populates context cleanly.
    full = build_local_context(
        repo,
        files=("src/core.py", "../outside.py", str(outside)),
        budget=4000,
    )
    paths = full["target_files"]
    assert "../outside.py" not in paths
    assert str(outside) not in paths
    assert "src/core.py" in paths
    assert full["token_budget"] == 4000
    assert isinstance(full["estimated_tokens"], int)
    assert "reasons" in full
    assert "sources" in full
    assert "warnings" in full
    assert "suggested_test_commands" in full

    # Reduced budget: sets truncated=True while retaining mandatory blockers and warnings.
    small = build_local_context(
        repo,
        files=("src/core.py",),
        budget=40,
    )
    assert small["truncated"] is True
    assert "blockers" in small
    assert "reasons" in small
    assert "sources" in small
    assert "warnings" in small
    assert "suggested_test_commands" in small


def test_build_local_context_handles_empty_repo_and_detached_head(tmp_path: Path):
    from gitlytics.intelligence.context import build_local_context

    # Empty repo (no commits)
    empty_repo = tmp_path / "empty"
    empty_repo.mkdir()
    _git(empty_repo, "init", "--template=")
    res_empty = build_local_context(empty_repo, budget=1000)
    assert res_empty["repo_name"] == "empty"
    assert isinstance(res_empty["warnings"], list)

    # Detached HEAD
    repo = _init_repo(tmp_path / "detached")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "--detach", sha)
    res_detached = build_local_context(repo, files=("src/core.py",), budget=1000)
    assert res_detached["repo_name"] == "detached"
    assert "src/core.py" in res_detached["target_files"]


def test_render_local_view_and_cli_handlers_emit_valid_json(tmp_path: Path, capsys):
    from gitlytics.cli.local_views import (
        handle_changes_command,
        handle_compare_command,
        handle_context_command,
        handle_coupling_command,
        handle_explain_risk_command,
        handle_hotspots_command,
        handle_ownership_command,
        handle_summary_command,
        render_local_view,
    )
    from gitlytics.intelligence.context import build_local_context

    repo = _init_repo(tmp_path / "views_repo")
    ctx = build_local_context(repo, files=("src/core.py",), budget=2000)

    json_out = render_local_view(ctx, output="json")
    assert json.loads(json_out)["repo_name"] == "views_repo"
    assert "views_repo" in render_local_view(ctx, output="markdown")
    assert "views_repo" in render_local_view(ctx, output="text")

    for handler in (
        handle_context_command,
        handle_explain_risk_command,
        handle_changes_command,
        handle_hotspots_command,
        handle_ownership_command,
        handle_coupling_command,
        handle_compare_command,
        handle_summary_command,
    ):
        args = SimpleNamespace(
            path=str(repo),
            files=["src/core.py"],
            staged=False,
            base_ref=None,
            head_ref="HEAD",
            days=30,
            budget=2000,
            as_json=True,
            output="json",
        )
        rc = handler(args)
        assert rc == 0
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert isinstance(parsed, dict)


def test_build_local_context_marks_budget_exceeded_on_tiny_budget(tmp_path: Path):
    from gitlytics.intelligence.context import build_local_context

    repo = _init_repo(tmp_path / "tiny_budget_repo")

    full = build_local_context(repo, files=("src/core.py",), budget=4000)
    assert full["truncated"] is False
    assert full["budget_exceeded"] is False
    full_serialized_len = len(json.dumps(full, separators=(",", ":"), default=str))
    assert full["estimated_tokens"] == max(1, math.ceil(full_serialized_len / 4.0))

    tiny = build_local_context(repo, files=("src/core.py",), budget=20)
    assert tiny["truncated"] is True
    assert tiny["budget_exceeded"] is True
    assert "mandatory_exceeds_char_cap" in tiny["omissions"]
    assert any("char_cap" in w for w in tiny["warnings"])
    tiny_serialized_len = len(json.dumps(tiny, separators=(",", ":"), default=str))
    assert tiny["estimated_tokens"] == max(1, math.ceil(tiny_serialized_len / 4.0))
    assert tiny["estimated_tokens"] > tiny["token_budget"]
    for key in (
        "repo_name",
        "blockers",
        "reasons",
        "sources",
        "warnings",
        "suggested_test_commands",
    ):
        assert key in tiny
