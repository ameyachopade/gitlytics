from __future__ import annotations

from gitlytics.core.intelligence import build_churn_findings


def test_build_churn_findings_ranks_files_and_returns_commit_evidence():
    commits = [
        {
            "sha": "a" * 40,
            "author": "Ada",
            "date": "2026-01-01T10:00:00Z",
            "subject": "Initial shared change",
            "files": [
                {"path": "src/shared.py", "changes": 8},
                {"path": "src/other.py", "changes": 2},
            ],
        },
        {
            "sha": "b" * 40,
            "author": "Ben",
            "date": "2026-01-02T10:00:00Z",
            "subject": "Update shared code",
            "files": [{"path": "src/shared.py", "changes": 4}],
        },
        {
            "sha": "c" * 40,
            "author": "Ada",
            "date": "2026-01-03T10:00:00Z",
            "subject": "Follow-up shared change",
            "files": [{"path": "src/shared.py", "changes": 6}],
        },
    ]

    findings = build_churn_findings(commits, days=30)

    assert findings[0]["id"] == "hotspot:src/shared.py"
    assert findings[0]["file"] == "src/shared.py"
    assert findings[0]["touches"] == 3
    assert findings[0]["line_changes"] == 18
    assert findings[0]["contributors"] == [
        {"author": "Ada", "commits": 2, "share_pct": 66.7},
        {"author": "Ben", "commits": 1, "share_pct": 33.3},
    ]
    assert [commit["sha"] for commit in findings[0]["commits"]] == [
        "c" * 40,
        "b" * 40,
        "a" * 40,
    ]
    assert "review signal" in findings[0]["why_it_matters"]


def test_build_churn_findings_preserves_unknown_counts_and_bounds_results():
    commits = [
        {
            "sha": "d" * 40,
            "author": "Ada",
            "date": "2026-01-04T10:00:00Z",
            "subject": "Unknown diff size",
            "files": [
                {"path": "src/z.py", "changes": None},
                {"path": "src/a.py", "changes": None},
            ],
        }
    ]

    findings = build_churn_findings(commits, days=30, max_findings=1)

    assert len(findings) == 1
    assert findings[0]["file"] == "src/a.py"
    assert findings[0]["line_changes"] is None
