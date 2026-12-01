"""Tests for offline pure-Git local analyzer and security containment."""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gitlytics.core.local_git import analyze_local_repo


def _commit_file(repo_dir: Path, file_path: str, content: str, author: str, subject: str) -> None:
    target = repo_dir / file_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "--", file_path], check=True)

    count = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-list", "--count", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    commit_index = int(count.stdout.strip()) if count.returncode == 0 else 0
    commit_date = (datetime.now(timezone.utc) + timedelta(seconds=commit_index + 1)).isoformat()
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = commit_date
    env["GIT_COMMITTER_DATE"] = commit_date
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "-c",
            f"user.name={author}",
            "-c",
            f"user.email={author.lower().replace(' ', '.')}@example.com",
            "commit",
            "-m",
            subject,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_empty_repo(repo_dir: Path) -> None:
    repo_dir.mkdir()
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)


def _init_sample_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Alice"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "alice@example.com"], check=True)
    (repo_dir / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)
    (repo_dir / "app.py").write_text("print('v2')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "update"], check=True, capture_output=True)


def test_analyze_local_repo_computes_metrics_and_hotspots(tmp_path: Path):
    repo_dir = tmp_path / "demo-repo"
    repo_dir.mkdir()
    _init_sample_repo(repo_dir)

    report = analyze_local_repo(repo_dir, days=30)
    assert report["repo_name"] == "demo-repo"
    assert report["total_commits"] == 2
    assert report["active_authors"] == 1
    assert report["bus_factor"] == 1
    assert report["hotspots"][0]["file"] == "app.py"
    assert report["hotspots"][0]["touches"] == 2
    assert "app.py" in report["agent_prompt"]


def test_analyze_local_repo_blocks_flag_injection_and_traversal(tmp_path: Path):
    with pytest.raises(ValueError, match="must not start with '-'"):
        analyze_local_repo("--exec=calc")

    sub = tmp_path / "workspace"
    sub.mkdir()
    with pytest.raises(ValueError, match="outside the allowed"):
        analyze_local_repo("..", allowed_root=sub)


def test_findings_include_file_contributors_recent_commits_and_explanation(tmp_path: Path):
    repo_dir = tmp_path / "evidence-repo"
    repo_dir.mkdir()
    _init_sample_repo(repo_dir)
    _commit_file(repo_dir, "app.py", "print('v3')\n", "Bob", "Bob changes app")

    report = analyze_local_repo(repo_dir, days=90)

    finding = report["findings"][0]
    assert finding["kind"] == "churn_hotspot"
    assert finding["file"] == "app.py"
    assert finding["touches"] == 3
    assert finding["line_changes"] == 5
    assert finding["contributor_count"] == 2
    assert finding["contributors"] == [
        {"author": "Alice", "commits": 2, "share_pct": 66.7},
        {"author": "Bob", "commits": 1, "share_pct": 33.3},
    ]
    assert [commit["subject"] for commit in finding["commits"]] == [
        "Bob changes app",
        "update",
        "init",
    ]
    for commit in finding["commits"]:
        assert len(commit["sha"]) == 40
        assert commit["short_sha"] == commit["sha"][:7]
        assert commit["author"] in {"Alice", "Bob"}
        datetime.fromisoformat(commit["date"])
    assert "90" in finding["why_it_matters"]
    assert "Alice" in finding["why_it_matters"]
    assert "review signal" in finding["why_it_matters"]
    assert "not proof" in finding["why_it_matters"]


def test_findings_preserve_paths_with_spaces_and_unicode(tmp_path: Path):
    repo_dir = tmp_path / "unicode-repo"
    _init_empty_repo(repo_dir)
    file_path = "src/über auth.py"
    _commit_file(repo_dir, file_path, "value = 1\n", "Alice", "Add file")

    report = analyze_local_repo(repo_dir, days=90)

    assert report["findings"][0]["file"] == file_path


def test_findings_sort_contributors_stably_on_equal_counts(tmp_path: Path):
    repo_dir = tmp_path / "tie-repo"
    _init_empty_repo(repo_dir)
    _commit_file(repo_dir, "shared.py", "value = 1\n", "Zoe", "Zoe change")
    _commit_file(repo_dir, "shared.py", "value = 2\n", "Alex", "Alex change")

    report = analyze_local_repo(repo_dir, days=90)

    assert [entry["author"] for entry in report["findings"][0]["contributors"]] == [
        "Alex",
        "Zoe",
    ]


def test_findings_are_empty_for_repository_without_recent_commits(tmp_path: Path):
    repo_dir = tmp_path / "empty-repo"
    _init_empty_repo(repo_dir)

    report = analyze_local_repo(repo_dir, days=90)

    assert report["total_commits"] == 0
    assert report["branch"]
    assert report["findings"] == []


def test_findings_bound_files_contributors_and_commits(tmp_path: Path):
    repo_dir = tmp_path / "bounded-repo"
    _init_empty_repo(repo_dir)
    for idx in range(6):
        _commit_file(
            repo_dir,
            "hotspot.py",
            f"value = {idx}\n",
            f"Author {idx}",
            f"Hotspot change {idx}",
        )
    for idx in range(5):
        _commit_file(
            repo_dir,
            f"tie-{idx}.py",
            f"value = {idx}\n",
            f"Other {idx}",
            f"Other file {idx}",
        )

    report = analyze_local_repo(repo_dir, days=90)

    assert len(report["findings"]) == 5
    assert [finding["file"] for finding in report["findings"]] == [
        "hotspot.py",
        "tie-0.py",
        "tie-1.py",
        "tie-2.py",
        "tie-3.py",
    ]
    assert report["findings"][0]["contributor_count"] == 6
    assert len(report["findings"][0]["contributors"]) == 5
    assert len(report["findings"][0]["commits"]) == 3
    assert all(len(finding["contributors"]) <= 5 for finding in report["findings"])
    assert all(len(finding["commits"]) <= 3 for finding in report["findings"])
