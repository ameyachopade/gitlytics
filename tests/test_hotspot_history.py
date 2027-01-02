# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for deterministic offline hotspot and ownership chronology helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gitlytics.intelligence.hotspots import build_hotspot_history
from gitlytics.intelligence.ownership import build_ownership_history


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# build_hotspot_history
# ---------------------------------------------------------------------------


def test_hotspot_history_empty_commits():
    res = build_hotspot_history([])
    assert res["windows"] == []
    assert res["nodes"] == []
    assert res["edges"] == []
    assert res["total_nodes"] == 0
    assert res["total_edges"] == 0
    assert res["truncated"] is False


def test_hotspot_history_orders_windows_chronologically_and_has_no_fabricated_debt_hours():
    base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    # Intentionally pass commits out of chronological order across 3 buckets (days 0, 35, 70)
    commits = [
        {
            "sha": "c3",
            "author": "alice",
            "committed_at": _iso(base + timedelta(days=70)),
            "subject": "feat: third window",
            "files": [{"path": "src/a.py", "changes": 12}, {"path": "src/c.py", "changes": 4}],
        },
        {
            "sha": "c1",
            "author": "alice",
            "committed_at": _iso(base),
            "subject": "feat: first window",
            "files": [{"path": "src/a.py", "changes": 10}, {"path": "src/b.py", "changes": 8}],
        },
        {
            "sha": "c2",
            "author": "bob",
            "committed_at": _iso(base + timedelta(days=35)),
            "subject": "fix: second window",
            "files": [{"path": "src/a.py", "changes": 6}, {"path": "src/b.py", "changes": 6}],
        },
    ]

    res = build_hotspot_history(commits, bucket_days=30, max_nodes=100, max_edges=300)
    windows = res["windows"]
    assert len(windows) == 3
    assert [w["start"] for w in windows] == sorted(w["start"] for w in windows)
    assert windows[0]["commit_count"] == 1
    assert windows[1]["commit_count"] == 1
    assert windows[2]["commit_count"] == 1
    assert res["total_nodes"] == 3
    assert res["total_edges"] == 2
    assert res["truncated"] is False
    assert res["sampling_bounds"]["max_nodes"] == 100
    assert res["sampling_bounds"]["max_edges"] == 300

    # Zero fabricated debt hours anywhere in the payload
    serialized = str(res).lower()
    assert "debt_hours" not in serialized
    assert "remediation_hours" not in serialized
    assert "estimated_hours" not in serialized


def test_hotspot_history_enforces_max_nodes_and_max_edges_truncation():
    base = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
    # 6 distinct files all changed together -> 6 nodes and C(6, 2) = 15 edges
    files = [{"path": f"src/mod_{i}.py", "changes": 5} for i in range(6)]
    commits = [
        {
            "sha": f"c{idx}",
            "author": "alice",
            "committed_at": _iso(base + timedelta(days=idx)),
            "subject": "chore: update modules",
            "files": files,
        }
        for idx in range(2)
    ]

    res = build_hotspot_history(commits, bucket_days=30, max_nodes=3, max_edges=4)
    assert res["total_nodes"] == 6
    assert res["total_edges"] == 15
    assert len(res["nodes"]) == 3
    assert len(res["edges"]) == 4
    assert res["truncated"] is True
    assert res["windows"][0]["truncated"] is True
    assert res["windows"][0]["total_nodes"] == 6
    assert res["windows"][0]["total_edges"] == 15


# ---------------------------------------------------------------------------
# build_ownership_history
# ---------------------------------------------------------------------------


def test_ownership_history_empty_commits():
    res = build_ownership_history([])
    assert res["windows"] == []
    assert res["total_commits_analyzed"] == 0
    assert res["bots_excluded"] == 0


def test_ownership_history_tracks_active_bus_factor_onboarding_and_returning():
    base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    commits = [
        # Window 0 (day 0..29): alice + dependabot (excluded)
        {
            "sha": "w0-1",
            "author": {"login": "alice", "email": "alice@example.com"},
            "committed_at": _iso(base + timedelta(days=2)),
            "files": ["src/core.py"],
        },
        {
            "sha": "w0-bot",
            "author": {"login": "dependabot[bot]", "email": "dependabot@github.com"},
            "committed_at": _iso(base + timedelta(days=5)),
            "files": ["pyproject.toml"],
        },
        # Window 1 (day 30..59): alice + bob (bob onboarding)
        {
            "sha": "w1-1",
            "author": {"login": "alice", "email": "alice@example.com"},
            "committed_at": _iso(base + timedelta(days=32)),
            "files": ["src/core.py"],
        },
        {
            "sha": "w1-2",
            "author": {"login": "bob", "email": "bob@example.com"},
            "committed_at": _iso(base + timedelta(days=35)),
            "files": ["src/api.py"],
        },
        # Window 2 (day 60..89): bob + carol (carol onboarding, alice absent)
        {
            "sha": "w2-1",
            "author": {"login": "bob", "email": "bob@example.com"},
            "committed_at": _iso(base + timedelta(days=62)),
            "files": ["src/api.py"],
        },
        {
            "sha": "w2-2",
            "author": {"login": "carol", "email": "carol@example.com"},
            "committed_at": _iso(base + timedelta(days=65)),
            "files": ["src/ui.py"],
        },
        # Window 3 (day 90..119): alice returns + bob + carol
        {
            "sha": "w3-1",
            "author": {"login": "alice", "email": "alice@example.com"},
            "committed_at": _iso(base + timedelta(days=92)),
            "files": ["src/core.py"],
        },
        {
            "sha": "w3-2",
            "author": {"login": "bob", "email": "bob@example.com"},
            "committed_at": _iso(base + timedelta(days=95)),
            "files": ["src/api.py"],
        },
        {
            "sha": "w3-3",
            "author": {"login": "carol", "email": "carol@example.com"},
            "committed_at": _iso(base + timedelta(days=96)),
            "files": ["src/ui.py"],
        },
    ]

    res = build_ownership_history(commits, bucket_days=30)
    assert res["bots_excluded"] == 1
    assert res["total_commits_analyzed"] == 8
    windows = res["windows"]
    assert len(windows) == 4
    assert [w["start"] for w in windows] == sorted(w["start"] for w in windows)

    # Window 0: alice only
    assert windows[0]["active_owners"] == ["alice"]
    assert windows[0]["bus_factor"] == 1
    assert windows[0]["onboarding_contributors"] == ["alice"]
    assert windows[0]["returning_contributors"] == []

    # Window 1: alice + bob (bob onboarding)
    assert windows[1]["active_owners"] == ["alice", "bob"]
    assert windows[1]["bus_factor"] == 1
    assert windows[1]["onboarding_contributors"] == ["bob"]
    assert windows[1]["returning_contributors"] == []

    # Window 2: bob + carol (carol onboarding)
    assert windows[2]["active_owners"] == ["bob", "carol"]
    assert windows[2]["onboarding_contributors"] == ["carol"]
    assert windows[2]["returning_contributors"] == []

    # Window 3: alice returns, bus factor 2 (3 equal contributors -> 2 needed for >= 50%)
    assert windows[3]["active_owners"] == ["alice", "bob", "carol"]
    assert windows[3]["bus_factor"] == 2
    assert windows[3]["onboarding_contributors"] == []
    assert windows[3]["returning_contributors"] == ["alice"]

    # Zero individual productivity scores or ratings
    serialized = str(res).lower()
    assert "productivity_score" not in serialized
    assert "performance_rating" not in serialized
    assert "employee_score" not in serialized
