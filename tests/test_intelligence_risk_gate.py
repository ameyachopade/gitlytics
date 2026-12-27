"""Tests for Pre-Edit Risk Gate, .gitlytics.yml parser, CLI analyze flags, and local risk API."""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from gitlytics.api import app
from gitlytics.cli import main as cli_main
from gitlytics.intelligence.models import RepoRule, TemporalCouplingPair
from gitlytics.intelligence.risk_gate import (
    evaluate_change_risk,
    glob_matches_path,
    load_local_repo_rules,
)


def _git_commit(
    repo_dir: Path,
    files: dict[str, str],
    *,
    author: str = "Alice",
    email: str = "alice@example.com",
    message: str = "update",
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


def test_load_local_repo_rules_parses_gitlytics_yml_safely(tmp_path: Path):
    (tmp_path / ".gitlytics.yml").write_text(
        "# Local engineering rules\n"
        "rules:\n"
        "  - id: auth-security\n"
        '    pattern: "app/auth/**" # inline comment after quoted scalar\n'
        "    severity: high\n"
        '    message: "Auth changes require token & session regression tests." # comment\n'
        "  - id: migrations-review\n"
        "    pattern: 'db/migrations/*.sql' # sql migrations\n"
        "    severity: medium\n"
        "    message: 'Verify #1 schema migration.' # trailing comment\n",
        encoding="utf-8",
    )

    rules = load_local_repo_rules(tmp_path)
    assert len(rules) == 2
    assert rules[0] == RepoRule(
        id="auth-security",
        pattern="app/auth/**",
        severity="high",
        message="Auth changes require token & session regression tests.",
        title="auth-security",
        enabled=True,
    )
    assert rules[1].id == "migrations-review"
    assert rules[1].pattern == "db/migrations/*.sql"
    assert rules[1].severity == "medium"
    assert rules[1].message == "Verify #1 schema migration."

    # Missing file returns empty list safely
    assert load_local_repo_rules(tmp_path / "missing-dir") == []


def test_glob_matches_path_resists_redos_on_hostile_patterns():
    hostile_pattern = ("**/" * 16) + "x"
    hostile_path = ("a/" * 20) + "y"

    start = time.perf_counter()
    matched = glob_matches_path(hostile_pattern, hostile_path)
    elapsed = time.perf_counter() - start

    assert matched is False
    assert elapsed < 0.1

    # Standard glob semantics stay intact
    assert glob_matches_path("app/auth/**", "app/auth/session.py") is True
    assert glob_matches_path("app/auth/**", "app/auth/nested/token.py") is True
    assert glob_matches_path("db/migrations/*.sql", "db/migrations/001.sql") is True
    assert glob_matches_path("db/migrations/*.sql", "db/migrations/sub/001.sql") is False
    assert glob_matches_path("**/*.py", "main.py") is True
    assert glob_matches_path("a" * 300, "a" * 300) is False


def test_load_local_repo_rules_rejects_symlinks_and_outside_containment(tmp_path: Path, monkeypatch):
    outside_file = tmp_path / "outside.yml"
    outside_file.write_text(
        "rules:\n  - id: leaked\n    pattern: '**'\n    severity: high\n    message: escaped\n",
        encoding="utf-8",
    )
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    link_path = repo_dir / ".gitlytics.yml"

    try:
        link_path.symlink_to(outside_file)
    except OSError:
        # Windows without Developer Mode / admin symlink privilege: write a regular
        # file and simulate is_symlink() + outside resolve() directly.
        link_path.write_text(outside_file.read_text(encoding="utf-8"), encoding="utf-8")
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self.name == ".gitlytics.yml" else orig_is_symlink(self),
        )
        assert load_local_repo_rules(repo_dir) == []
        monkeypatch.undo()

        orig_resolve = Path.resolve
        monkeypatch.setattr(
            Path,
            "resolve",
            lambda self, strict=False: outside_file
            if self.name == ".gitlytics.yml"
            else orig_resolve(self, strict=strict),
        )
        assert load_local_repo_rules(repo_dir) == []
        return

    assert load_local_repo_rules(repo_dir) == []


def test_risk_gate_empty_repo_uses_calibrated_confidence(tmp_path: Path, monkeypatch):
    empty_repo = tmp_path / "empty-risk"
    empty_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(empty_repo)], check=True)

    monkeypatch.setenv("GITLYTICS_ALLOW_ENV_TOKEN", "1")
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    resp = TestClient(app).post(
        "/api/local/risk-check",
        json={"path": "empty-risk", "files": ["src/new.py"], "days": 30},
        headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"},
    )
    assert resp.status_code == 200
    assert resp.json()["confidence"] == 0.40


def test_evaluate_change_risk_flags_missing_cochange_and_matches_glob_rules():
    hotspots = [
        {"file": "app/auth/session.py", "file_bucket": "source_code", "touches": 9, "rework_14d_pct": 45.0},
        {"file": "app/auth/token.py", "file_bucket": "source_code", "touches": 7, "rework_14d_pct": 20.0},
    ]
    coupling_pairs = [
        TemporalCouplingPair(
            file_a="app/auth/session.py",
            file_b="app/auth/token.py",
            shared_commits=4,
            commits_a=5,
            commits_b=5,
            coupling_ratio=0.80,
        )
    ]
    ownership = {
        "contributors": [
            {"author": "dependabot[bot]", "commits": 50, "share_pct": 50.0, "inactive_days": 1, "is_active": True},
            {"author": "OldAuthor", "commits": 30, "share_pct": 30.0, "inactive_days": 240, "is_active": False},
            {"author": "ActiveAlice", "commits": 15, "share_pct": 15.0, "inactive_days": 5, "is_active": True},
            {"author": "ActiveBob", "commits": 5, "share_pct": 5.0, "inactive_days": 12, "is_active": True},
        ],
        "file_ownership": [
            {
                "file": "app/auth/session.py",
                "primary_author": "OldAuthor",
                "primary_share_pct": 70.0,
                "active_share_pct": 30.0,
                "primary_author_inactive": True,
                "primary_author_inactive_days": 240,
            }
        ],
    }
    rules = [
        RepoRule(
            id="auth-guard",
            pattern="app/auth/**",
            severity="high",
            message="Run auth security test suite.",
        )
    ]

    result = evaluate_change_risk(
        ["app/auth/session.py"],
        hotspots=hotspots,
        coupling_pairs=coupling_pairs,
        ownership=ownership,
        repo_rules=rules,
        ci_head_status="passing",
        confidence=0.82,
        coverage={"window_days": 90, "sampled_items": 40},
    )

    assert result.risk_level == "high"
    assert [m["file"] for m in result.missing_cochange_files] == ["app/auth/token.py"]
    assert [r["id"] for r in result.matched_rules] == ["auth-guard"]
    reviewer_names = [r["author"] for r in result.suggested_reviewers]
    assert "ActiveAlice" in reviewer_names
    assert "dependabot[bot]" not in reviewer_names
    assert "OldAuthor" not in reviewer_names
    assert result.file_profiles[0]["hotspot_rank"] == 1
    assert result.guardrail_checks

    concise = result.to_concise_dict()
    assert concise["risk_level"] == "high"
    assert len(json.dumps(concise)) < 2000

    # Passing both coupled files clears missing_cochange_files
    result_both = evaluate_change_risk(
        ["app/auth/session.py", "app/auth/token.py"],
        hotspots=hotspots,
        coupling_pairs=coupling_pairs,
        ownership=ownership,
        repo_rules=rules,
    )
    assert result_both.missing_cochange_files == ()


def test_cli_analyze_files_and_local_risk_check_api(tmp_path: Path, capsys, monkeypatch):
    repo_dir = tmp_path / "risk-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    (repo_dir / ".gitlytics.yml").write_text(
        "rules:\n"
        "  - id: auth-rule\n"
        "    pattern: app/auth/**\n"
        "    severity: high\n"
        "    message: Verify auth invariants.\n",
        encoding="utf-8",
    )

    now = datetime.now(timezone.utc)
    for idx in range(4):
        _git_commit(
            repo_dir,
            {
                "app/auth/session.py": f"S = {idx}\n",
                "app/auth/token.py": f"T = {idx}\n",
            },
            author="Alice",
            email="alice@example.com",
            message=f"Auth change {idx}",
            commit_dt=now - timedelta(days=5 - idx),
        )

    cli_main(
        [
            "analyze",
            str(repo_dir),
            "--files",
            "app/auth/session.py",
            "--bucket",
            "source_code",
            "--profile",
            "solo_oss",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    cli_payload = json.loads(captured.out)
    assert cli_payload["risk_level"] == "high"
    assert cli_payload["missing_cochange_files"][0]["file"] == "app/auth/token.py"
    assert cli_payload["matched_rules"][0]["id"] == "auth-rule"

    # Test POST /api/local/risk-check enforces allowed_root and returns risk payload
    monkeypatch.setenv("GITLYTICS_ALLOW_ENV_TOKEN", "1")
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    client = TestClient(app)
    resp = client.post(
        "/api/local/risk-check",
        json={"path": "risk-repo", "files": ["app/auth/session.py"], "days": 30},
        headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"},
    )
    assert resp.status_code == 200
    api_payload = resp.json()
    assert api_payload["risk_level"] == "high"
    assert api_payload["missing_cochange_files"][0]["file"] == "app/auth/token.py"

    # Cross-origin request must be blocked
    bad_origin = client.post(
        "/api/local/risk-check",
        json={"path": "risk-repo", "files": ["app/auth/session.py"]},
        headers={"Host": "localhost:8000", "Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403

    # Traversal outside allowed_root must be rejected
    bad_path = client.post(
        "/api/local/risk-check",
        json={"path": "..", "files": ["app/auth/session.py"]},
        headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"},
    )
    assert bad_path.status_code == 400
