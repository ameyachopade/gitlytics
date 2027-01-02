# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for DORA deployment rework rate, composite scores, and diff quality signals."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gitlytics.intelligence.diff_metrics import analyze_local_diff_maintainability
from gitlytics.intelligence.dora import compute_dora_metrics, compute_metric_delta_pp


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _git_commit(
    repo_dir: Path,
    files: dict[str, str | None],
    *,
    message: str = "commit",
    commit_dt: datetime | None = None,
) -> None:
    for rel_path, content in files.items():
        target = repo_dir / rel_path
        if content is None:
            if target.exists():
                target.unlink()
            subprocess.run(
                ["git", "-C", str(repo_dir), "rm", "-f", "--", rel_path],
                check=True,
                capture_output=True,
            )
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo_dir), "add", "--", rel_path],
                check=True,
                capture_output=True,
            )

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
            "user.name=Dev",
            "-c",
            "user.email=dev@example.com",
            "commit",
            "-m",
            message,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


# ---------------------------------------------------------------------------
# DORA deployment rework rate and normalized 0-10 composite scores
# ---------------------------------------------------------------------------


def test_dora_rework_rate_returns_none_and_insufficient_data_with_zero_deployments():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    res = compute_dora_metrics([], [], [], window_days=30, now_utc=now)

    assert res["deployment_rework_rate_pct"] is None
    assert res["metric_bands"]["deployment_rework_rate"] == "Insufficient Data"
    assert res["throughput_score"] is None
    assert res["stability_score"] is None
    assert res["overall_score_10"] is None


def test_dora_rework_rate_zero_for_clean_deployments_and_elite_composites():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    deployments = []
    commits = []
    for day_offset in range(29, -1, -1):
        deploy_dt = now - timedelta(days=day_offset)
        sha = f"clean-{day_offset}"
        commits.append({"sha": sha, "committed_at": _iso(deploy_dt - timedelta(hours=1)), "message": "feat: ship"})
        deployments.append(
            {
                "environment": "production",
                "head_sha": sha,
                "status": "success",
                "description": "Routine release",
                "ref": "main",
                "created_at": _iso(deploy_dt),
            }
        )

    res = compute_dora_metrics(deployments, [], commits, window_days=30, now_utc=now)

    assert res["deployment_rework_rate_pct"] == 0.0
    assert res["metric_bands"]["deployment_rework_rate"] == "Elite"
    # deployment_frequency=Elite (10.0), lead_time=Elite (10.0), mttr=Insufficient Data
    assert res["throughput_score"] == 10.0
    # change_failure_rate=Elite (10.0), deployment_rework_rate=Elite (10.0)
    assert res["stability_score"] == 10.0
    assert res["overall_score_10"] == 10.0


def test_dora_rework_rate_detects_env_description_ref_status_and_commit_signals():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    # 10 production deployments spaced >= 2 days apart so 24h follow-up attribution does not overlap.
    deployments = [
        {
            "environment": "production",
            "head_sha": "c1",
            "status": "success",
            "description": "Normal deploy",
            "ref": "main",
            "created_at": _iso(now - timedelta(days=27)),
        },
        {
            "environment": "prod-hotfix",
            "head_sha": "c2",
            "status": "success",
            "created_at": _iso(now - timedelta(days=24)),
        },
        {
            "environment": "production",
            "head_sha": "c3",
            "status": "success",
            "description": "Rollback to v1.4.0",
            "created_at": _iso(now - timedelta(days=21)),
        },
        {
            "environment": "production",
            "head_sha": "c4",
            "status": "success",
            "ref": "hotfix/payment-timeout",
            "created_at": _iso(now - timedelta(days=18)),
        },
        {
            "environment": "production",
            "head_sha": "c5",
            "status": "rolled_back",
            "created_at": _iso(now - timedelta(days=15)),
        },
        {
            "environment": "production",
            "head_sha": "c6",
            "status": "success",
            "created_at": _iso(now - timedelta(days=12)),
        },
        {
            "environment": "production",
            "head_sha": "c7",
            "status": "success",
            "created_at": _iso(now - timedelta(days=9)),
        },
        {
            "environment": "production",
            "head_sha": "c8",
            "status": "success",
            "created_at": _iso(now - timedelta(days=6)),
        },
        {
            "environment": "production",
            "head_sha": "c9",
            "status": "success",
            "created_at": _iso(now - timedelta(days=3)),
        },
        {
            "environment": "production",
            "head_sha": "c10",
            "status": "success",
            "created_at": _iso(now - timedelta(days=1)),
        },
    ]
    commits = [
        {
            "sha": "c6",
            "committed_at": _iso(now - timedelta(days=12, hours=1)),
            "message": "Revert: undo broken cache key",
        },
    ]

    res = compute_dora_metrics(deployments, [], commits, window_days=30, now_utc=now)
    # 5 of 10 deployments represent rework (c2 env, c3 desc, c4 ref, c5 status, c6 commit message).
    assert res["deployment_rework_rate_pct"] == 50.0
    assert res["metric_bands"]["deployment_rework_rate"] == "Low"


def test_dora_rework_rate_counts_deploy_followed_within_24h_by_hotfix_commit_or_deploy():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    deployments = []
    # 10 clean baseline deploys spaced 2 days apart (20 days ago .. 2 days ago)
    for idx in range(10):
        dt = now - timedelta(days=26 - idx * 2)
        deployments.append(
            {
                "environment": "production",
                "head_sha": f"d-{idx}",
                "status": "success",
                "created_at": _iso(dt),
            }
        )
    # Hotfix deploy 3 hours after deploy d-5
    hotfix_dt = now - timedelta(days=26 - 5 * 2) + timedelta(hours=3)
    deployments.append(
        {
            "environment": "production",
            "head_sha": "d-hotfix",
            "status": "success",
            "description": "Emergency fix for auth loop",
            "created_at": _iso(hotfix_dt),
        }
    )
    # Revert commit 2 hours after deploy d-8 (no separate revert deploy)
    revert_commit_dt = now - timedelta(days=26 - 8 * 2) + timedelta(hours=2)
    commits = [
        {
            "sha": "rev-after-8",
            "committed_at": _iso(revert_commit_dt),
            "message": "revert: roll back config change",
        }
    ]

    res = compute_dora_metrics(deployments, [], commits, window_days=30, now_utc=now)
    # Out of 11 deployments: d-5 (followed within 24h by hotfix deploy), d-hotfix (explicit),
    # and d-8 (followed within 24h by revert commit) -> 3 / 11 = 27.3% -> Medium band.
    assert res["deployment_rework_rate_pct"] == pytest.approx(27.3, abs=0.1)
    assert res["metric_bands"]["deployment_rework_rate"] == "Medium"


def test_dora_rework_rate_band_thresholds_and_composite_math():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)

    # 10 deploys in 30d (2.33/wk -> High 7.5), lead time 48h (High 7.5), no MTTR.
    # 1 rollback deploy 48h after previous -> 10.0% rework (High 7.5), 0 failures -> 0.0% CFR (Elite 10.0).
    deployments = []
    commits = []
    for idx in range(10):
        dt = now - timedelta(days=28 - idx * 3)
        sha = f"b-{idx}"
        commits.append({"sha": sha, "committed_at": _iso(dt - timedelta(hours=48)), "message": "feat: change"})
        deployments.append(
            {
                "environment": "production",
                "head_sha": sha,
                "status": "success",
                "description": "hotfix patch" if idx == 4 else "release",
                "created_at": _iso(dt),
            }
        )

    res = compute_dora_metrics(deployments, [], commits, window_days=30, now_utc=now)
    assert res["deployment_rework_rate_pct"] == 10.0
    assert res["metric_bands"]["deployment_rework_rate"] == "High"
    assert res["throughput_score"] == 7.5
    # stability: change_failure_rate=Elite (10.0) and deployment_rework_rate=High (7.5) -> 8.8
    assert res["stability_score"] == pytest.approx(8.8, abs=0.1)
    assert res["overall_score_10"] == pytest.approx(8.1, abs=0.1)


def test_dora_rework_rate_releases_fallback():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    releases = [
        {"tag_name": "v1.0.0", "published_at": _iso(now - timedelta(days=20)), "draft": False, "prerelease": False},
        {"tag_name": "v1.0.1-hotfix", "published_at": _iso(now - timedelta(days=10)), "draft": False, "prerelease": False},
        {"tag_name": "v1.1.0", "published_at": _iso(now - timedelta(days=5)), "draft": False, "prerelease": False},
        {"tag_name": "v1.2.0", "published_at": _iso(now - timedelta(days=2)), "draft": False, "prerelease": False},
    ]
    res = compute_dora_metrics([], releases, [], window_days=30, now_utc=now)
    assert res["provenance"] == "github_releases_fallback"
    assert res["deployment_rework_rate_pct"] == 25.0
    assert res["metric_bands"]["deployment_rework_rate"] == "Medium"


# ---------------------------------------------------------------------------
# Diff maintainability: error masking delta and block duplication per 1k
# ---------------------------------------------------------------------------


def test_diff_maintainability_empty_repo_includes_zero_error_masking_and_duplication(tmp_path: Path):
    empty_repo = tmp_path / "empty-repo"
    empty_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(empty_repo)], check=True)

    metrics = analyze_local_diff_maintainability(empty_repo, days=30)
    assert metrics["error_masking_delta_pct"] == 0.0
    assert metrics["block_duplication_per_1k"] == 0.0


def test_diff_maintainability_detects_error_masking_and_block_duplication_per_1k(tmp_path: Path):
    repo_dir = tmp_path / "quality-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    now = datetime.now(timezone.utc)
    shared_block = (
        "def calculate_tax(amount):\n"
        "    rate = 0.15\n"
        "    subtotal = amount * rate\n"
        "    total = amount + subtotal\n"
        "    return round(total, 2)\n"
    )
    masked_py = (
        "def load_items(items):\n"
        "    try:\n"
        "        return list(items)\n"
        "    except Exception:\n"
        "        pass\n"
        "    try:\n"
        "        return [items]\n"
        "    except: pass\n"
    )
    masked_js = (
        "export function safeParse(raw) {\n"
        "  try { return JSON.parse(raw); } catch (_) {}\n"
        "  try { return JSON.parse('{}'); } catch {}\n"
        "}\n"
    )
    masked_go = (
        "package app\n"
        "func run() {\n"
        "    _ = err\n"
        "}\n"
    )

    _git_commit(
        repo_dir,
        {
            "src/tax.py": shared_block,
            "src/loader.py": masked_py,
            "src/parser.js": masked_js,
            "src/runner.go": masked_go,
            "README.md": "Docs example:\nexcept: pass\ncatch {}\n",
        },
        message="Add initial modules with swallowed errors",
        commit_dt=now - timedelta(days=3),
    )
    _git_commit(
        repo_dir,
        {
            "src/tax_copy.py": shared_block,
        },
        message="Copy tax block into second module",
        commit_dt=now - timedelta(days=1),
    )

    metrics = analyze_local_diff_maintainability(repo_dir, days=30)
    # 5 swallowed patterns across ~25 added source lines (README.md excluded).
    assert metrics["error_masking_delta_pct"] > 0.0
    assert metrics["error_masking_delta_pct"] <= 100.0
    assert metrics["error_masking_delta_pct"] == pytest.approx(20.0, abs=3.0)
    # 5 duplicated lines out of ~25 added source lines -> ~200.0 per 1k.
    assert metrics["block_duplication_per_1k"] > 0.0
    assert metrics["block_duplication_per_1k"] == pytest.approx(200.0, abs=30.0)


def test_diff_maintainability_clean_code_has_zero_error_masking_and_duplication(tmp_path: Path):
    repo_dir = tmp_path / "clean-repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    now = datetime.now(timezone.utc)
    _git_commit(
        repo_dir,
        {
            "src/service.py": (
                "def fetch_user(repo, user_id):\n"
                "    if not user_id:\n"
                "        raise ValueError('user_id required')\n"
                "    return repo.get(user_id)\n"
            ),
        },
        message="Add clean service",
        commit_dt=now - timedelta(days=2),
    )

    metrics = analyze_local_diff_maintainability(repo_dir, days=30)
    assert metrics["error_masking_delta_pct"] == 0.0
    assert metrics["block_duplication_per_1k"] == 0.0


# ---------------------------------------------------------------------------
# DORA exact window coverage, source provenance, and percentage-point deltas
# ---------------------------------------------------------------------------


def test_compute_metric_delta_pp_returns_signed_pp_or_none_on_missing():
    assert compute_metric_delta_pp(5.0, 3.0) == -2.0
    assert compute_metric_delta_pp(5, 3) == -2
    assert compute_metric_delta_pp(12.5, 15.0) == 2.5
    assert compute_metric_delta_pp(None, 3.0) is None
    assert compute_metric_delta_pp(5.0, None) is None
    assert compute_metric_delta_pp(None, None) is None
    assert compute_metric_delta_pp(float("nan"), 3.0) is None
    assert compute_metric_delta_pp(5.0, float("inf")) is None


def test_dora_requested_365_with_30_observed_days_is_incomplete_and_not_verified():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    deployments = [
        {
            "environment": "production",
            "head_sha": f"sha-{i}",
            "status": "success",
            "created_at": _iso(now - timedelta(days=i * 3)),
        }
        for i in range(1, 10)
    ]

    res = compute_dora_metrics(
        deployments,
        [],
        [],
        window_days=365,
        now_utc=now,
        observed_days=30,
    )
    assert res["requested_window"]["days"] == 365
    assert res["actual_window"]["days"] == 30
    assert res["coverage"] == "incomplete"
    assert res["state"] != "verified"
    assert res["state"] == "partial"
    assert res["source"] == "production_deployments"

    res_start = compute_dora_metrics(
        deployments,
        [],
        [],
        window_days=365,
        now_utc=now,
        observed_start_utc=now - timedelta(days=30),
    )
    assert res_start["coverage"] == "incomplete"
    assert res_start["state"] != "verified"
    assert res_start["actual_window"]["days"] == 30


def test_dora_separates_production_evidence_from_fallbacks_and_rework_proxy():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)

    prod_res = compute_dora_metrics(
        [{"environment": "production", "head_sha": "p1", "status": "success", "created_at": _iso(now - timedelta(days=2))}],
        [],
        [],
        window_days=30,
        now_utc=now,
    )
    assert prod_res["coverage"] == "complete"
    assert prod_res["source"] == "production_deployments"
    assert prod_res["state"] == "verified"
    assert prod_res["evidence_classification"]["is_fallback"] is False
    assert prod_res["evidence_classification"]["rework_method"] == "deployment_and_commit_rework_proxy"

    staging_res = compute_dora_metrics(
        [{"environment": "staging", "head_sha": "s1", "status": "success", "created_at": _iso(now - timedelta(days=2))}],
        [],
        [],
        window_days=30,
        now_utc=now,
    )
    assert staging_res["source"] == "all_deployments_fallback"
    assert staging_res["state"] == "fallback"
    assert staging_res["evidence_classification"]["is_fallback"] is True

    release_res = compute_dora_metrics(
        [],
        [{"tag_name": "v1.0.0", "published_at": _iso(now - timedelta(days=2)), "draft": False}],
        [],
        window_days=30,
        now_utc=now,
    )
    assert release_res["source"] == "github_releases_fallback"
    assert release_res["state"] == "fallback"
    assert release_res["evidence_classification"]["is_fallback"] is True

    empty_res = compute_dora_metrics([], [], [], window_days=30, now_utc=now)
    assert empty_res["coverage"] == "none"
    assert empty_res["source"] == "none"
    assert empty_res["state"] == "insufficient_data"
    assert empty_res["actual_window"] is None
    assert empty_res["requested_window"]["days"] == 30
