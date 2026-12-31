# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Behavioral churn hotspots, temporal coupling, and 14-day rework analysis."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Any

from .classifier import classify_file_bucket
from .models import FileBucket, NormalizedAuthor, NormalizedCommit, NormalizedFileChange, TemporalCouplingPair

_VALID_BUCKET_FILTERS = frozenset(
    {
        "all",
        "source_code",
        "tests",
        "docs",
        "config_manifest",
        "generated_vendor",
    }
)
_REVERT_RE = re.compile(r"\brevert(?:ed|ing)?\b", re.IGNORECASE)


def _normalize_bucket_filter(bucket_filter: str | None) -> str:
    cleaned = (bucket_filter or "source_code").strip().lower()
    if cleaned not in _VALID_BUCKET_FILTERS:
        raise ValueError(
            f"Invalid bucket_filter {bucket_filter!r}. "
            f"Expected one of {sorted(_VALID_BUCKET_FILTERS)}."
        )
    return cleaned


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


def _extract_commit_fields(
    commit: NormalizedCommit | Mapping[str, Any],
) -> tuple[str, str, str, str, list[tuple[str, int | None, FileBucket]]]:
    """Normalize either a NormalizedCommit or a legacy dict commit into uniform fields."""
    if isinstance(commit, NormalizedCommit):
        author = (commit.author.name or commit.author.login or "Unknown").strip() or "Unknown"
        sha = (commit.sha or "").strip()
        date = (commit.committed_at or "").strip()
        subject = (commit.subject or "").strip()
        files: list[tuple[str, int | None, FileBucket]] = []
        for fc in commit.files:
            if not fc.path:
                continue
            changes = _known_change_count(fc.changes)
            if changes is None:
                add_cnt = _known_change_count(fc.additions)
                del_cnt = _known_change_count(fc.deletions)
                if add_cnt is not None and del_cnt is not None:
                    changes = add_cnt + del_cnt
            bucket: FileBucket = fc.bucket or classify_file_bucket(fc.path)
            files.append((fc.path, changes, bucket))
        return sha, author, date, subject, files

    raw_author = commit.get("author")
    if isinstance(raw_author, NormalizedAuthor):
        author = (raw_author.name or raw_author.login or "Unknown").strip() or "Unknown"
    elif isinstance(raw_author, Mapping):
        author = str(raw_author.get("name") or raw_author.get("login") or "").strip() or "Unknown"
    elif isinstance(raw_author, str):
        author = raw_author.strip() or "Unknown"
    else:
        author = "Unknown"

    sha_val = commit.get("sha")
    sha = sha_val.strip() if isinstance(sha_val, str) else ""
    date_val = commit.get("committed_at") or commit.get("date")
    date = date_val.strip() if isinstance(date_val, str) else ""
    subject_val = commit.get("subject")
    subject = subject_val.strip() if isinstance(subject_val, str) else ""

    raw_files = commit.get("files")
    files = []
    if isinstance(raw_files, Iterable) and not isinstance(raw_files, (str, bytes, Mapping)):
        for fc in raw_files:
            if isinstance(fc, NormalizedFileChange):
                if not fc.path:
                    continue
                changes = _known_change_count(fc.changes)
                if changes is None:
                    add_cnt = _known_change_count(fc.additions)
                    del_cnt = _known_change_count(fc.deletions)
                    if add_cnt is not None and del_cnt is not None:
                        changes = add_cnt + del_cnt
                bucket = fc.bucket or classify_file_bucket(fc.path)
                files.append((fc.path, changes, bucket))
            elif isinstance(fc, Mapping):
                path_val = fc.get("path") or fc.get("filename")
                path = path_val if isinstance(path_val, str) else ""
                if not path:
                    continue
                changes = _known_change_count(fc.get("changes"))
                if changes is None:
                    add_cnt = _known_change_count(fc.get("additions"))
                    del_cnt = _known_change_count(fc.get("deletions"))
                    if add_cnt is not None and del_cnt is not None:
                        changes = add_cnt + del_cnt
                raw_bucket = fc.get("bucket")
                bucket = (
                    raw_bucket
                    if isinstance(raw_bucket, str) and raw_bucket in _VALID_BUCKET_FILTERS and raw_bucket != "all"
                    else classify_file_bucket(path)
                )
                files.append((path, changes, bucket))
            elif isinstance(fc, str) and fc:
                files.append((fc, None, classify_file_bucket(fc)))

    return sha, author, date, subject, files


def compute_14d_rework_rate(
    commits: Iterable[NormalizedCommit | Mapping[str, Any]],
    *,
    window_days: int = 14,
    bucket_filter: str = "all",
) -> dict[str, Any]:
    """Measure files and lines modified or reverted repeatedly within a rolling window."""
    safe_window = max(1, min(int(window_days), 365))
    window_seconds = float(safe_window) * 86400.0
    clean_bucket = _normalize_bucket_filter(bucket_filter)

    per_file_events: dict[str, list[tuple[float, int, bool, int | None]]] = {}
    file_buckets: dict[str, FileBucket] = {}
    total_commits = 0
    revert_commits = 0

    for seq_idx, commit in enumerate(commits):
        _, _, date, subject, files = _extract_commit_fields(commit)
        total_commits += 1
        is_revert = bool(_REVERT_RE.search(subject))
        if is_revert:
            revert_commits += 1
        ts = _commit_timestamp(date)

        per_commit_files: dict[str, tuple[int | None, FileBucket]] = {}
        for path, changes, bucket in files:
            if clean_bucket != "all" and bucket != clean_bucket:
                continue
            if path not in per_commit_files:
                per_commit_files[path] = (changes, bucket)
            else:
                prev_changes, prev_bucket = per_commit_files[path]
                merged_changes = (
                    None
                    if (prev_changes is None or changes is None)
                    else prev_changes + changes
                )
                per_commit_files[path] = (merged_changes, prev_bucket)

        for path, (changes, bucket) in per_commit_files.items():
            file_buckets[path] = bucket
            per_file_events.setdefault(path, []).append((ts, seq_idx, is_revert, changes))

    total_touches = 0
    rework_touches = 0
    total_line_changes = 0
    rework_line_changes = 0
    by_file: dict[str, dict[str, Any]] = {}

    for path, events in per_file_events.items():
        ordered = sorted(events, key=lambda item: (item[0], item[1]))
        file_total = len(ordered)
        file_rework = 0
        file_reverts = 0
        file_lines = 0
        file_rework_lines = 0
        prev_ts: float | None = None

        for ts, _, is_revert, changes in ordered:
            total_touches += 1
            if changes is not None:
                total_line_changes += changes
                file_lines += changes
            if is_revert:
                file_reverts += 1

            within_window = (
                prev_ts is not None
                and prev_ts != float("-inf")
                and ts != float("-inf")
                and 0.0 <= (ts - prev_ts) <= window_seconds
            )
            if is_revert or within_window:
                file_rework += 1
                rework_touches += 1
                if changes is not None:
                    file_rework_lines += changes
                    rework_line_changes += changes

            if ts != float("-inf"):
                prev_ts = ts

        by_file[path] = {
            "file": path,
            "file_bucket": file_buckets[path],
            "touches": file_total,
            "rework_touches": file_rework,
            "rework_14d_pct": round(file_rework / file_total * 100.0, 1) if file_total else 0.0,
            "reverts": file_reverts,
            "line_changes": file_lines,
            "rework_line_changes": file_rework_lines,
        }

    top_rework_files = sorted(
        (entry for entry in by_file.values() if entry["rework_touches"] > 0),
        key=lambda item: (-item["rework_touches"], -item["rework_14d_pct"], item["file"].casefold()),
    )[:10]

    return {
        "window_days": safe_window,
        "total_commits": total_commits,
        "revert_commits": revert_commits,
        "revert_rate_pct": round(revert_commits / total_commits * 100.0, 1) if total_commits else 0.0,
        "total_touches": total_touches,
        "rework_touches": rework_touches,
        "rework_14d_pct": round(rework_touches / total_touches * 100.0, 1) if total_touches else 0.0,
        "total_line_changes": total_line_changes,
        "rework_line_changes": rework_line_changes,
        "rework_lines_pct": round(rework_line_changes / total_line_changes * 100.0, 1)
        if total_line_changes
        else 0.0,
        "by_file": by_file,
        "top_rework_files": top_rework_files,
    }


def build_churn_findings(
    commits: Iterable[NormalizedCommit | Mapping[str, Any]],
    *,
    days: int,
    max_findings: int = 5,
    bucket_filter: str = "source_code",
) -> list[dict[str, Any]]:
    """Build bounded, evidence-backed file churn findings filtered by file bucket."""
    safe_days = max(1, min(int(days), 3650))
    safe_max_findings = max(1, min(int(max_findings), 50))
    clean_bucket = _normalize_bucket_filter(bucket_filter)

    commit_list = list(commits)
    rework_by_file = compute_14d_rework_rate(
        commit_list,
        window_days=14,
        bucket_filter=clean_bucket,
    )["by_file"]

    files: dict[str, dict[str, Any]] = {}
    for commit in commit_list:
        sha, author, date, subject, commit_files = _extract_commit_fields(commit)
        if not commit_files:
            continue

        per_commit: dict[str, tuple[int | None, FileBucket]] = {}
        for path, change_count, bucket in commit_files:
            if clean_bucket != "all" and bucket != clean_bucket:
                continue
            if path not in per_commit:
                per_commit[path] = (change_count, bucket)
            else:
                prev_count, prev_bucket = per_commit[path]
                merged = (
                    None
                    if (prev_count is None or change_count is None)
                    else prev_count + change_count
                )
                per_commit[path] = (merged, prev_bucket)

        commit_reference = {
            "sha": sha,
            "short_sha": sha[:7],
            "author": author,
            "date": date,
            "subject": subject,
        }
        timestamp = _commit_timestamp(date)
        for path, (change_count, bucket) in per_commit.items():
            item = files.setdefault(
                path,
                {
                    "touches": 0,
                    "authors": Counter(),
                    "line_changes": 0,
                    "line_changes_known": True,
                    "commits": [],
                    "file_bucket": bucket,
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
        rework_info = rework_by_file.get(path) or {}
        findings.append(
            {
                "id": f"hotspot:{path}",
                "kind": "churn_hotspot",
                "file": path,
                "file_bucket": item["file_bucket"],
                "touches": touches,
                "line_changes": item["line_changes"] if item["line_changes_known"] else None,
                "rework_14d_pct": float(rework_info.get("rework_14d_pct", 0.0)),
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


def compute_temporal_coupling(
    commits: Iterable[NormalizedCommit | Mapping[str, Any]],
    *,
    min_shared_commits: int = 4,
    min_coupling_ratio: float = 0.30,
    max_commit_files: int = 30,
    bucket_filter: str = "source_code",
    limit: int = 20,
) -> list[TemporalCouplingPair]:
    """Identify pairs of files that repeatedly change together across non-bulk commits."""
    safe_min_shared = max(2, int(min_shared_commits))
    safe_min_ratio = max(0.0, min(1.0, float(min_coupling_ratio)))
    safe_max_files = max(2, int(max_commit_files))
    safe_limit = max(1, min(int(limit), 100))
    clean_bucket = _normalize_bucket_filter(bucket_filter)

    file_commit_counts: Counter[str] = Counter()
    pair_counts: Counter[tuple[str, str]] = Counter()
    file_buckets: dict[str, FileBucket] = {}

    for commit in commits:
        _, _, _, _, commit_files = _extract_commit_fields(commit)
        # Skip bulk formatting or codemod commits touching more than max_commit_files files.
        all_distinct_paths = {path for path, _, _ in commit_files}
        if len(all_distinct_paths) > safe_max_files:
            continue

        eligible_paths: dict[str, FileBucket] = {}
        for path, _, bucket in commit_files:
            if clean_bucket != "all" and bucket != clean_bucket:
                continue
            eligible_paths[path] = bucket
            file_buckets[path] = bucket

        if not eligible_paths:
            continue

        sorted_paths = sorted(eligible_paths.keys())
        for path in sorted_paths:
            file_commit_counts[path] += 1

        if len(sorted_paths) >= 2:
            for file_a, file_b in combinations(sorted_paths, 2):
                pair_counts[(file_a, file_b)] += 1

    pairs: list[TemporalCouplingPair] = []
    for (file_a, file_b), shared in pair_counts.items():
        if shared < safe_min_shared:
            continue
        commits_a = file_commit_counts[file_a]
        commits_b = file_commit_counts[file_b]
        denom = max(commits_a, commits_b)
        if denom <= 0:
            continue
        ratio = round(shared / float(denom), 4)
        if ratio < safe_min_ratio:
            continue
        pairs.append(
            TemporalCouplingPair(
                file_a=file_a,
                file_b=file_b,
                shared_commits=shared,
                commits_a=commits_a,
                commits_b=commits_b,
                coupling_ratio=ratio,
                bucket_a=file_buckets.get(file_a, "source_code"),
                bucket_b=file_buckets.get(file_b, "source_code"),
            )
        )

    pairs.sort(
        key=lambda p: (
            -p.coupling_ratio,
            -p.shared_commits,
            p.file_a.casefold(),
            p.file_b.casefold(),
        )
    )
    return pairs[:safe_limit]


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_hotspot_history(
    commits: Iterable[NormalizedCommit | Mapping[str, Any]],
    *,
    bucket_days: int = 30,
    max_nodes: int = 100,
    max_edges: int = 300,
    bucket_filter: str = "source_code",
) -> dict[str, Any]:
    """Build deterministic chronologically ordered hotspot windows and bounded graphs.

    Partitions observed commits into fixed-width UTC windows, enforces node/edge
    sampling bounds with explicit truncation indicators, and emits only observed
    churn and co-change counts without fabricated remediation hours.
    """
    safe_bucket_days = max(1, min(int(bucket_days), 365))
    safe_max_nodes = max(1, int(max_nodes))
    safe_max_edges = max(1, int(max_edges))
    clean_bucket = _normalize_bucket_filter(bucket_filter)

    parsed_commits: list[tuple[datetime, list[tuple[str, int | None, FileBucket]]]] = []
    skipped_no_ts = 0
    for commit in commits:
        _, _, date, _, files = _extract_commit_fields(commit)
        ts = _commit_timestamp(date)
        if ts == float("-inf"):
            skipped_no_ts += 1
            continue
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        eligible: list[tuple[str, int | None, FileBucket]] = []
        seen_paths: set[str] = set()
        for path, changes, bucket in files:
            if clean_bucket != "all" and bucket != clean_bucket:
                continue
            if path in seen_paths:
                continue
            seen_paths.add(path)
            eligible.append((path, changes, bucket))
        parsed_commits.append((dt, eligible))

    if not parsed_commits:
        return {
            "bucket_days": safe_bucket_days,
            "sampling_bounds": {
                "max_nodes": safe_max_nodes,
                "max_edges": safe_max_edges,
                "bucket_filter": clean_bucket,
                "commits_analyzed": 0,
                "commits_skipped_no_timestamp": skipped_no_ts,
            },
            "windows": [],
            "nodes": [],
            "edges": [],
            "total_nodes": 0,
            "total_edges": 0,
            "truncated": False,
        }

    parsed_commits.sort(key=lambda item: item[0])
    origin_dt = parsed_commits[0][0]
    bucket_seconds = float(safe_bucket_days) * 86400.0

    buckets: dict[int, list[tuple[datetime, list[tuple[str, int | None, FileBucket]]]]] = {}
    for dt, eligible in parsed_commits:
        idx = int((dt - origin_dt).total_seconds() // bucket_seconds)
        buckets.setdefault(idx, []).append((dt, eligible))

    global_node_touches: Counter[str] = Counter()
    global_node_lines: Counter[str] = Counter()
    global_node_buckets: dict[str, FileBucket] = {}
    global_edges: Counter[tuple[str, str]] = Counter()

    windows: list[dict[str, Any]] = []
    any_window_truncated = False

    for idx in sorted(buckets.keys()):
        win_start = origin_dt + timedelta(days=idx * safe_bucket_days)
        win_end = win_start + timedelta(days=safe_bucket_days)
        win_commits = buckets[idx]

        win_node_touches: Counter[str] = Counter()
        win_node_lines: Counter[str] = Counter()
        win_node_buckets: dict[str, FileBucket] = {}
        win_edges: Counter[tuple[str, str]] = Counter()

        for _, eligible in win_commits:
            paths: list[str] = []
            for path, changes, bucket in eligible:
                paths.append(path)
                win_node_touches[path] += 1
                global_node_touches[path] += 1
                win_node_buckets[path] = bucket
                global_node_buckets[path] = bucket
                if changes is not None:
                    win_node_lines[path] += changes
                    global_node_lines[path] += changes
            sorted_paths = sorted(paths)
            if len(sorted_paths) >= 2:
                for file_a, file_b in combinations(sorted_paths, 2):
                    win_edges[(file_a, file_b)] += 1
                    global_edges[(file_a, file_b)] += 1

        ranked_win_nodes = sorted(
            win_node_touches.items(),
            key=lambda item: (-item[1], item[0].casefold(), item[0]),
        )
        ranked_win_edges = sorted(
            win_edges.items(),
            key=lambda item: (-item[1], item[0][0].casefold(), item[0][1].casefold()),
        )

        win_total_nodes = len(ranked_win_nodes)
        win_total_edges = len(ranked_win_edges)
        win_truncated = (win_total_nodes > safe_max_nodes) or (win_total_edges > safe_max_edges)
        if win_truncated:
            any_window_truncated = True

        windows.append(
            {
                "start": _format_utc(win_start),
                "end": _format_utc(win_end),
                "commit_count": len(win_commits),
                "active_files": win_total_nodes,
                "total_touches": sum(win_node_touches.values()),
                "top_files": [
                    {
                        "file": path,
                        "file_bucket": win_node_buckets.get(path, "source_code"),
                        "touches": touches,
                        "line_changes": win_node_lines.get(path, 0),
                    }
                    for path, touches in ranked_win_nodes[:safe_max_nodes]
                ],
                "coupling_edges": [
                    {
                        "file_a": file_a,
                        "file_b": file_b,
                        "shared_commits": shared,
                    }
                    for (file_a, file_b), shared in ranked_win_edges[:safe_max_edges]
                ],
                "total_nodes": win_total_nodes,
                "total_edges": win_total_edges,
                "truncated": win_truncated,
            }
        )

    ranked_global_nodes = sorted(
        global_node_touches.items(),
        key=lambda item: (-item[1], item[0].casefold(), item[0]),
    )
    ranked_global_edges = sorted(
        global_edges.items(),
        key=lambda item: (-item[1], item[0][0].casefold(), item[0][1].casefold()),
    )

    total_nodes = len(ranked_global_nodes)
    total_edges = len(ranked_global_edges)
    truncated = (
        (total_nodes > safe_max_nodes)
        or (total_edges > safe_max_edges)
        or any_window_truncated
    )

    return {
        "bucket_days": safe_bucket_days,
        "sampling_bounds": {
            "max_nodes": safe_max_nodes,
            "max_edges": safe_max_edges,
            "bucket_filter": clean_bucket,
            "commits_analyzed": len(parsed_commits),
            "commits_skipped_no_timestamp": skipped_no_ts,
        },
        "windows": windows,
        "nodes": [
            {
                "file": path,
                "file_bucket": global_node_buckets.get(path, "source_code"),
                "touches": touches,
                "line_changes": global_node_lines.get(path, 0),
            }
            for path, touches in ranked_global_nodes[:safe_max_nodes]
        ],
        "edges": [
            {
                "file_a": file_a,
                "file_b": file_b,
                "shared_commits": shared,
            }
            for (file_a, file_b), shared in ranked_global_edges[:safe_max_edges]
        ],
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "truncated": truncated,
    }


__all__ = [
    "build_churn_findings",
    "build_hotspot_history",
    "compute_14d_rework_rate",
    "compute_temporal_coupling",
]
