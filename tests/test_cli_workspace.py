# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for explicit multi-repo workspace registration, deterministic analysis, and dry-run init."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace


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


def _init_repo(repo_dir: Path, filename: str = "app.py") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Dev")
    _git(repo_dir, "config", "user.email", "dev@example.org")
    (repo_dir / filename).write_text("X = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "init")
    return repo_dir


def test_analyze_workspace_only_reads_registered_roots_with_error_isolation(tmp_path: Path):
    from gitlytics.cli.workspace import analyze_workspace

    repo_a = _init_repo(tmp_path / "repo_a")
    repo_b = _init_repo(tmp_path / "repo_b")
    # Unregistered sibling must NEVER be discovered by silent traversal.
    _init_repo(tmp_path / "unregistered_secret_repo")
    broken_dir = tmp_path / "not_a_git_repo"
    broken_dir.mkdir()

    report = analyze_workspace((repo_b, broken_dir, repo_a), days=30)
    names = [item["repo_name"] for item in report["repositories"]]

    # Sorted deterministic output, only registered roots, no silent sibling traversal.
    assert "unregistered_secret_repo" not in names
    assert names == sorted(names)
    assert len(report["repositories"]) == 3

    by_name = {item["repo_name"]: item for item in report["repositories"]}
    assert by_name["repo_a"]["status"] == "ok"
    assert by_name["repo_b"]["status"] == "ok"
    assert by_name["not_a_git_repo"]["status"] == "error"
    assert report["summary"]["ok_count"] == 2
    assert report["summary"]["error_count"] == 1


def test_workspace_init_defaults_to_dry_run_and_requires_apply_to_write(tmp_path: Path, capsys):
    from gitlytics.cli.workspace import handle_workspace_command

    repo_a = _init_repo(tmp_path / "repo_a")
    cfg_path = tmp_path / "workspace.json"

    # Dry run (default): previews config without writing file.
    rc_preview = handle_workspace_command(
        SimpleNamespace(
            workspace_action="init",
            config=str(cfg_path),
            repos=[str(repo_a)],
            apply=False,
            as_json=True,
        )
    )
    assert rc_preview == 0
    assert not cfg_path.exists()
    preview_payload = json.loads(capsys.readouterr().out)
    assert preview_payload["dry_run"] is True

    # Apply: writes config file.
    rc_apply = handle_workspace_command(
        SimpleNamespace(
            workspace_action="init",
            config=str(cfg_path),
            repos=[str(repo_a)],
            apply=True,
            as_json=True,
        )
    )
    assert rc_apply == 0
    assert cfg_path.exists()
    applied_payload = json.loads(capsys.readouterr().out)
    assert applied_payload["dry_run"] is False

    # List reads registered canonical roots.
    rc_list = handle_workspace_command(
        SimpleNamespace(
            workspace_action="list",
            config=str(cfg_path),
            as_json=True,
        )
    )
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert str(repo_a.resolve()) in listed["roots"]


def test_workspace_dry_run_precedence_symlink_atomic_write_and_malformed_json(tmp_path: Path, capsys, monkeypatch):
    import os
    import pytest
    from gitlytics.cli import workspace as ws_mod

    repo_a = _init_repo(tmp_path / "repo_a")
    cfg_path = tmp_path / "workspace.json"

    # --dry-run overrides --apply.
    rc = ws_mod.handle_workspace_command(
        SimpleNamespace(
            workspace_action="init",
            config=str(cfg_path),
            repos=[str(repo_a)],
            apply=True,
            dry_run=True,
            as_json=True,
        )
    )
    assert rc == 0
    assert not cfg_path.exists()
    assert json.loads(capsys.readouterr().out)["dry_run"] is True

    # Symlink config target is refused.
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == cfg_path)
    rc_sym = ws_mod.handle_workspace_command(
        SimpleNamespace(
            workspace_action="init",
            config=str(cfg_path),
            repos=[str(repo_a)],
            apply=True,
            dry_run=False,
            as_json=True,
        )
    )
    assert rc_sym == 1
    assert not cfg_path.exists()
    monkeypatch.undo()

    # Atomic replace used when writing workspace config.
    replaced: list[Path] = []
    real_replace = os.replace

    def _spy(src, dst):
        replaced.append(Path(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(ws_mod.os, "replace", _spy)
    rc_ok = ws_mod.handle_workspace_command(
        SimpleNamespace(
            workspace_action="init",
            config=str(cfg_path),
            repos=[str(repo_a)],
            apply=True,
            dry_run=False,
            as_json=True,
        )
    )
    assert rc_ok == 0
    assert cfg_path.resolve() in replaced

    # Malformed JSON in load_workspace_config raises clean ValueError.
    cfg_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed|workspace"):
        ws_mod.load_workspace_config(cfg_path)
