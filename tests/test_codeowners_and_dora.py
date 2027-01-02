# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for CODEOWNERS parsing/drift/PR triage and DORA metrics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gitlytics.intelligence import (
    CodeownerRule,
    compute_dora_metrics,
    detect_codeowners_drift,
    parse_codeowners,
    rank_pr_triage_inbox,
    resolve_codeowners_for_path,
)


# ---------------------------------------------------------------------------
# CODEOWNERS parsing and last-match-wins resolution
# ---------------------------------------------------------------------------


def test_parse_codeowners_ignores_comments_blanks_and_flags_unsupported_syntax():
    content = "\n".join(
        [
            "# Global fallback owner",
            "   ",
            "* @core-team  # inline comment",
            "!docs/public/ @docs-team",
            "src/module_[a-z].py @alice",
            r"\#temp.txt @bob",
            r"docs/my\ guide.md @carol",
            "src/generated/",
        ]
    )
    rules, warnings = parse_codeowners(content)

    assert len(rules) == 3
    assert rules[0] == CodeownerRule(pattern="*", owners=("@core-team",), line_number=3)
    assert rules[1] == CodeownerRule(pattern="docs/my guide.md", owners=("@carol",), line_number=7)
    assert rules[2] == CodeownerRule(pattern="src/generated/", owners=(), line_number=8)

    warning_lines = {w["line_number"]: w["code"] for w in warnings}
    assert warning_lines == {
        4: "negation_unsupported",
        5: "character_range_unsupported",
        6: "escaped_hash_unsupported",
    }


def test_resolve_codeowners_github_last_match_wins_and_glob_semantics():
    content = "\n".join(
        [
            "* @default-owner",
            "*.py @python-team",
            "/README.md @root-docs",
            "docs/* @docs-direct",
            "/docs/ @docs-root-tree",
            "apps/ @apps-anywhere",
            "src/**/*.py @src-python",
            "src/payments/*.py @payments-direct",
            "src/payments/generated/",
            "Makefile @build-team",
        ]
    )
    rules, warnings = parse_codeowners(content)
    assert warnings == []

    # Unanchored wildcard & extension rules.
    assert resolve_codeowners_for_path("notes.txt", rules) == ("@default-owner",)
    assert resolve_codeowners_for_path("scripts/tool.py", rules) == ("@python-team",)

    # Leading slash anchors strictly to repo root.
    assert resolve_codeowners_for_path("README.md", rules) == ("@root-docs",)
    assert resolve_codeowners_for_path("sub/README.md", rules) == ("@default-owner",)

    # Trailing slash without leading slash matches any nested directory named apps/.
    assert resolve_codeowners_for_path("apps/web/index.ts", rules) == ("@apps-anywhere",)
    assert resolve_codeowners_for_path("packages/apps/cli/main.go", rules) == ("@apps-anywhere",)

    # Leading + trailing slash /docs/ matches root docs subtree, not nested pkg/docs/.
    assert resolve_codeowners_for_path("docs/getting-started.md", rules) == ("@docs-root-tree",)
    assert resolve_codeowners_for_path("docs/deep/guide.md", rules) == ("@docs-root-tree",)
    assert resolve_codeowners_for_path("pkg/docs/guide.md", rules) == ("@default-owner",)

    # Single-segment * vs multi-segment ** globs.
    assert resolve_codeowners_for_path("src/payments/charge.py", rules) == ("@payments-direct",)
    assert resolve_codeowners_for_path("src/payments/v2/charge.py", rules) == ("@src-python",)
    assert resolve_codeowners_for_path("src/core.py", rules) == ("@src-python",)

    # Empty owners rule clears inherited ownership via last-match-wins.
    assert resolve_codeowners_for_path("src/payments/generated/schema.py", rules) == ()

    # Unanchored filename pattern matches at root and in subdirectories.
    assert resolve_codeowners_for_path("Makefile", rules) == ("@build-team",)
    assert resolve_codeowners_for_path("services/api/Makefile", rules) == ("@build-team",)


def test_single_star_in_directory_does_not_match_nested_subdirectories():
    rules, _ = parse_codeowners("docs/* @direct-only\n")
    assert resolve_codeowners_for_path("docs/intro.md", rules) == ("@direct-only",)
    assert resolve_codeowners_for_path("docs/sub/intro.md", rules) == ()


# ---------------------------------------------------------------------------
# CODEOWNERS drift detection and patch suggestions
# ---------------------------------------------------------------------------


def test_detect_codeowners_drift_flags_unowned_stale_absent_and_emits_patches():
    rules, _ = parse_codeowners(
        "\n".join(
            [
                "src/auth/ @former-dev",
                "src/billing/ @ghost-owner",
                "src/core/ @active-alice",
                "src/infra/ @acme/platform-team",
            ]
        )
    )
    hotspots = [
        {"file": "src/payments/checkout.py", "touches": 18, "score": 92.0},
        {"file": "src/auth/login.py", "touches": 14, "score": 80.0},
        {"file": "src/billing/invoice.py", "touches": 11, "score": 71.0},
        {"file": "src/core/engine.py", "touches": 9, "score": 65.0},
        {"file": "src/infra/deploy.py", "touches": 7, "score": 50.0},
    ]
    ownership_by_file = {
        "src/payments/checkout.py": {
            "primary_author": "active-bob",
            "primary_author_inactive": False,
            "primary_author_inactive_days": 5,
            "contributors": [
                {"author": "dependabot[bot]", "commits": 30, "is_active": True, "inactive_days": 1},
                {"author": "active-bob", "commits": 12, "is_active": True, "inactive_days": 5},
                {"author": "active-carol", "commits": 6, "is_active": True, "inactive_days": 12},
            ],
        },
        "src/auth/login.py": {
            "primary_author": "active-alice",
            "primary_author_inactive": False,
            "primary_author_inactive_days": 3,
            "contributors": [
                {"author": "active-alice", "commits": 10, "is_active": True, "inactive_days": 3},
                {"author": "former-dev", "commits": 4, "is_active": False, "inactive_days": 240},
            ],
        },
        "src/billing/invoice.py": {
            "primary_author": "active-carol",
            "primary_author_inactive": False,
            "primary_author_inactive_days": 8,
        },
        "src/core/engine.py": {
            "primary_author": "active-alice",
            "primary_author_inactive": False,
            "primary_author_inactive_days": 2,
        },
        "src/infra/deploy.py": {
            "primary_author": "active-bob",
            "primary_author_inactive": False,
            "primary_author_inactive_days": 4,
        },
    }

    drift = detect_codeowners_drift(rules, hotspots, ownership_by_file, inactive_days=180)

    assert drift["hotspot_count"] == 5
    assert drift["owned_hotspot_count"] == 4
    assert drift["unowned_hotspot_count"] == 1
    assert drift["coverage_pct"] == 80.0
    # core + infra have healthy owners; auth (inactive) + billing (absent) are stale.
    assert drift["stale_hotspot_count"] == 2
    assert drift["active_coverage_pct"] == 40.0

    unowned = drift["unowned_hotspots"]
    assert len(unowned) == 1
    assert unowned[0]["file"] == "src/payments/checkout.py"
    # Bots excluded from suggested owners.
    assert unowned[0]["suggested_owners"] == ["@active-bob", "@active-carol"]

    stale_by_file = {item["file"]: item for item in drift["stale_owner_hotspots"]}
    assert set(stale_by_file.keys()) == {"src/auth/login.py", "src/billing/invoice.py"}
    assert stale_by_file["src/auth/login.py"]["stale_owners"] == ["@former-dev"]
    assert stale_by_file["src/billing/invoice.py"]["stale_owners"] == ["@ghost-owner"]

    # Copyable CODEOWNERS patch suggestions use active human authors.
    patches = drift["patch_suggestions"]
    assert "/src/payments/checkout.py @active-bob @active-carol" in patches
    assert "/src/auth/login.py @active-alice" in patches
    assert "/src/billing/invoice.py @active-carol" in patches
    assert "dependabot" not in drift["suggested_patch"]


# ---------------------------------------------------------------------------
# PR review triage inbox ranking and tagging
# ---------------------------------------------------------------------------


def test_rank_pr_triage_inbox_priority_ordering_tags_and_reviewers():
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    rules, _ = parse_codeowners("src/payments/ @alice @bob\n")

    open_prs = [
        {
            "number": 101,
            "title": "Small typo fix",
            "author": "carol",
            "created_at": (now - timedelta(hours=6)).isoformat(),
            "additions": 5,
            "deletions": 2,
            "files": ["src/payments/copy.py"],
        },
        {
            "number": 102,
            "title": "Refactor checkout state machine",
            "author": "alice",
            "body": "Co-authored-by: Claude <noreply@anthropic.com>",
            "created_at": (now - timedelta(hours=36)).isoformat(),
            "additions": 420,
            "deletions": 180,
            "files": ["src/payments/checkout.py", "src/unowned/helper.py"],
        },
        {
            "number": 103,
            "title": "Add medium caching layer",
            "author": "dave",
            "created_at": (now - timedelta(hours=30)).isoformat(),
            "additions": 120,
            "deletions": 30,
            "files": ["src/payments/cache.py"],
        },
    ]
    risk_by_pr = {
        101: {"risk_level": "low", "risk_score": 15},
        102: {"risk_level": "high", "risk_score": 88},
        103: {"risk_level": "medium", "risk_score": 52},
    }

    ranked = rank_pr_triage_inbox(
        open_prs,
        risk_by_pr=risk_by_pr,
        codeowner_rules=rules,
        now_utc=now,
    )

    assert [item["number"] for item in ranked] == [102, 103, 101]

    top = ranked[0]
    assert top["wait_hours"] == pytest.approx(36.0, abs=0.01)
    assert top["priority_score"] > ranked[1]["priority_score"] > ranked[2]["priority_score"]
    assert set(top["tags"]) == {"High Risk", "Waiting >24h", "Missing Owner", "AI-Authored"}
    # PR author @alice is excluded from suggested_reviewers.
    assert top["suggested_reviewers"] == ["@bob"]

    second = ranked[1]
    assert "Waiting >24h" in second["tags"]
    assert "High Risk" not in second["tags"]
    assert "Missing Owner" not in second["tags"]
    assert "AI-Authored" not in second["tags"]
    assert second["suggested_reviewers"] == ["@alice", "@bob"]

    third = ranked[2]
    assert third["tags"] == []


# ---------------------------------------------------------------------------
# DORA metrics engine
# ---------------------------------------------------------------------------


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def test_dora_elite_band_with_production_filtering_and_mttr():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    deployments = []
    commits = []

    # 30 daily production deploys over 30 days (7.0/week -> Elite), 2h lead time (Elite).
    for day_offset in range(29, -1, -1):
        deploy_dt = now - timedelta(days=day_offset)
        commit_dt = deploy_dt - timedelta(hours=2)
        sha = f"sha-prod-{day_offset}"
        commits.append({"sha": sha, "committed_at": _iso(commit_dt), "message": f"feat: day {day_offset}"})
        deployments.append(
            {
                "environment": "Production",
                "head_sha": sha,
                "status": "success",
                "created_at": _iso(deploy_dt),
            }
        )

    # Add 1 failed prod deploy that recovered 30 minutes later (CFR ~3.2% Elite, MTTR 30m Elite).
    fail_dt = now - timedelta(days=5, minutes=30)
    deployments.append(
        {
            "environment": "prod-us-east",
            "head_sha": "sha-fail",
            "status": "failure",
            "created_at": _iso(fail_dt),
        }
    )

    # Staging failures must be ignored because production deployments exist.
    for i in range(10):
        deployments.append(
            {
                "environment": "staging",
                "head_sha": f"sha-stg-{i}",
                "status": "failure",
                "created_at": _iso(now - timedelta(days=i + 1)),
            }
        )

    result = compute_dora_metrics(deployments, [], commits, window_days=30, now_utc=now)

    assert result["provenance"] == "github_deployments"
    assert result["environment_filter"] == "production"
    assert result["deployment_frequency_per_week"] == 7.0
    assert result["lead_time_hours"] == 2.0
    assert result["change_failure_rate_pct"] == pytest.approx(3.2, abs=0.1)
    assert result["mttr_minutes"] == 30.0
    assert result["metric_bands"] == {
        "deployment_frequency": "Elite",
        "lead_time": "Elite",
        "change_failure_rate": "Elite",
        "mttr": "Elite",
        "deployment_rework_rate": "Elite",
    }
    assert result["band"] == "Elite"


def test_dora_high_medium_low_bands_and_revert_cfr():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)

    # High band: 8 deploys in 30d (~1.87/wk High), 48h lead time (High),
    # 1 revert within 24h out of 8 (12.5% High), 180m MTTR (High).
    high_deploys = []
    high_commits = []
    for idx in range(8):
        dt = now - timedelta(days=28 - idx * 4)
        sha = f"high-{idx}"
        high_deploys.append({"environment": "live", "head_sha": sha, "status": "success", "created_at": _iso(dt)})
        high_commits.append({"sha": sha, "committed_at": _iso(dt - timedelta(hours=48)), "message": "feat: update"})

    # Add a revert commit 4 hours after deploy #2 (counts as change failure within 24h)
    # and a revert commit 36 hours after deploy #5 (outside 24h, must NOT count).
    high_commits.append(
        {
            "sha": "rev-1",
            "committed_at": _iso(now - timedelta(days=20) + timedelta(hours=4)),
            "message": "Revert \"feat: update\"",
        }
    )
    high_commits.append(
        {
            "sha": "rev-late",
            "committed_at": _iso(now - timedelta(days=8) + timedelta(hours=36)),
            "message": "Revert old migration",
        }
    )

    high_res = compute_dora_metrics(high_deploys, [], high_commits, window_days=30, now_utc=now)
    assert high_res["provenance"] == "github_deployments"
    assert high_res["counts"]["revert_or_hotfix_failures"] == 1
    assert high_res["change_failure_rate_pct"] == 12.5
    assert high_res["metric_bands"]["deployment_frequency"] == "High"
    assert high_res["metric_bands"]["lead_time"] == "High"
    assert high_res["metric_bands"]["change_failure_rate"] == "High"
    assert high_res["band"] == "High"

    # Medium band: 2 deploys in 30d (0.47/wk Medium), 10d lead time (240h Medium),
    # 1 failed deploy out of 4 total -> 25% CFR (Medium), 2d MTTR (2880m Medium).
    med_deploys = [
        {"environment": "release", "head_sha": "m1", "status": "success", "created_at": _iso(now - timedelta(days=22))},
        {"environment": "release", "head_sha": "m2", "status": "error", "created_at": _iso(now - timedelta(days=12))},
        {"environment": "release", "head_sha": "m3", "status": "success", "created_at": _iso(now - timedelta(days=10))},
        {"environment": "release", "head_sha": "m4", "status": "success", "created_at": _iso(now - timedelta(days=2))},
    ]
    med_commits = [
        {"sha": "m1", "committed_at": _iso(now - timedelta(days=32)), "message": "feat: m1"},
        {"sha": "m3", "committed_at": _iso(now - timedelta(days=20)), "message": "feat: m3"},
        {"sha": "m4", "committed_at": _iso(now - timedelta(days=12)), "message": "feat: m4"},
    ]
    med_res = compute_dora_metrics(med_deploys, [], med_commits, window_days=30, now_utc=now)
    assert med_res["change_failure_rate_pct"] == 25.0
    assert med_res["mttr_minutes"] == 2880.0
    assert med_res["metric_bands"]["lead_time"] == "Medium"
    assert med_res["metric_bands"]["change_failure_rate"] == "Medium"
    assert med_res["metric_bands"]["mttr"] == "Medium"
    assert med_res["band"] == "Medium"

    # Low band: 1 deploy in 60d (~0.12/wk Low), 40d lead time (960h Low),
    # 2 failed out of 3 (66.7% Low), 10d MTTR (14400m Low).
    low_deploys = [
        {"environment": "production", "head_sha": "l1", "status": "failure", "created_at": _iso(now - timedelta(days=25))},
        {"environment": "production", "head_sha": "l2", "status": "failure", "created_at": _iso(now - timedelta(days=20))},
        {"environment": "production", "head_sha": "l3", "status": "success", "created_at": _iso(now - timedelta(days=15))},
    ]
    low_commits = [
        {"sha": "l3", "committed_at": _iso(now - timedelta(days=55)), "message": "feat: slow change"},
    ]
    low_res = compute_dora_metrics(low_deploys, [], low_commits, window_days=60, now_utc=now)
    assert low_res["mttr_minutes"] == 14400.0
    assert low_res["metric_bands"] == {
        "deployment_frequency": "Low",
        "lead_time": "Low",
        "change_failure_rate": "Low",
        "mttr": "Low",
        "deployment_rework_rate": "Elite",
    }
    assert low_res["band"] == "Low"


def test_dora_releases_fallback_and_insufficient_data_provenance():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    releases = [
        {"tag_name": "v1.0.0", "published_at": _iso(now - timedelta(days=20)), "draft": False, "prerelease": False},
        {"tag_name": "v1.1.0", "published_at": _iso(now - timedelta(days=10)), "draft": False, "prerelease": False},
        {"tag_name": "v1.2.0-rc1", "published_at": _iso(now - timedelta(days=5)), "draft": False, "prerelease": True},
        {"tag_name": "v1.2.0", "published_at": _iso(now - timedelta(days=2)), "draft": False, "prerelease": False},
    ]
    commits = [
        {"sha": "c1", "committed_at": _iso(now - timedelta(days=21)), "message": "feat: one"},
        {"sha": "c2", "committed_at": _iso(now - timedelta(days=11)), "message": "feat: two"},
        {"sha": "c3", "committed_at": _iso(now - timedelta(days=3)), "message": "feat: three"},
    ]

    fallback = compute_dora_metrics([], releases, commits, window_days=30, now_utc=now)
    assert fallback["provenance"] == "github_releases_fallback"
    assert fallback["counts"]["successful_deployments"] == 3
    assert fallback["lead_time_hours"] == 24.0
    assert fallback["change_failure_rate_pct"] == 0.0

    empty = compute_dora_metrics([], [], [], window_days=30, now_utc=now)
    assert empty["provenance"] == "insufficient_data"
    assert empty["band"] == "Insufficient Data"
    assert empty["deployment_frequency_per_week"] is None
    assert empty["lead_time_hours"] is None
    assert empty["change_failure_rate_pct"] is None
    assert empty["mttr_minutes"] is None


def test_dora_non_prod_fallback_preprod_guard_hotfix_cfr_and_multi_incident_mttr():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)

    # When no prod env exists, fall back to all deployments while keeping github_deployments provenance.
    non_prod_deploys = [
        {"environment": "staging", "head_sha": "s1", "status": "success", "created_at": _iso(now - timedelta(days=10))},
        {"environment": "qa", "head_sha": "s2", "status": "success", "created_at": _iso(now - timedelta(days=5))},
    ]
    non_prod_res = compute_dora_metrics(non_prod_deploys, [], [], window_days=30, now_utc=now)
    assert non_prod_res["provenance"] == "github_deployments"
    assert non_prod_res["environment_filter"] == "all_deployments_fallback"
    assert non_prod_res["counts"]["successful_deployments"] == 2

    # When prod exists, preprod must be excluded; multiple incidents compute median MTTR;
    # hotfix commits within 24h contribute to CFR.
    mixed_deploys = [
        {"environment": "preprod", "head_sha": "pp1", "status": "failure", "created_at": _iso(now - timedelta(days=20))},
        {"environment": "production", "head_sha": "p1", "status": "failure", "created_at": _iso(now - timedelta(days=18, minutes=20))},
        {"environment": "production", "head_sha": "p2", "status": "success", "created_at": _iso(now - timedelta(days=18))},
        {"environment": "production", "head_sha": "p3", "status": "failure", "created_at": _iso(now - timedelta(days=10, minutes=100))},
        {"environment": "production", "head_sha": "p4", "status": "success", "created_at": _iso(now - timedelta(days=10))},
        {"environment": "production", "head_sha": "p5", "status": "failure", "created_at": _iso(now - timedelta(days=4, minutes=40))},
        {"environment": "production", "head_sha": "p6", "status": "success", "created_at": _iso(now - timedelta(days=4))},
        {"environment": "production", "head_sha": "p7", "status": "success", "created_at": _iso(now - timedelta(days=2))},
    ]
    commits = [
        {
            "sha": "hf1",
            "committed_at": _iso(now - timedelta(days=2) + timedelta(hours=3)),
            "message": "hotfix: guard nil payload",
        }
    ]
    # Also test default now_utc=None anchoring to latest deployment timestamp.
    res = compute_dora_metrics(mixed_deploys, [], commits, window_days=30)
    assert res["environment_filter"] == "production"
    # Incidents: 20m, 100m, 40m -> median 40.0m.
    assert res["mttr_minutes"] == 40.0
    assert res["counts"]["mttr_incidents"] == 3
    assert res["counts"]["failed_deployments"] == 3
    assert res["counts"]["revert_or_hotfix_failures"] == 1
    assert res["counts"]["total_deployments"] == 7


def test_pr_triage_edge_cases_closed_pr_skipped_and_empty_codeowners():
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    open_prs = [
        {
            "number": 1,
            "state": "closed",
            "title": "Already closed",
            "author": "alice",
            "created_at": _iso(now - timedelta(hours=50)),
        },
        {
            "number": 2,
            "state": "open",
            "title": "Copilot PR with no requested reviewers",
            "author": "alice",
            "labels": [{"name": "ai-assisted"}],
            "created_at": _iso(now - timedelta(hours=10)),
            "additions": 30,
            "deletions": 10,
        },
        {
            "number": 3,
            "state": "open",
            "title": "Assigned human PR",
            "author": "bob",
            "requested_reviewers": [{"login": "carol"}],
            "created_at": _iso(now - timedelta(hours=10)),
            "additions": 30,
            "deletions": 10,
        },
    ]
    ranked = rank_pr_triage_inbox(
        open_prs,
        risk_by_pr={2: {"risk_score": 75}, 3: {"risk_level": "low"}},
        codeowner_rules=(),
        now_utc=now,
    )
    assert [item["number"] for item in ranked] == [2, 3]
    assert set(ranked[0]["tags"]) == {"High Risk", "Missing Owner", "AI-Authored"}
    assert "Missing Owner" not in ranked[1]["tags"]


def test_rank_pr_triage_inbox_marks_missing_risk_unassessed():
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    open_prs = [
        {
            "number": 10,
            "state": "open",
            "title": "PR with explicit low risk",
            "author": "alice",
            "created_at": _iso(now - timedelta(hours=8)),
            "additions": 20,
            "deletions": 5,
        },
        {
            "number": 11,
            "state": "open",
            "title": "PR with no risk inputs",
            "author": "bob",
            "created_at": _iso(now - timedelta(hours=12)),
            "additions": 20,
            "deletions": 5,
        },
        {
            "number": 12,
            "state": "open",
            "title": "PR with score-only medium risk",
            "author": "carol",
            "created_at": _iso(now - timedelta(hours=8)),
            "additions": 20,
            "deletions": 5,
        },
    ]

    ranked = rank_pr_triage_inbox(
        open_prs,
        risk_by_pr={
            10: {"risk_level": "low", "risk_score": 15},
            12: {"risk_score": 55},
        },
        codeowner_rules=(),
        now_utc=now,
    )
    by_num = {item["number"]: item for item in ranked}

    assert by_num[10]["risk_assessed"] is True
    assert by_num[10]["risk_level"] == "low"

    assert by_num[12]["risk_assessed"] is True
    assert by_num[12]["risk_level"] == "medium"

    # Unassessed PR must never be coerced to "low", while preserving legacy weight 1.0 for sorting.
    assert by_num[11]["risk_assessed"] is False
    assert by_num[11]["risk_level"] == "unknown"
    assert by_num[11]["risk_score"] is None
    assert by_num[11]["risk_weight"] == 1.0
    assert [item["number"] for item in ranked] == [12, 11, 10]


def test_codeowners_and_dora_do_not_eagerly_import_pandas():
    import subprocess
    import sys

    code = (
        "import sys; "
        "import gitlytics.intelligence.codeowners; "
        "import gitlytics.intelligence.dora; "
        "assert 'pandas' not in sys.modules, 'pandas was eagerly imported'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

