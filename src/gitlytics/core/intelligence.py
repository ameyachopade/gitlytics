# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any


def _commit_timestamp(value: str) -> float:
    if not value:
        return float("-inf")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _known_change_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def build_churn_findings(
    commits: Iterable[Mapping[str, Any]],
    *,
    days: int,
    max_findings: int = 5,
) -> list[dict[str, Any]]:
    """Build bounded, evidence-backed file churn findings from normalized commits."""
    safe_days = max(1, min(int(days), 3650))
    safe_max_findings = max(1, min(int(max_findings), 50))
    files: dict[str, dict[str, Any]] = {}

    for commit in commits:
        author_value = commit.get("author")
        author = author_value.strip() if isinstance(author_value, str) else ""
        author = author or "Unknown"
        sha_value = commit.get("sha")
        sha = sha_value.strip() if isinstance(sha_value, str) else ""
        date_value = commit.get("date")
        date = date_value.strip() if isinstance(date_value, str) else ""
        subject_value = commit.get("subject")
        subject = subject_value.strip() if isinstance(subject_value, str) else ""
        raw_files = commit.get("files")
        if not isinstance(raw_files, Iterable) or isinstance(raw_files, (str, bytes, Mapping)):
            continue

        per_commit: dict[str, int | None] = {}
        for file_change in raw_files:
            if not isinstance(file_change, Mapping):
                continue
            path_value = file_change.get("path")
            path = path_value if isinstance(path_value, str) else ""
            if not path:
                continue
            change_count = _known_change_count(file_change.get("changes"))
            if path not in per_commit:
                per_commit[path] = change_count
            elif per_commit[path] is None or change_count is None:
                per_commit[path] = None
            else:
                per_commit[path] += change_count

        commit_reference = {
            "sha": sha,
            "short_sha": sha[:7],
            "author": author,
            "date": date,
            "subject": subject,
        }
        timestamp = _commit_timestamp(date)
        for path, change_count in per_commit.items():
            item = files.setdefault(
                path,
                {
                    "touches": 0,
                    "authors": Counter(),
                    "line_changes": 0,
                    "line_changes_known": True,
                    "commits": [],
                },
            )
            item["touches"] += 1
            item["authors"][author] += 1
            if change_count is None:
                item["line_changes_known"] = False
            else:
                item["line_changes"] += change_count
            item["commits"].append((timestamp, commit_reference))

    findings: list[dict[str, Any]] = []
    ranked_files = sorted(
        files.items(),
        key=lambda item: (-item[1]["touches"], item[0].casefold(), item[0]),
    )[:safe_max_findings]
    for path, item in ranked_files:
        touches = item["touches"]
        ranked_authors = sorted(
            item["authors"].items(),
            key=lambda author_item: (
                -author_item[1],
                author_item[0].casefold(),
                author_item[0],
            ),
        )
        contributors = [
            {
                "author": author,
                "commits": count,
                "share_pct": round(count / touches * 100.0, 1),
            }
            for author, count in ranked_authors[:5]
        ]
        recent_commits = [
            commit_reference
            for _, commit_reference in sorted(
                item["commits"],
                key=lambda commit_item: commit_item[0],
                reverse=True,
            )[:3]
        ]
        leading_contributor = contributors[0]
        findings.append(
            {
                "id": f"hotspot:{path}",
                "kind": "churn_hotspot",
                "file": path,
                "touches": touches,
                "line_changes": item["line_changes"] if item["line_changes_known"] else None,
                "contributor_count": len(ranked_authors),
                "contributors": contributors,
                "commits": recent_commits,
                "why_it_matters": (
                    f"This file changed in {touches} non-merge commits during the last "
                    f"{safe_days} days. {leading_contributor['author']} contributed "
                    f"{leading_contributor['share_pct']:.1f}% of those commits. "
                    "Repeated changes may make it worth reviewing; churn is a review "
                    "signal, not proof of a defect."
                ),
            }
        )
    return findings
