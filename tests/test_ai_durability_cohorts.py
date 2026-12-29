# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for 3-cohort AI durability classification (agentic, ai_assisted, unassisted)."""

from __future__ import annotations

import json

import pytest

from gitlytics.intelligence import compute_ai_durability_scorecard


def _make_pr(
    number: int,
    author: str,
    created_at: str,
    merged_at: str,
    files: list[str],
    *,
    title: str = "",
    body: str = "",
    head_ref: str = "",
    ci_first_pass: bool = True,
    merge_commit_sha: str = "",
    state: str = "merged",
) -> dict:
    pr: dict = {
        "number": number,
        "author": author,
        "title": title or f"PR #{number}",
        "created_at": created_at,
        "merged_at": merged_at,
        "state": state,
        "files": files,
        "body": body,
        "ci_first_pass": ci_first_pass,
        "merge_commit_sha": merge_commit_sha or f"sha-pr-{number}",
    }
    if head_ref:
        pr["head_ref"] = head_ref
    return pr


def test_ai_durability_classifies_three_cohorts_and_preserves_legacy_keys():
    prs = [
        # 3 agentic PRs (autonomous coding agents via login, branch, and trailer/title signals)
        _make_pr(
            1,
            "copilot-swe-agent[bot]",
            "2026-01-01T00:00:00Z",
            "2026-01-01T02:00:00Z",
            ["src/agent/one.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            2,
            "devin-ai-integration[bot]",
            "2026-01-02T00:00:00Z",
            "2026-01-02T04:00:00Z",
            ["src/agent/two.py"],
            ci_first_pass=False,
        ),
        _make_pr(
            3,
            "alice",
            "2026-01-03T00:00:00Z",
            "2026-01-03T06:00:00Z",
            ["src/agent/three.py"],
            head_ref="codex/fix-cache",
            title="[codex] Fix cache eviction",
            ci_first_pass=True,
        ),
        # 3 human-authored AI-assisted PRs
        _make_pr(
            4,
            "bob",
            "2026-01-01T00:00:00Z",
            "2026-01-01T05:00:00Z",
            ["src/assist/one.py"],
            body="Co-authored-by: Claude <noreply@anthropic.com>",
            ci_first_pass=True,
        ),
        _make_pr(
            5,
            "carol",
            "2026-01-02T00:00:00Z",
            "2026-01-02T07:00:00Z",
            ["src/assist/two.py"],
            body="Co-authored-by: Cursor <cursor@cursor.sh>",
            ci_first_pass=False,
        ),
        _make_pr(
            6,
            "dave",
            "2026-01-03T00:00:00Z",
            "2026-01-03T03:00:00Z",
            ["src/assist/three.py"],
            body="Co-authored-by: Windsurf <noreply@codeium.com>",
            ci_first_pass=True,
        ),
        # 3 unassisted human PRs
        _make_pr(
            7,
            "erin",
            "2026-01-01T00:00:00Z",
            "2026-01-01T10:00:00Z",
            ["src/human/one.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            8,
            "frank",
            "2026-01-02T00:00:00Z",
            "2026-01-02T12:00:00Z",
            ["src/human/two.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            9,
            "grace",
            "2026-01-03T00:00:00Z",
            "2026-01-03T08:00:00Z",
            ["src/human/three.py"],
            ci_first_pass=True,
        ),
        # Dependency bots must remain excluded (never enter agentic or ai_assisted).
        _make_pr(
            10,
            "dependabot[bot]",
            "2026-01-04T00:00:00Z",
            "2026-01-04T01:00:00Z",
            ["requirements.txt"],
            body="Bump openai-codex SDK",
        ),
        _make_pr(
            11,
            "renovate[bot]",
            "2026-01-04T00:00:00Z",
            "2026-01-04T01:00:00Z",
            ["package.json"],
            head_ref="renovate/devin-sdk",
        ),
    ]

    commits = [
        # Rework within 14d for 1 agentic file, 2 ai_assisted files, 0 human files.
        {
            "sha": "fix-a1",
            "date": "2026-01-04T00:00:00Z",
            "subject": "fix: agent follow-up",
            "files": [{"path": "src/agent/one.py", "changes": 8}],
        },
        {
            "sha": "fix-s1",
            "date": "2026-01-05T00:00:00Z",
            "subject": "fix: assisted one",
            "files": [{"path": "src/assist/one.py", "changes": 5}],
        },
        {
            "sha": "fix-s2",
            "date": "2026-01-06T00:00:00Z",
            "subject": "fix: assisted two",
            "files": [{"path": "src/assist/two.py", "changes": 6}],
        },
    ]

    ast_by_file = {
        "src/agent/one.py": {"incoming_importers": 3},
        "src/agent/two.py": {"incoming_importers": 6},
        "src/agent/three.py": {"incoming_importers": 3},
        "src/assist/one.py": {"incoming_importers": 2},
        "src/assist/two.py": {"incoming_importers": 4},
        "src/assist/three.py": {"incoming_importers": 3},
        "src/human/one.py": {"incoming_importers": 1},
        "src/human/two.py": {"incoming_importers": 2},
        "src/human/three.py": {"incoming_importers": 3},
    }

    card = compute_ai_durability_scorecard(prs, commits, ast_by_file=ast_by_file, min_cohort_size=3)

    # Legacy top-level contract preserved.
    assert card["status"] == "ready"
    assert card["excluded_bot_pr_count"] == 2
    assert card["total_merged_prs"] == 9
    assert card["ai_assisted"]["pr_count"] == 6
    assert card["human_only"]["pr_count"] == 3
    assert "delta" in card
    assert "ai_tools_breakdown" in card
    assert "rework_hotspots" in card

    # New 3-cohort breakdown.
    cohorts = card["cohorts"]
    assert set(cohorts.keys()) == {"agentic", "ai_assisted", "unassisted"}

    agentic = cohorts["agentic"]
    assert agentic["pr_count"] == 3
    assert agentic["insufficient_sample"] is False
    assert agentic["rework_14d_pct"] == pytest.approx(33.3, abs=0.1)
    assert agentic["median_cycle_hours"] == 4.0
    assert agentic["ci_first_pass_pct"] == pytest.approx(66.7, abs=0.1)
    assert agentic["avg_ast_blast_radius"] == 4.0

    assisted = cohorts["ai_assisted"]
    assert assisted["pr_count"] == 3
    assert assisted["insufficient_sample"] is False
    assert assisted["rework_14d_pct"] == pytest.approx(66.7, abs=0.1)
    assert assisted["median_cycle_hours"] == 5.0
    assert assisted["ci_first_pass_pct"] == pytest.approx(66.7, abs=0.1)
    assert assisted["avg_ast_blast_radius"] == 3.0

    unassisted = cohorts["unassisted"]
    assert unassisted["pr_count"] == 3
    assert unassisted["insufficient_sample"] is False
    assert unassisted["rework_14d_pct"] == 0.0
    assert unassisted["median_cycle_hours"] == 10.0
    assert unassisted["ci_first_pass_pct"] == 100.0
    assert unassisted["avg_ast_blast_radius"] == 2.0

    # Anti-surveillance invariant: zero per-author keys or developer names anywhere.
    serialized = json.dumps(card)
    for forbidden in (
        "alice",
        "bob",
        "carol",
        "dave",
        "erin",
        "frank",
        "grace",
        "by_author",
        "per_author",
        "authors",
        "developers",
        "leaderboard",
    ):
        assert forbidden not in serialized


def test_ai_durability_recognizes_all_autonomous_agent_signals():
    prs = [
        _make_pr(1, "sweep-ai[bot]", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", ["a.py"]),
        _make_pr(2, "openhands-agent[bot]", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", ["b.py"]),
        _make_pr(3, "aider-bot", "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z", ["c.py"]),
        _make_pr(4, "google-labs-jules[bot]", "2026-01-01T00:00:00Z", "2026-01-01T04:00:00Z", ["d.py"]),
        _make_pr(
            5,
            "alice",
            "2026-01-01T00:00:00Z",
            "2026-01-01T05:00:00Z",
            ["e.py"],
            body="Co-authored-by: claude-code <noreply@anthropic.com>",
        ),
        _make_pr(
            6,
            "bob",
            "2026-01-01T00:00:00Z",
            "2026-01-01T06:00:00Z",
            ["f.py"],
            head_ref="devin/fix-null-check",
        ),
        # Human PR with a non-agentic co-author trailer belongs in ai_assisted.
        _make_pr(
            7,
            "carol",
            "2026-01-01T00:00:00Z",
            "2026-01-01T07:00:00Z",
            ["g.py"],
            body="Co-authored-by: Claude <noreply@anthropic.com>",
        ),
    ]

    card = compute_ai_durability_scorecard(prs, [], min_cohort_size=1)
    assert card["cohorts"]["agentic"]["pr_count"] == 6
    assert card["cohorts"]["ai_assisted"]["pr_count"] == 1
    assert card["cohorts"]["unassisted"]["pr_count"] == 0


def test_ai_durability_cohort_insufficient_sample_suppresses_small_cohort_metrics():
    prs = [
        _make_pr(1, "copilot-swe-agent[bot]", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", ["a.py"]),
        _make_pr(
            2,
            "alice",
            "2026-01-01T00:00:00Z",
            "2026-01-01T03:00:00Z",
            ["b.py"],
            body="Co-authored-by: Claude <noreply@anthropic.com>",
        ),
        _make_pr(3, "bob", "2026-01-01T00:00:00Z", "2026-01-01T04:00:00Z", ["c.py"]),
        _make_pr(4, "carol", "2026-01-02T00:00:00Z", "2026-01-02T06:00:00Z", ["d.py"]),
        _make_pr(5, "dave", "2026-01-03T00:00:00Z", "2026-01-03T08:00:00Z", ["e.py"]),
    ]

    card = compute_ai_durability_scorecard(prs, [], min_cohort_size=3)
    cohorts = card["cohorts"]

    assert cohorts["agentic"] == {
        "pr_count": 1,
        "rework_14d_pct": None,
        "median_cycle_hours": None,
        "ci_first_pass_pct": None,
        "avg_ast_blast_radius": None,
        "insufficient_sample": True,
    }
    assert cohorts["ai_assisted"] == {
        "pr_count": 1,
        "rework_14d_pct": None,
        "median_cycle_hours": None,
        "ci_first_pass_pct": None,
        "avg_ast_blast_radius": None,
        "insufficient_sample": True,
    }
    assert cohorts["unassisted"]["pr_count"] == 3
    assert cohorts["unassisted"]["insufficient_sample"] is False
    assert cohorts["unassisted"]["median_cycle_hours"] == 6.0
