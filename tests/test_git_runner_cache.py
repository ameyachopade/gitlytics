# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for HEAD-keyed Git subprocess caching and history reuse."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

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
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _commit(repo_dir: Path, message: str) -> str:
    target = repo_dir / "app.py"
    current = target.read_text(encoding="utf-8")
    target.write_text(current + f"# {message}\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", message)
    return _git(repo_dir, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _init_repo(tmp_path / "repo")


@pytest.fixture
def git_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    from gitlytics.intelligence import _git_runner

    recorded: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        recorded.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)
    if hasattr(_git_runner, "clear_git_cache"):
        _git_runner.clear_git_cache()
    return recorded


def _log_calls(recorded: list[list[str]]) -> list[list[str]]:
    return [cmd for cmd in recorded if "log" in cmd]


def test_second_identical_log_at_same_head_uses_cache(repo: Path, git_calls: list[list[str]]):
    from gitlytics.intelligence._git_runner import run_git_bytes

    first = run_git_bytes(repo, ["log", "--numstat", "-n", "5"])
    second = run_git_bytes(repo, ["log", "--numstat", "-n", "5"])
    assert first.stdout == second.stdout
    assert first.returncode == second.returncode
    assert len(_log_calls(git_calls)) == 1


def test_new_commit_misses_cache(repo: Path, git_calls: list[list[str]]):
    from gitlytics.intelligence._git_runner import run_git_bytes

    run_git_bytes(repo, ["log", "-n", "1"])
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 1
    _commit(repo, "second commit")
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 2


def test_index_mtime_change_misses_cache(repo: Path, git_calls: list[list[str]]):
    from gitlytics.intelligence._git_runner import run_git_bytes

    run_git_bytes(repo, ["log", "-n", "1"])
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 1
    index_path = repo / ".git" / "index"
    stat = index_path.stat()
    os.utime(index_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 2


def test_git_cache_env_zero_disables_cache(repo: Path, git_calls: list[list[str]], monkeypatch: pytest.MonkeyPatch):
    from gitlytics.intelligence._git_runner import run_git_bytes

    run_git_bytes(repo, ["log", "-n", "1"])
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 1
    monkeypatch.setenv("GITLYTICS_GIT_CACHE", "0")
    run_git_bytes(repo, ["log", "-n", "1"])
    run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 3


def test_repeated_analyze_at_same_head_reuses_cached_history(repo: Path, git_calls: list[list[str]]):
    from gitlytics.intelligence.local_git import analyze_local_repo

    first = analyze_local_repo(repo, days=30, include_diff_maintainability=False)
    log_after_first = len(_log_calls(git_calls))
    second = analyze_local_repo(repo, days=30, include_diff_maintainability=False)
    assert first["total_commits"] == second["total_commits"]
    assert len(_log_calls(git_calls)) == log_after_first


def test_audit_reuses_cached_history_after_analyze(repo: Path, git_calls: list[list[str]]):
    from gitlytics.cli.audit import run_repo_audit
    from gitlytics.intelligence.local_git import analyze_local_repo

    analyze_local_repo(repo, days=90, include_diff_maintainability=False)
    log_after_analyze = len(_log_calls(git_calls))
    run_repo_audit(repo, days=90)
    log_after_first_audit = len(_log_calls(git_calls))
    run_repo_audit(repo, days=90)
    assert len(_log_calls(git_calls)) == log_after_first_audit
    assert log_after_first_audit == log_after_analyze


def test_terminal_reuses_cached_history(repo: Path, git_calls: list[list[str]], capsys):
    from gitlytics.cli.terminal import run_terminal_dashboard

    assert run_terminal_dashboard(repo, is_tty=False, no_color=True) == 0
    log_after_first = len(_log_calls(git_calls))
    capsys.readouterr()
    assert run_terminal_dashboard(repo, is_tty=False, no_color=True) == 0
    assert len(_log_calls(git_calls)) == log_after_first


def test_release_check_extra_analyze_skips_diff_maintainability(repo: Path, monkeypatch: pytest.MonkeyPatch):
    from gitlytics.intelligence import local_git
    from gitlytics.intelligence.release_readiness import run_local_release_check

    seen: list[bool] = []
    real_analyze = local_git.analyze_local_repo

    def spy_analyze(*args, **kwargs):
        seen.append(bool(kwargs.get("include_diff_maintainability", True)))
        return real_analyze(*args, **kwargs)

    monkeypatch.setattr(local_git, "analyze_local_repo", spy_analyze)
    monkeypatch.setattr(
        "gitlytics.intelligence.release_readiness.analyze_local_repo",
        spy_analyze,
        raising=False,
    )
    run_local_release_check(repo)
    assert seen, "release-check should analyze local history for hotspot overlap"
    assert all(flag is False for flag in seen)


def test_clear_git_cache_exported_in_all():
    from gitlytics.intelligence import _git_runner

    assert "clear_git_cache" in _git_runner.__all__


def test_unstaged_diff_never_cached_while_staged_diff_is_cached(
    repo: Path, git_calls: list[list[str]]
):
    from gitlytics.intelligence._git_runner import run_git_bytes

    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    first = run_git_bytes(repo, ["diff", "--name-only"])
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    second = run_git_bytes(repo, ["diff", "--name-only"])
    assert first.stdout.strip() == b"app.py"
    assert second.stdout.strip() == b""
    diff_calls = [c for c in git_calls if "diff" in c and "--cached" not in c]
    assert len(diff_calls) == 2

    # Staged diff IS cached at the same HEAD and index mtime.
    run_git_bytes(repo, ["diff", "--cached", "--name-only"])
    run_git_bytes(repo, ["diff", "--cached", "--name-only"])
    cached_diff_calls = [c for c in git_calls if "diff" in c and "--cached" in c]
    assert len(cached_diff_calls) == 1


def test_branch_switch_at_same_commit_does_not_return_stale_branch(
    repo: Path, git_calls: list[list[str]]
):
    from gitlytics.intelligence._git_runner import run_git_text

    initial_branch = run_git_text(repo, ["branch", "--show-current"]).strip()
    _git(repo, "checkout", "-b", "feature-same-sha")
    switched_branch = run_git_text(repo, ["branch", "--show-current"]).strip()
    assert switched_branch == "feature-same-sha"
    assert switched_branch != initial_branch
    abbrev = run_git_text(repo, ["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    assert abbrev == "feature-same-sha"


def test_linked_worktree_uses_head_and_index_cache(
    repo: Path, tmp_path: Path, git_calls: list[list[str]]
):
    from gitlytics.intelligence._git_runner import run_git_bytes

    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "wt-cache-branch", str(worktree))
    assert (worktree / ".git").is_file()

    run_git_bytes(worktree, ["log", "-n", "1"])
    run_git_bytes(worktree, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 1

    _commit(worktree, "worktree commit")
    run_git_bytes(worktree, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == 2


def test_crafted_head_ref_rejected_safely(tmp_path: Path):
    from gitlytics.intelligence._git_runner import _read_head_sha

    fake_git = tmp_path / "fake.git"
    fake_git.mkdir()
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("a" * 40 + "\n", encoding="utf-8")

    crafted_values = [
        "ref: /dev/zero\n",
        "ref: ../../etc/passwd\n",
        "ref: ../secret.txt\n",
        "ref: refs/heads/../../secret.txt\n",
        "ref: refs\\heads\\main\n",
        "ref: refs/heads/main\x00extra\n",
        "not-a-valid-sha\n",
    ]
    for payload in crafted_values:
        (fake_git / "HEAD").write_bytes(payload.encode("utf-8"))
        assert _read_head_sha(fake_git) is None


def test_nonzero_exit_not_cached_and_byte_caps_enforced(
    repo: Path, git_calls: list[list[str]], monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.intelligence import _git_runner

    # Non-zero exit must never be cached.
    bad1 = _git_runner.run_git_bytes(repo, ["log", "nonexistent-ref-xyz"], check=False)
    bad2 = _git_runner.run_git_bytes(repo, ["log", "nonexistent-ref-xyz"], check=False)
    assert bad1.returncode != 0
    assert bad2.returncode != 0
    bad_calls = [c for c in git_calls if "nonexistent-ref-xyz" in c]
    assert len(bad_calls) == 2

    # Byte cap enforcement: oversized single entry is skipped, and total cap evicts oldest.
    _git_runner.clear_git_cache()
    monkeypatch.setattr(_git_runner, "_GIT_CACHE_MAX_ENTRY_BYTES", 32)
    monkeypatch.setattr(_git_runner, "_GIT_CACHE_MAX_TOTAL_BYTES", 48)

    # First call produces >32 bytes -> not cached, second call runs again.
    res = _git_runner.run_git_bytes(repo, ["log", "-n", "1"])
    assert len(res.stdout) > 32
    before = len(_log_calls(git_calls))
    _git_runner.run_git_bytes(repo, ["log", "-n", "1"])
    assert len(_log_calls(git_calls)) == before + 1

    # Small entries (<=32 bytes) cache up to 48 bytes total and evict oldest.
    _git_runner.clear_git_cache()
    monkeypatch.setattr(_git_runner, "_GIT_CACHE_MAX_ENTRY_BYTES", 64)
    monkeypatch.setattr(_git_runner, "_GIT_CACHE_MAX_TOTAL_BYTES", 70)
    _git_runner.run_git_bytes(repo, ["rev-parse", "HEAD"])
    _git_runner.run_git_bytes(repo, ["rev-parse", "--verify", "HEAD"])
    assert len(_git_runner._git_cache) == 1
    assert _git_runner._git_cache_bytes <= 70
