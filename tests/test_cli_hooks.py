# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit and contract tests for coding-agent hooks and pre-commit hook definitions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Dev"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "dev@example.com"], check=True)


def _commit_file(repo_dir: Path, rel_path: str, content: str, message: str = "update") -> None:
    target = repo_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "--", rel_path], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", message], check=True)


def test_install_hooks_all_agents_project_and_user_idempotent_and_preserves_existing(tmp_path: Path):
    from gitlytics.cli.hooks import HOOK_MARKER, install_hooks

    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()

    # Seed existing user hooks and extra keys in Claude config.
    claude_cfg = project / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    claude_cfg.write_text(
        json.dumps(
            {
                "theme": "warm",
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "echo existing"}],
                        }
                    ]
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Dry-run writes nothing.
    dry = install_hooks("all", scope="project", dry_run=True, cwd=project, home=home)
    assert [r["agent"] for r in dry] == ["claude", "codex", "cursor"]
    assert all(r["status"] == "added" for r in dry)
    assert not (project / ".codex" / "hooks.json").exists()
    assert not (project / ".cursor" / "hooks.json").exists()
    assert HOOK_MARKER not in claude_cfg.read_text(encoding="utf-8")

    # Install for real across all 3 agents.
    installed = install_hooks("all", scope="project", cwd=project, home=home)
    assert all(r["status"] == "added" for r in installed)

    # Backup created for pre-existing Claude file.
    assert (project / ".claude" / "settings.json.gitlytics.bak").exists()

    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "warm"
    assert len(claude_data["hooks"]["PreToolUse"]) == 2
    assert claude_data["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
    assert claude_data["hooks"]["PreToolUse"][1]["matcher"] == "Edit|Write|MultiEdit"
    assert claude_data["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == "gitlytics hook check"

    codex_data = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert codex_data["hooks"]["PreToolUse"][0]["matcher"] == "Edit|Write"
    assert codex_data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "gitlytics hook check"

    cursor_data = json.loads((project / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert cursor_data["version"] == 1
    assert cursor_data["hooks"]["afterFileEdit"][0]["command"] == "gitlytics hook check"

    # Re-running install is idempotent -> unchanged.
    again = install_hooks("all", scope="project", cwd=project, home=home)
    assert all(r["status"] == "unchanged" for r in again)

    # Toggling blocking flag updates command in-place without duplicating entries.
    updated = install_hooks("all", scope="project", blocking=True, cwd=project, home=home)
    assert all(r["status"] == "updated" for r in updated)
    claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert len(claude_after["hooks"]["PreToolUse"]) == 2
    assert claude_after["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == "gitlytics hook check --blocking"

    # User scope writes under home directory.
    user_res = install_hooks("claude", scope="user", cwd=project, home=home)
    assert user_res[0]["status"] == "added"
    assert (home / ".claude" / "settings.json").exists()


def test_remove_hooks_removes_only_gitlytics_entries(tmp_path: Path):
    from gitlytics.cli.hooks import install_hooks, remove_hooks

    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()

    install_hooks("all", scope="project", cwd=project, home=home)

    # Add a custom Cursor hook alongside ours.
    cursor_cfg = project / ".cursor" / "hooks.json"
    cursor_data = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    cursor_data["hooks"]["afterFileEdit"].append({"command": "echo keep-me"})
    cursor_cfg.write_text(json.dumps(cursor_data, indent=2), encoding="utf-8")

    # Dry-run leaves file untouched.
    dry = remove_hooks("cursor", scope="project", dry_run=True, cwd=project, home=home)
    assert dry[0]["status"] == "removed"
    assert len(json.loads(cursor_cfg.read_text(encoding="utf-8"))["hooks"]["afterFileEdit"]) == 2

    # Actual remove deletes only Gitlytics entry.
    res = remove_hooks("cursor", scope="project", cwd=project, home=home)
    assert res[0]["status"] == "removed"
    after = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert after["hooks"]["afterFileEdit"] == [{"command": "echo keep-me"}]

    # Second remove is unchanged.
    assert remove_hooks("cursor", scope="project", cwd=project, home=home)[0]["status"] == "unchanged"


def test_install_and_remove_refuse_symlink_escape(tmp_path: Path):
    from gitlytics.cli.hooks import install_hooks, remove_hooks

    project = tmp_path / "proj"
    outside = tmp_path / "outside.json"
    outside.write_text('{"keep": true}\n', encoding="utf-8")

    claude_dir = project / ".claude"
    claude_dir.mkdir(parents=True)
    link_path = claude_dir / "settings.json"
    try:
        os.symlink(outside, link_path)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks require elevated privileges on this Windows environment")

    res_install = install_hooks("claude", scope="project", cwd=project, home=tmp_path / "home")
    assert res_install[0]["status"] == "skipped"
    assert json.loads(outside.read_text(encoding="utf-8")) == {"keep": True}

    res_remove = remove_hooks("claude", scope="project", cwd=project, home=tmp_path / "home")
    assert res_remove[0]["status"] == "skipped"
    assert json.loads(outside.read_text(encoding="utf-8")) == {"keep": True}


def test_run_hook_check_advisory_blocking_stdin_and_worktree(tmp_path: Path):
    from gitlytics.cli.hooks import run_hook_check

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitlytics.yml").write_text(
        "rules:\n"
        "  - id: protect-auth\n"
        "    pattern: 'src/auth/**'\n"
        "    severity: high\n"
        "    message: 'Auth changes require careful review.'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", ".gitlytics.yml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add policy"], check=True)
    _commit_file(repo, "src/auth/login.py", "def login():\n    return True\n", "add auth")

    # 1. Claude-style tool_input JSON stdin: advisory mode returns exit 0 even on high risk.
    claude_stdin = json.dumps({"tool_input": {"file_path": "src/auth/login.py"}})
    code_adv, payload_adv = run_hook_check(path=str(repo), stdin_text=claude_stdin, blocking=False)
    assert code_adv == 0
    assert payload_adv["advisory"] is True
    assert payload_adv["blocking"] is False
    assert payload_adv["risk_level"] == "high"
    assert payload_adv["files"] == ["src/auth/login.py"]
    assert payload_adv["warnings"]
    # Strictly JSON serializable.
    json.dumps(payload_adv)

    # 2. Blocking mode returns exit 2 on high risk.
    code_blk, payload_blk = run_hook_check(path=str(repo), stdin_text=claude_stdin, blocking=True)
    assert code_blk == 2
    assert payload_blk["exit_code"] == 2
    assert payload_blk["blocking"] is True

    # 3. Cursor-style files[] JSON stdin on clean file exits 0 even in blocking mode.
    _commit_file(repo, "src/ui/button.py", "LABEL = 'ok'\n", "add ui")
    cursor_stdin = json.dumps({"files": ["src/ui/button.py"]})
    code_ok, payload_ok = run_hook_check(path=str(repo), stdin_text=cursor_stdin, blocking=True)
    assert code_ok == 0
    assert payload_ok["risk_level"] == "low"

    # 4. Oversized stdin (>256 KB) is safely ignored without crashing.
    huge_stdin = json.dumps({"padding": "x" * (300 * 1024)})
    code_big, payload_big = run_hook_check(path=str(repo), stdin_text=huge_stdin, blocking=False)
    assert code_big == 0
    assert payload_big["status"] == "ok"

    # 5. Path traversal and leading-dash inputs are rejected safely.
    code_trav, payload_trav = run_hook_check(
        path=str(repo),
        files=["../../etc/passwd", "--exec=bad", "bad\x00path.py"],
        blocking=False,
    )
    assert code_trav == 0
    assert payload_trav["files"] == []

    # 6. Git worktree (.git file instead of directory) is supported.
    worktree = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "wt-branch", str(worktree)], check=True)
    assert (worktree / ".git").is_file()
    code_wt, payload_wt = run_hook_check(
        path=str(worktree),
        files=["src/auth/login.py"],
        blocking=True,
    )
    assert code_wt == 2
    assert payload_wt["risk_level"] == "high"

    # 7. Staged deletion of a test file triggers high risk warning.
    _commit_file(repo, "tests/test_login.py", "def test_ok():\n    assert True\n", "add test")
    subprocess.run(["git", "-C", str(repo), "rm", "-q", "tests/test_login.py"], check=True)
    code_del, payload_del = run_hook_check(path=str(repo), blocking=True)
    assert code_del == 2
    assert any("test" in str(w.get("message", "")).lower() for w in payload_del["warnings"])


def test_run_hook_check_fails_open_outside_git_repo(tmp_path: Path):
    from gitlytics.cli.hooks import run_hook_check

    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    code, payload = run_hook_check(path=str(plain), files=["a.py"], blocking=True)
    assert code == 0
    assert payload["exit_code"] == 0


def test_pre_commit_hooks_yaml_contract():
    yaml_path = ROOT / ".pre-commit-hooks.yaml"
    assert yaml_path.is_file()
    text = yaml_path.read_text(encoding="utf-8")
    assert "id: gitlytics-gate" in text
    assert "entry: gitlytics gate --staged" in text
    assert "id: gitlytics-hook-check" in text
    assert "entry: gitlytics hook check" in text
    assert "language: python" in text
    assert text.count("pass_filenames: false") >= 2
    assert "\u2014" not in text and "\u2013" not in text


def test_hooks_module_does_not_eagerly_import_pandas():
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
                "import gitlytics.cli.hooks; "
                "assert 'pandas' not in sys.modules, 'pandas eagerly imported'"
            ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
