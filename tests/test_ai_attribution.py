# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for AI attribution classification, cohort survival, suppression, and review concentration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gitlytics.intelligence.ai_durability import (
    classify_attribution,
    compute_ai_durability_scorecard,
    compute_cohort_survival,
    evaluate_review_concentration,
)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# classify_attribution
# ---------------------------------------------------------------------------


def test_classify_attribution_empty_change_is_unknown():
    res = classify_attribution({})
    assert res == {"kind": "unknown", "confidence": "unknown", "evidence": []}


def test_classify_attribution_explicit_ai_metadata_is_confirmed():
    res_flag = classify_attribution({"ai_assisted": True})
    assert res_flag["kind"] == "ai_assisted"
    assert res_flag["confidence"] == "confirmed"
    assert res_flag["evidence"]

    res_coauthor = classify_attribution(
        {"co_authored_by": "Claude <noreply@anthropic.com>"}
    )
    assert res_coauthor["kind"] == "ai_assisted"
    assert res_coauthor["confidence"] == "confirmed"
    assert any("claude" in e.lower() for e in res_coauthor["evidence"])

    res_trailer = classify_attribution(
        {"message": "feat: add parser\n\nCo-authored-by: GitHub Copilot <copilot@github.com>"}
    )
    assert res_trailer["kind"] == "ai_assisted"
    assert res_trailer["confidence"] == "confirmed"
    assert res_trailer["evidence"]

    res_label = classify_attribution({"labels": ["ai-assisted", "bug"]})
    assert res_label["kind"] == "ai_assisted"
    assert res_label["confidence"] == "confirmed"
    assert any("label" in e.lower() for e in res_label["evidence"])


def test_classify_attribution_explicit_unassisted_kept_separate_from_unknown():
    res_false = classify_attribution({"ai_assisted": False})
    assert res_false["kind"] == "unassisted"
    assert res_false["confidence"] == "confirmed"
    assert res_false["evidence"]

    res_human = classify_attribution({"human_authored": True})
    assert res_human["kind"] == "unassisted"
    assert res_human["confidence"] == "confirmed"
    assert res_human["evidence"]

    assert res_false["kind"] != classify_attribution({})["kind"]


def test_classify_attribution_heuristics_are_inferred_not_confirmed():
    res_branch = classify_attribution({"head_ref": "devin/fix-retry-loop"})
    assert res_branch["kind"] == "ai_assisted"
    assert res_branch["confidence"] == "inferred"
    assert any(e.startswith("heuristic:") for e in res_branch["evidence"])

    res_bot = classify_attribution({"author": {"login": "sweep-ai[bot]"}})
    assert res_bot["kind"] == "ai_assisted"
    assert res_bot["confidence"] == "inferred"
    assert any(e.startswith("heuristic:") for e in res_bot["evidence"])


# ---------------------------------------------------------------------------
# Cohort survival horizons (7d / 30d / 90d) and maturity eligibility
# ---------------------------------------------------------------------------


def test_cohort_survival_90d_is_none_for_20_day_old_changes():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    merged_at = _iso(now - timedelta(days=20))
    prs = [
        {
            "id": f"ai-{i}",
            "ai_assisted": True,
            "merged": True,
            "merged_at": merged_at,
            "files": [f"src/mod_{i}.py"],
        }
        for i in range(4)
    ] + [
        {
            "id": f"hu-{i}",
            "ai_assisted": False,
            "merged": True,
            "merged_at": merged_at,
            "files": [f"src/hu_{i}.py"],
        }
        for i in range(4)
    ]

    res = compute_cohort_survival(prs, [], now_utc=now)
    assert res["cohorts"]["ai_assisted"]["survival_90d"] is None
    assert res["cohorts"]["ai_assisted"]["survival_30d"] is None
    assert res["cohorts"]["ai_assisted"]["survival_7d"] == 100.0
    assert res["cohorts"]["unassisted"]["survival_90d"] is None
    assert res["cohorts"]["unassisted"]["survival_7d"] == 100.0


def test_cohort_survival_computes_7_30_90_for_mature_changes():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    merged_dt = now - timedelta(days=100)
    prs = [
        {
            "id": f"ai-{i}",
            "ai_assisted": True,
            "merged": True,
            "merged_at": _iso(merged_dt),
            "merge_commit_sha": f"ai-sha-{i}",
            "files": [f"src/ai_{i}.py"],
        }
        for i in range(4)
    ] + [
        {
            "id": f"hu-{i}",
            "ai_assisted": False,
            "merged": True,
            "merged_at": _iso(merged_dt),
            "merge_commit_sha": f"hu-sha-{i}",
            "files": [f"src/hu_{i}.py"],
        }
        for i in range(4)
    ]
    # ai_0 reworked at day 3 (fails 7d, 30d, 90d), ai_1 reworked at day 20 (passes 7d, fails 30d, 90d),
    # ai_2 reworked at day 60 (passes 7d & 30d, fails 90d), ai_3 untouched (passes all).
    commits = [
        {
            "sha": "fix-ai-0",
            "committed_at": _iso(merged_dt + timedelta(days=3)),
            "subject": "fix: ai_0",
            "files": [{"path": "src/ai_0.py", "changes": 5}],
        },
        {
            "sha": "fix-ai-1",
            "committed_at": _iso(merged_dt + timedelta(days=20)),
            "subject": "fix: ai_1",
            "files": [{"path": "src/ai_1.py", "changes": 5}],
        },
        {
            "sha": "fix-ai-2",
            "committed_at": _iso(merged_dt + timedelta(days=60)),
            "subject": "fix: ai_2",
            "files": [{"path": "src/ai_2.py", "changes": 5}],
        },
    ]

    res = compute_cohort_survival(prs, commits, now_utc=now)
    ai = res["cohorts"]["ai_assisted"]
    assert ai["suppressed"] is False
    assert ai["survival_7d"] == 75.0
    assert ai["survival_30d"] == 50.0
    assert ai["survival_90d"] == 25.0

    hu = res["cohorts"]["unassisted"]
    assert hu["suppressed"] is False
    assert hu["survival_7d"] == 100.0
    assert hu["survival_30d"] == 100.0
    assert hu["survival_90d"] == 100.0
    assert res["complementary_suppression_applied"] is False
    assert res["totals"] is not None
    assert res["deltas"]["survival_90d_pp"] == -75.0


# ---------------------------------------------------------------------------
# Minimum cohort floor (>= 3) & complementary suppression
# ---------------------------------------------------------------------------


def test_cohort_survival_enforces_complementary_suppression_when_cohort_under_floor():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    merged_at = _iso(now - timedelta(days=100))
    # Only 2 AI PRs (< 3 floor) and 5 unassisted PRs -> AI suppressed, AND totals/deltas withheld
    # so the suppressed count (2) cannot be reconstructed by subtracting 5 from 7.
    prs = [
        {"id": f"ai-{i}", "ai_assisted": True, "merged": True, "merged_at": merged_at, "files": [f"src/a{i}.py"]}
        for i in range(2)
    ] + [
        {"id": f"hu-{i}", "ai_assisted": False, "merged": True, "merged_at": merged_at, "files": [f"src/h{i}.py"]}
        for i in range(5)
    ]

    res = compute_cohort_survival(prs, [], now_utc=now)
    assert res["cohorts"]["ai_assisted"]["suppressed"] is True
    assert res["cohorts"]["ai_assisted"]["pr_count"] is None
    assert res["cohorts"]["ai_assisted"]["survival_7d"] is None
    assert res["cohorts"]["ai_assisted"]["survival_30d"] is None
    assert res["cohorts"]["ai_assisted"]["survival_90d"] is None

    assert res["complementary_suppression_applied"] is True
    assert res["totals"] is None
    assert res["deltas"] is None
    assert res["cohorts"]["unassisted"]["share_pct"] is None


def test_cohort_survival_enforces_per_horizon_complementary_suppression():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    mature_90d = _iso(now - timedelta(days=100))
    mature_40d = _iso(now - timedelta(days=40))

    # Cohort A (ai_assisted): 5 PRs total (>= 3), but only 2 are mature at 90d (< 3).
    # Cohort B (unassisted): 5 PRs total, all 5 mature at 90d.
    prs = (
        [
            {"id": f"ai-old-{i}", "ai_assisted": True, "merged": True, "merged_at": mature_90d, "files": [f"src/ao{i}.py"]}
            for i in range(2)
        ]
        + [
            {"id": f"ai-mid-{i}", "ai_assisted": True, "merged": True, "merged_at": mature_40d, "files": [f"src/am{i}.py"]}
            for i in range(3)
        ]
        + [
            {"id": f"hu-old-{i}", "ai_assisted": False, "merged": True, "merged_at": mature_90d, "files": [f"src/ho{i}.py"]}
            for i in range(5)
        ]
    )

    res = compute_cohort_survival(prs, [], now_utc=now)
    assert res["cohorts"]["ai_assisted"]["suppressed"] is False
    assert res["cohorts"]["ai_assisted"]["pr_count"] == 5
    # 90d horizon must withhold cohort A eligible count, totals, and delta to prevent subtraction leaks
    assert res["cohorts"]["ai_assisted"]["eligible_90d"] is None
    assert res["cohorts"]["ai_assisted"]["survival_90d"] is None
    assert res["totals"] is not None
    assert res["totals"]["eligible_90d"] is None
    assert res["totals"]["survival_90d"] is None
    assert res["deltas"] is not None
    assert res["deltas"]["survival_90d_pp"] is None
    assert 90 in res["suppressed_horizons"]
    assert res["complementary_suppression_applied"] is True
    # 7d and 30d horizons have >= 3 eligible in both cohorts and stay intact
    assert res["totals"]["eligible_7d"] == 10
    assert res["totals"]["survival_7d"] == 100.0
    assert res["totals"]["eligible_30d"] == 10
    assert res["totals"]["survival_30d"] == 100.0


# ---------------------------------------------------------------------------
# Review concentration / overload warnings (>= 10 observed reviews)
# ---------------------------------------------------------------------------


def test_review_concentration_requires_at_least_10_reviews():
    single = evaluate_review_concentration([{"reviewer": "alice"}])
    assert single["observed_reviews"] == 1
    assert single["overload_warning"] is False
    assert single["sufficient_sample"] is False
    assert single["top_reviewer_share_pct"] is None

    nine = evaluate_review_concentration([{"reviewer": "alice"} for _ in range(9)])
    assert nine["observed_reviews"] == 9
    assert nine["overload_warning"] is False
    assert nine["sufficient_sample"] is False

    ten_concentrated = evaluate_review_concentration(
        [{"reviewer": "alice"} for _ in range(7)] + [{"reviewer": "bob"} for _ in range(3)]
    )
    assert ten_concentrated["observed_reviews"] == 10
    assert ten_concentrated["sufficient_sample"] is True
    assert ten_concentrated["overload_warning"] is True
    assert ten_concentrated["top_reviewer_share_pct"] == 70.0
    # Never emit individual reviewer names or performance ratings
    serialized = str(ten_concentrated).lower()
    assert "alice" not in serialized
    assert "bob" not in serialized
    assert "rating" not in serialized


def test_scorecard_preserves_legacy_14d_and_attaches_cohort_survival():
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)
    merged_at = _iso(now - timedelta(days=20))
    prs = [
        {"id": f"ai-{i}", "ai_assisted": True, "merged": True, "merged_at": merged_at, "files": [f"src/a{i}.py"]}
        for i in range(3)
    ] + [
        {"id": f"hu-{i}", "ai_assisted": False, "merged": True, "merged_at": merged_at, "files": [f"src/h{i}.py"]}
        for i in range(3)
    ]

    scorecard = compute_ai_durability_scorecard(
        prs,
        [],
        now_utc=now,
        reviews=[{"reviewer": "alice"}],
    )
    assert scorecard["status"] == "ready"
    assert "rework_14d_pct" in scorecard["ai_assisted"]
    assert scorecard["cohort_survival"]["cohorts"]["ai_assisted"]["survival_90d"] is None
    assert scorecard["review_concentration"]["overload_warning"] is False
