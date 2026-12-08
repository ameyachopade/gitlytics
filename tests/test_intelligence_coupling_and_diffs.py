"""Tests for behavioral hotspots, temporal coupling, 14-day rework, and local diff metrics."""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gitlytics.intelligence.diff_metrics import analyze_local_diff_maintainability
from gitlytics.intelligence.hotspots import (
    build_churn_findings,
    compute_14d_rework_rate,
    compute_temporal_coupling,
)
from gitlytics.intelligence.local_git import analyze_local_repo


def _git_commit(
    repo_dir: Path,
    files: dict[str, str | None],
    *,
    author: str = "Alice",
    email: str = "alice@example.com",
    message: str = "commit",
    commit_dt: datetime | None = None,
) -> None:
    """Write or delete files and commit them with a deterministic timestamp."""
    for rel_path, content in files.items():
        target = repo_dir / rel_path
        if content is None:
            if target.exists():
                target.unlink()
            subprocess.run(["git", "-C", str(repo_dir), "rm", "-f", "--", rel_path], check=True, capture_output=True)
        else:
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


def test_build_churn_findings_default_bucket_excludes_non_source_files():
    commits = [
        {
            "sha": f"{idx:040x}",
            "author": "Alice",
            "date": f"2026-11-{10 + idx:02d}T12:00:00Z",
            "subject": f"Change {idx}",
            "files": [
                {"path": "pyproject.toml", "changes": 10},
                {"path": "README.md", "changes": 20},
                {"path": "src/gitlytics/static/index.html", "changes": 100},
                {"path": "src/app/engine.py", "changes": 12},
            ],
        }
        for idx in range(1, 5)
    ]

    source_only = build_churn_findings(commits, days=30)
    assert [f["file"] for f in source_only] == ["src/app/engine.py"]
    assert source_only[0]["file_bucket"] == "source_code"
    assert "rework_14d_pct" in source_only[0]
    assert source_only[0]["rework_14d_pct"] > 0

    all_buckets = build_churn_findings(commits, days=30, max_findings=10, bucket_filter="all")
    by_file = {f["file"]: f for f in all_buckets}
    assert set(by_file.keys()) == {
        "pyproject.toml",
        "README.md",
        "src/gitlytics/static/index.html",
        "src/app/engine.py",
    }
    assert by_file["pyproject.toml"]["file_bucket"] == "config_manifest"
    assert by_file["README.md"]["file_bucket"] == "docs"
    assert by_file["src/gitlytics/static/index.html"]["file_bucket"] == "generated_vendor"
    assert by_file["src/app/engine.py"]["file_bucket"] == "source_code"


def test_compute_temporal_coupling_detects_cochange_and_ignores_bulk_commits():
    commits = []
    # 4 commits touching both auth/session.py and auth/token.py
    for idx in range(4):
        commits.append(
            {
                "sha": f"a{idx:039x}",
                "author": "Alice",
                "date": f"2026-11-{1 + idx:02d}T10:00:00Z",
                "subject": f"Auth update {idx}",
                "files": [
                    {"path": "app/auth/session.py", "changes": 10},
                    {"path": "app/auth/token.py", "changes": 8},
                ],
            }
        )
    # 5th commit touching only auth/session.py -> 4/5 = 0.80 coupling
    commits.append(
        {
            "sha": "b" * 40,
            "author": "Bob",
            "date": "2026-11-06T10:00:00Z",
            "subject": "Session tweak",
            "files": [{"path": "app/auth/session.py", "changes": 4}],
        }
    )
    # Bulk formatting commits touching 35 files must be ignored even if repeated 5 times
    for idx in range(5):
        commits.append(
            {
                "sha": f"c{idx:039x}",
                "author": "Alice",
                "date": f"2026-11-{10 + idx:02d}T10:00:00Z",
                "subject": f"Bulk format {idx}",
                "files": [{"path": f"src/mod_{n}.py", "changes": 2} for n in range(35)],
            }
        )

    pairs = compute_temporal_coupling(commits)
    assert len(pairs) == 1
    pair = pairs[0]
    assert {pair.file_a, pair.file_b} == {"app/auth/session.py", "app/auth/token.py"}
    assert pair.shared_commits == 4
    assert pair.coupling_ratio >= 0.80
    assert pair.bucket_a == "source_code"
    assert pair.bucket_b == "source_code"


def test_compute_14d_rework_rate_measures_repeated_edits_within_window():
    commits = [
        {
            "sha": "1" * 40,
            "author": "Alice",
            "date": "2026-11-01T10:00:00Z",
            "subject": "Add parser",
            "files": [{"path": "src/parser.py", "changes": 40}],
        },
        {
            "sha": "2" * 40,
            "author": "Alice",
            "date": "2026-11-03T10:00:00Z",
            "subject": "Fix parser edge case",
            "files": [{"path": "src/parser.py", "changes": 15}],
        },
        {
            "sha": "3" * 40,
            "author": "Alice",
            "date": "2026-11-06T10:00:00Z",
            "subject": "Revert parser edge case",
            "files": [{"path": "src/parser.py", "changes": 15}],
        },
        {
            "sha": "4" * 40,
            "author": "Alice",
            "date": "2026-11-28T10:00:00Z",
            "subject": "Add steady module",
            "files": [{"path": "src/steady.py", "changes": 30}],
        },
    ]

    rework = compute_14d_rework_rate(commits, window_days=14)
    assert rework["rework_14d_pct"] > 0.0
    assert rework["rework_touches"] == 2
    assert rework["total_touches"] == 4
    assert rework["revert_commits"] == 1
    assert rework["by_file"]["src/parser.py"]["rework_14d_pct"] > 60.0
    assert rework["by_file"]["src/steady.py"]["rework_14d_pct"] == 0.0


def test_analyze_local_diff_maintainability_detects_copy_paste_and_moved_blocks(tmp_path: Path):
    repo_dir = tmp_path / "diff-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    now = datetime.now(timezone.utc)
    shared_block = (
        "def compute_score(items):\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        if item > 0:\n"
        "            total += item * 2\n"
        "    return total\n"
    )
    movable_block = (
        "def normalize_payload(raw):\n"
        "    cleaned = {}\n"
        "    for key, val in raw.items():\n"
        "        cleaned[key.strip()] = str(val).strip()\n"
        "    return cleaned\n"
    )

    _git_commit(
        repo_dir,
        {
            "src/alpha.py": shared_block + "\n" + movable_block,
            "dist/bundle.min.js": "var x=1;\n" * 20,
        },
        message="Initial implementation",
        commit_dt=now - timedelta(days=5),
    )
    # Commit 2: copy-paste shared_block into src/beta.py (original remains in src/alpha.py)
    _git_commit(
        repo_dir,
        {
            "src/beta.py": shared_block + "\n",
            "dist/bundle.min.js": "var x=2;\n" * 20,
        },
        message="Duplicate scoring helper in beta",
        commit_dt=now - timedelta(days=3),
    )
    # Commit 3: move movable_block out of src/alpha.py into src/gamma.py
    _git_commit(
        repo_dir,
        {
            "src/alpha.py": shared_block + "\n",
            "src/gamma.py": movable_block + "\n",
        },
        message="Move normalize_payload to gamma",
        commit_dt=now - timedelta(days=1),
    )

    metrics = analyze_local_diff_maintainability(repo_dir, days=30, max_commits=300)
    assert metrics["commits_analyzed"] == 3
    assert metrics["lines_added"] > 0
    assert metrics["lines_deleted"] > 0
    assert metrics["copy_pasted_block_pct"] > 0.0
    assert metrics["moved_refactored_pct"] > 0.0
    assert metrics["legacy_maintenance_pct"] > 0.0
    assert metrics["skipped_generated_files"] >= 1


def test_analyze_local_repo_returns_upgraded_intelligence_payload(tmp_path: Path):
    repo_dir = tmp_path / "full-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    now = datetime.now(timezone.utc)
    for idx in range(4):
        _git_commit(
            repo_dir,
            {
                "README.md": f"# Demo v{idx}\n",
                "pyproject.toml": f"version = '0.{idx}.0'\n",
                "src/auth/session.py": f"SESSION_V = {idx}\n",
                "src/auth/token.py": f"TOKEN_V = {idx}\n",
            },
            author="SoloDev",
            email="solo@example.com",
            message=f"Update auth {idx}",
            commit_dt=now - timedelta(days=6 - idx),
        )

    report = analyze_local_repo(repo_dir, days=30)
    assert report["profile_mode"] == "solo_oss"
    assert report["health_score_breakdown"]["profile_mode"] == "solo_oss"
    assert report["health_score_breakdown"]["score"] is not None
    assert 0 <= report["health_score_breakdown"]["score"] <= 100
    assert report["health_score_breakdown"]["informational_badges"][0]["key"] == "bus_factor"
    assert all(h["file_bucket"] == "source_code" for h in report["hotspots"])
    assert report["file_bucket_counts"]["source_code"] == 2
    assert report["file_bucket_counts"]["docs"] == 1
    assert report["file_bucket_counts"]["config_manifest"] == 1
    assert len(report["temporal_coupling"]) == 1
    assert report["rework_14d"]["rework_14d_pct"] > 0.0
    assert report["diff_maintainability"]["commits_analyzed"] == 4
    assert report["ownership"]["bus_factor"] == 1
    assert isinstance(report["working_agreements"], list)
    days_since_wa = next(
        wa for wa in report["working_agreements"] if wa["metric_key"] == "days_since_last_commit"
    )
    assert days_since_wa["status"] == "met"
    assert days_since_wa["actual_value"] is not None
    assert isinstance(report["engineering_findings"], list)
    assert isinstance(report["recommendations"], list)
    assert report["coverage"]["window_days"] == 30
