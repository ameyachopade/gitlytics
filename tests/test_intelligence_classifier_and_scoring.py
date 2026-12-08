# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for 5-bucket classification, bot/AI normalization, ownership, and scoring."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest


def _make_commit(
    sha: str,
    login: str,
    days_ago: int,
    paths: list[str],
    *,
    now: datetime,
    email: str = "",
    message: str = "",
):
    from gitlytics.intelligence.classifier import classify_author, classify_file_bucket
    from gitlytics.intelligence.models import NormalizedCommit, NormalizedFileChange

    author = classify_author(login, email=email, message=message)
    committed_at = (
        (now - timedelta(days=days_ago))
        .astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    files = tuple(
        NormalizedFileChange(
            path=path,
            additions=10,
            deletions=4,
            changes=14,
            bucket=classify_file_bucket(path),
        )
        for path in paths
    )
    return NormalizedCommit(
        sha=sha,
        author=author,
        committed_at=committed_at,
        subject=message.splitlines()[0] if message else f"Update {paths[0]}",
        message=message,
        files=files,
    )


def test_classify_file_bucket_separates_five_buckets_accurately():
    from gitlytics.intelligence.classifier import classify_file_bucket

    # Core examples required across local and cloud intelligence
    assert classify_file_bucket("pyproject.toml") == "config_manifest"
    assert classify_file_bucket("src/gitlytics/static/index.html") == "generated_vendor"
    assert classify_file_bucket("README.md") == "docs"
    assert classify_file_bucket("tests/test_a.py") == "tests"
    assert classify_file_bucket("src/gitlytics/cli/commands.py") == "source_code"

    # Generated and vendor artifacts
    assert classify_file_bucket("package-lock.json") == "generated_vendor"
    assert classify_file_bucket("pnpm-lock.yaml") == "generated_vendor"
    assert classify_file_bucket("dist/assets/index.min.js") == "generated_vendor"
    assert classify_file_bucket("node_modules/react/index.js") == "generated_vendor"
    assert classify_file_bucket("requirements.lock") == "generated_vendor"
    assert classify_file_bucket("src\\gitlytics\\static\\index.html") == "generated_vendor"

    # Config and manifests (including workflow files named test.yml)
    assert classify_file_bucket("package.json") == "config_manifest"
    assert classify_file_bucket("Cargo.toml") == "config_manifest"
    assert classify_file_bucket(".github/workflows/ci.yml") == "config_manifest"
    assert classify_file_bucket(".github/workflows/test.yml") == "config_manifest"
    assert classify_file_bucket("Dockerfile") == "config_manifest"
    assert classify_file_bucket("requirements.txt") == "config_manifest"

    # Docs and tests
    assert classify_file_bucket("docs/architecture.md") == "docs"
    assert classify_file_bucket("SECURITY.md") == "docs"
    assert classify_file_bucket("LICENSE") == "docs"
    assert classify_file_bucket("NOTICE") == "docs"
    assert classify_file_bucket("CHANGELOG.rst") == "docs"
    assert classify_file_bucket("src/components/Overview.spec.tsx") == "tests"
    assert classify_file_bucket("pkg/client_test.go") == "tests"

    # Source code (including code files sharing prefixes with doc basenames)
    assert classify_file_bucket("src/components/Overview.tsx") == "source_code"
    assert classify_file_bucket("app/main.py") == "source_code"
    assert classify_file_bucket("security.py") == "source_code"
    assert classify_file_bucket("src/api/security.py") == "source_code"
    assert classify_file_bucket("history.py") == "source_code"
    assert classify_file_bucket("license_check.py") == "source_code"
    assert classify_file_bucket("authors.ts") == "source_code"
    assert classify_file_bucket("notice_banner.tsx") == "source_code"


def test_classify_author_detects_bots_and_ai_coauthor_trailers():
    from gitlytics.intelligence.classifier import classify_author, extract_coauthors

    for bot_login in (
        "dependabot[bot]",
        "renovate[bot]",
        "github-actions[bot]",
        "coderabbitai[bot]",
        "copilot-swe-agent[bot]",
        "devin-ai[bot]",
        "bors",
        "bors[bot]",
        "bors-ng",
    ):
        result = classify_author(bot_login)
        assert result.is_bot is True, f"Expected bot detection for {bot_login}"

    for human_login in ("neighbors", "harbors", "ameyachopade"):
        assert classify_author(human_login).is_bot is False, f"False bot positive for {human_login}"

    msg = (
        "Refactor health scoring\n\n"
        "Co-authored-by: Claude <noreply@anthropic.com>\n"
        "Co-authored-by: Jane Doe <jane@example.com>\n"
    )
    coauthors = extract_coauthors(msg)
    assert len(coauthors) == 2
    assert coauthors[0]["is_ai"] is True
    assert coauthors[0]["ai_tool"] == "claude"
    assert coauthors[1]["is_ai"] is False

    human_ai = classify_author("ameyachopade", email="ameya@example.com", message=msg)
    assert human_ai.is_bot is False
    assert human_ai.ai_assisted is True
    assert "claude" in human_ai.ai_tools
    assert len(human_ai.coauthors) == 2

    plain_human = classify_author("ameyachopade", email="ameya@example.com", message="Fix typo")
    assert plain_human.is_bot is False
    assert plain_human.ai_assisted is False
    assert plain_human.ai_tools == ()


def test_detect_profile_mode_ignores_bots_and_respects_override():
    from gitlytics.intelligence.classifier import detect_profile_mode

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    solo_commits = [
        _make_commit("1" * 40, "ameyachopade", 2, ["src/a.py"], now=now),
        _make_commit("2" * 40, "dependabot[bot]", 1, ["pyproject.toml"], now=now),
        _make_commit("3" * 40, "github-actions[bot]", 1, ["README.md"], now=now),
    ]
    assert detect_profile_mode(solo_commits) == "solo_oss"
    assert detect_profile_mode(solo_commits, override="team") == "team"

    team_commits = solo_commits + [
        _make_commit("4" * 40, "teammate", 3, ["src/b.py"], now=now),
    ]
    assert detect_profile_mode(team_commits) == "team"
    assert detect_profile_mode(team_commits, override="solo_oss") == "solo_oss"


def test_ownership_metrics_deduplicates_solo_repo_and_detects_team_islands_and_loss():
    from gitlytics.intelligence.ownership import compute_ownership_metrics

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

    # Solo repository with 5 heavily-touched files + bot commits
    solo_paths = [f"src/mod_{i}.py" for i in range(5)]
    solo_commits = [
        _make_commit(f"{idx:040x}", "ameyachopade", idx + 1, solo_paths, now=now)
        for idx in range(5)
    ] + [
        _make_commit("b" * 40, "dependabot[bot]", 1, ["pyproject.toml"], now=now),
        _make_commit("c" * 40, "renovate[bot]", 2, ["src/mod_0.py"], now=now),
    ]
    solo_metrics = compute_ownership_metrics(solo_commits, now_utc=now)
    assert solo_metrics["profile_mode"] == "solo_oss"
    assert solo_metrics["bus_factor"] == 1
    assert solo_metrics["bots_excluded"] == 2
    assert solo_metrics["total_human_contributors"] == 1
    assert solo_metrics["informational_badge"]["key"] == "bus_factor"
    # Solo repos must emit ONE repo-level informational bus-factor finding, never N duplicate per-file findings.
    bus_or_island_findings = [
        f for f in solo_metrics["findings"] if f.kind in ("bus_factor", "knowledge_island")
    ]
    assert len(bus_or_island_findings) == 1
    assert bus_or_island_findings[0].severity == "info"
    assert bus_or_island_findings[0].kind == "bus_factor"
    # Confidence must be calibrated to sampled human commits (5 commits < 0.90), never hardcoded.
    assert bus_or_island_findings[0].confidence < 0.90

    # Team repository with Knowledge Island (>=95% in hotspot) and Knowledge Loss (>180d inactive)
    team_commits = [
        # Alice owns 100% of hotspot src/billing.py (4 touches, active)
        _make_commit("a1" * 20, "alice", 2, ["src/billing.py"], now=now),
        _make_commit("a2" * 20, "alice", 5, ["src/billing.py"], now=now),
        _make_commit("a3" * 20, "alice", 8, ["src/billing.py"], now=now),
        _make_commit("a4" * 20, "alice", 10, ["src/billing.py"], now=now),
        # Bob works on shared src/api.py (active)
        _make_commit("b1" * 20, "bob", 3, ["src/api.py"], now=now),
        _make_commit("b2" * 20, "alice", 4, ["src/api.py"], now=now),
        # Carol owned src/legacy_auth.py but has been inactive >180 days (220d ago)
        _make_commit("c1" * 20, "carol", 220, ["src/legacy_auth.py"], now=now),
        _make_commit("c2" * 20, "carol", 225, ["src/legacy_auth.py"], now=now),
        _make_commit("c3" * 20, "carol", 230, ["src/legacy_auth.py"], now=now),
    ]
    team_metrics = compute_ownership_metrics(team_commits, now_utc=now, inactive_days=180)
    assert team_metrics["profile_mode"] == "team"
    assert team_metrics["total_human_contributors"] == 3
    assert team_metrics["active_human_contributors"] == 2
    assert any(item["file"] == "src/billing.py" for item in team_metrics["knowledge_islands"])
    assert any(item["file"] == "src/legacy_auth.py" for item in team_metrics["knowledge_loss_files"])
    finding_kinds = {f.kind for f in team_metrics["findings"]}
    assert "knowledge_island" in finding_kinds
    assert "knowledge_loss" in finding_kinds


def test_calibrate_confidence_reflects_sampling_enrichment_and_truncation():
    from gitlytics.intelligence.scoring import calibrate_confidence

    partial = calibrate_confidence(
        sampled_items=40,
        enriched_ratio=15 / 40,
        truncated=True,
    )
    assert 0.40 <= partial < 0.75

    full = calibrate_confidence(
        sampled_items=40,
        total_estimated=40,
        enriched_ratio=1.0,
        truncated=False,
    )
    assert full == pytest.approx(0.95)

    empty = calibrate_confidence(sampled_items=0, enriched_ratio=0.0, truncated=False)
    assert empty == pytest.approx(0.40)


def test_unified_health_score_solo_fairness_team_weights_and_insufficient_data():
    from gitlytics.intelligence.scoring import (
        compute_unified_health_score,
        health_label_for_score,
    )

    # Unified tier labels
    assert health_label_for_score(80) == "Excellent"
    assert health_label_for_score(79) == "Good"
    assert health_label_for_score(65) == "Good"
    assert health_label_for_score(64) == "Fair"
    assert health_label_for_score(45) == "Fair"
    assert health_label_for_score(44) == "Needs Attention"
    assert health_label_for_score(None) == "Insufficient Data"

    # Solo OSS repo with 1 author, strong CI, OSS readiness, and steady releases
    solo_breakdown = compute_unified_health_score(
        profile_mode="solo_oss",
        ci_stats={"total_runs": 50, "pass_rate_pct": 98.0, "head_status": "passing"},
        pr_stats={},
        ownership_stats={"bus_factor": 1, "total_human_contributors": 1, "active_share_pct": 100.0},
        stability_stats={"rework_14d_pct": 8.0, "revert_rate_pct": 0.0, "total_commits": 35},
        oss_readiness={"readiness_pct": 85.0},
        activity_stats={"commits_in_window": 35, "releases_in_window": 3, "days_since_last_commit": 2},
    )
    assert solo_breakdown.score is not None
    assert solo_breakdown.score >= 75
    assert solo_breakdown.label in ("Excellent", "Good")
    assert len(solo_breakdown.pillars) == 4
    assert sum(p.weight for p in solo_breakdown.pillars) == pytest.approx(1.0)
    assert [p.weight for p in solo_breakdown.pillars] == [0.30, 0.25, 0.25, 0.20]
    assert any(b.get("key") == "bus_factor" for b in solo_breakdown.informational_badges)

    # Team mode weights: PR Flow 30%, CI 25%, Bus Factor/Knowledge 25%, Stability 20%
    team_healthy = compute_unified_health_score(
        profile_mode="team",
        ci_stats={"total_runs": 40, "pass_rate_pct": 95.0, "head_status": "passing"},
        pr_stats={"total_prs": 20, "review_coverage_pct": 95.0, "median_merge_hours": 16.0},
        ownership_stats={"bus_factor": 3, "active_share_pct": 100.0, "knowledge_island_count": 0, "knowledge_loss_count": 0},
        stability_stats={"rework_14d_pct": 6.0, "revert_rate_pct": 0.0, "total_commits": 60},
    )
    assert team_healthy.score is not None
    assert team_healthy.score >= 80
    assert team_healthy.label == "Excellent"
    assert [p.weight for p in team_healthy.pillars] == [0.30, 0.25, 0.25, 0.20]

    # Zero observed signals returns Insufficient Data and score None
    empty_breakdown = compute_unified_health_score(
        profile_mode="solo_oss",
        ci_stats={},
        pr_stats={},
        ownership_stats={},
        stability_stats={},
        oss_readiness={},
        activity_stats={},
    )
    assert empty_breakdown.score is None
    assert empty_breakdown.label == "Insufficient Data"


def test_working_agreements_and_deterministic_recommendations():
    from gitlytics.intelligence.models import EngineeringFinding
    from gitlytics.intelligence.scoring import (
        build_deterministic_recommendations,
        evaluate_working_agreements,
    )

    agreements = evaluate_working_agreements(
        {
            "ci_pass_rate_pct": 96.0,
            "rework_14d_pct": 32.0,
            "oss_readiness_pct": 85.0,
        },
        profile_mode="solo_oss",
        custom_rules=[
            {"metric_key": "ci_pass_rate_pct", "operator": ">=", "target_value": 98.0},
            {"metric_key": "days_since_last_commit", "enabled": False},
        ],
    )
    by_key = {item.metric_key: item for item in agreements}
    assert by_key["ci_pass_rate_pct"].status == "drifting"
    assert by_key["ci_pass_rate_pct"].target_value == 98.0
    assert by_key["rework_14d_pct"].status == "drifting"
    assert by_key["oss_readiness_pct"].status == "met"
    assert "days_since_last_commit" not in by_key

    findings = [
        EngineeringFinding(
            id="hotspot:src/core/engine.py",
            kind="churn_hotspot",
            severity="high",
            title="High churn in src/core/engine.py",
            summary="Modified 14 times in 30 days with 35% rework.",
            confidence=0.84,
            file="src/core/engine.py",
            file_bucket="source_code",
        ),
        EngineeringFinding(
            id="ci:head-failing",
            kind="ci_failure",
            severity="high",
            title="Default branch CI failing",
            summary="Latest workflow run failed on main.",
            confidence=0.90,
        ),
    ]
    recs = build_deterministic_recommendations(findings, repo_name="ameyachopade/gitlytics")
    assert len(recs) >= 2
    for rec in recs:
        assert rec["finding_ids"]
        assert rec["how_to_fix"]
        assert rec["agent_prompt"]
        assert "ameyachopade/gitlytics" in rec["agent_prompt"]
        assert rec["provenance"] == "measured"
