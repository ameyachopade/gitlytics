# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Repository ownership, bus factor, Knowledge Islands, and Knowledge Loss analysis."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from .classifier import (
    _author_from_commit,
    _canonical_human_key,
    classify_file_bucket,
    detect_profile_mode,
)
from .models import (
    EngineeringFinding,
    EvidenceReference,
    NormalizedCommit,
    NormalizedFileChange,
    ProfileMode,
)
from .scoring import calibrate_confidence


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _extract_commit_files(commit: NormalizedCommit | Mapping[str, Any]) -> list[tuple[str, str]]:
    if isinstance(commit, NormalizedCommit):
        return [(f.path, f.bucket or classify_file_bucket(f.path)) for f in commit.files if f.path]
    raw_files = commit.get("files")
    if not isinstance(raw_files, Iterable) or isinstance(raw_files, (str, bytes, Mapping)):
        return []
    extracted: list[tuple[str, str]] = []
    for item in raw_files:
        if isinstance(item, NormalizedFileChange) and item.path:
            extracted.append((item.path, item.bucket or classify_file_bucket(item.path)))
        elif isinstance(item, Mapping):
            path = str(item.get("path") or item.get("filename") or "").strip()
            if path:
                bucket = str(item.get("bucket") or classify_file_bucket(path))
                extracted.append((path, bucket))
        elif isinstance(item, str) and item.strip():
            path = item.strip()
            extracted.append((path, classify_file_bucket(path)))
    return extracted


def _compute_bus_factor(counts: Counter[str]) -> int:
    total = sum(counts.values())
    if total <= 0:
        return 0
    threshold = total * 0.5
    cumulative = 0
    factor = 0
    for _, count in counts.most_common():
        cumulative += count
        factor += 1
        if cumulative >= threshold:
            break
    return factor


def compute_ownership_metrics(
    commits: Sequence[NormalizedCommit | Mapping[str, Any]],
    *,
    now_utc: datetime | None = None,
    inactive_days: int = 180,
    hotspot_paths: Sequence[str] | None = None,
    profile_mode: ProfileMode | None = None,
    bucket_filter: str = "source_code",
) -> dict[str, Any]:
    """Compute bus factor, active share, Knowledge Islands, and Knowledge Loss.

    Bot commits are excluded from ownership totals so automation accounts never
    inflate bus factor. Solo repositories emit one repo-level informational
    bus-factor finding instead of N duplicate per-file ownership alerts.
    """
    ref_now = _parse_utc(now_utc) or datetime.now(timezone.utc)
    safe_inactive_days = max(1, int(inactive_days))
    hotspot_set = set(hotspot_paths) if hotspot_paths is not None else None

    bots_excluded = 0
    author_counts: Counter[str] = Counter()
    author_display: dict[str, str] = {}
    author_last_seen: dict[str, datetime] = {}
    file_touches: dict[str, Counter[str]] = {}
    file_buckets: dict[str, str] = {}

    for commit in commits:
        author = _author_from_commit(commit)
        if author.is_bot:
            bots_excluded += 1
            continue

        key = _canonical_human_key(author)
        if key == "unknown":
            continue

        author_counts[key] += 1
        author_display.setdefault(key, author.login)

        raw_date = (
            commit.committed_at
            if isinstance(commit, NormalizedCommit)
            else (commit.get("committed_at") or commit.get("date"))
        )
        committed_dt = _parse_utc(raw_date)
        if committed_dt is not None:
            prev = author_last_seen.get(key)
            if prev is None or committed_dt > prev:
                author_last_seen[key] = committed_dt

        seen_in_commit: set[str] = set()
        for path, bucket in _extract_commit_files(commit):
            if bucket_filter != "all" and bucket != bucket_filter:
                continue
            if path in seen_in_commit:
                continue
            seen_in_commit.add(path)
            file_buckets[path] = bucket
            file_touches.setdefault(path, Counter())[key] += 1

    active_keys: set[str] = set()
    active_author_counts: Counter[str] = Counter()
    contributors: list[dict[str, Any]] = []
    total_human_commits = sum(author_counts.values())

    for key, count in author_counts.most_common():
        last_dt = author_last_seen.get(key)
        days_inactive = (
            max(0, int((ref_now - last_dt).total_seconds() // 86400))
            if last_dt is not None
            else 0
        )
        is_active = days_inactive <= safe_inactive_days
        if is_active:
            active_keys.add(key)
            active_author_counts[key] = count
        contributors.append(
            {
                "author": author_display[key],
                "commits": count,
                "share_pct": round(count / total_human_commits * 100.0, 1)
                if total_human_commits
                else 0.0,
                "last_commit_at": (
                    last_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                    if last_dt is not None
                    else None
                ),
                "inactive_days": days_inactive,
                "is_active": is_active,
            }
        )

    total_humans = len(author_counts)
    active_humans = len(active_keys)
    bus_factor = _compute_bus_factor(author_counts)
    active_bus_factor = _compute_bus_factor(active_author_counts)
    active_commits = sum(active_author_counts.values())
    active_share_pct = (
        round(active_commits / total_human_commits * 100.0, 1)
        if total_human_commits > 0
        else 0.0
    )

    resolved_mode = (
        profile_mode
        if profile_mode in ("solo_oss", "team")
        else detect_profile_mode(commits)
    )

    file_ownership: list[dict[str, Any]] = []
    knowledge_islands: list[dict[str, Any]] = []
    knowledge_loss_files: list[dict[str, Any]] = []

    ranked_paths = sorted(
        file_touches.items(),
        key=lambda item: (-sum(item[1].values()), item[0].casefold(), item[0]),
    )
    for path, per_file_counts in ranked_paths:
        touches = sum(per_file_counts.values())
        if touches <= 0:
            continue
        primary_key, primary_count = per_file_counts.most_common(1)[0]
        primary_share = round(primary_count / touches * 100.0, 1)
        file_active_touches = sum(
            cnt for k, cnt in per_file_counts.items() if k in active_keys
        )
        file_active_share = round(file_active_touches / touches * 100.0, 1)
        primary_inactive = primary_key not in active_keys
        last_dt = author_last_seen.get(primary_key)
        primary_inactive_days = (
            max(0, int((ref_now - last_dt).total_seconds() // 86400))
            if last_dt is not None
            else 0
        )
        is_hotspot = path in hotspot_set if hotspot_set is not None else touches >= 3

        entry = {
            "file": path,
            "file_bucket": file_buckets.get(path, "source_code"),
            "touches": touches,
            "primary_author": author_display[primary_key],
            "primary_share_pct": primary_share,
            "active_share_pct": file_active_share,
            "contributor_count": len(per_file_counts),
            "primary_author_inactive": primary_inactive,
            "primary_author_inactive_days": primary_inactive_days,
            "is_hotspot": is_hotspot,
        }
        file_ownership.append(entry)

        # Knowledge Island: >=95% single-author concentration inside a hotspot.
        if is_hotspot and primary_share >= 95.0:
            knowledge_islands.append(entry)

        # Knowledge Loss: primary author inactive > inactive_days or <50% active ownership.
        if primary_inactive or file_active_share < 50.0:
            knowledge_loss_files.append(entry)

    findings: list[EngineeringFinding] = []
    informational_badge: dict[str, Any] | None = None
    calibrated_confidence = calibrate_confidence(
        sampled_items=total_human_commits,
        enriched_ratio=1.0,
        truncated=False,
    )

    if resolved_mode == "solo_oss" or total_humans <= 1:
        # Emit ONE repo-level informational finding on solo repos instead of N duplicate file alerts.
        informational_badge = {
            "key": "bus_factor",
            "label": "Bus Factor",
            "value": bus_factor,
            "informational": True,
            "detail": "Single active maintainer tracked as informational badge in solo_oss mode.",
        }
        if total_humans > 0:
            sole_author = contributors[0]["author"]
            findings.append(
                EngineeringFinding(
                    id="ownership:bus-factor-solo",
                    kind="bus_factor",
                    severity="info",
                    title="Single-maintainer repository (informational)",
                    summary=(
                        f"{sole_author} authored {contributors[0]['share_pct']:.1f}% of sampled human "
                        "commits. Bus factor is displayed as an informational badge in solo_oss mode."
                    ),
                    confidence=calibrated_confidence,
                    why_it_matters=(
                        "Solo open-source projects naturally have a bus factor of 1; "
                        "documenting setup and contribution paths helps future maintainers onboard."
                    ),
                    how_to_fix=(
                        "Keep CONTRIBUTING.md and architecture notes current if you plan to accept maintainers."
                    ),
                    metrics={
                        "bus_factor": bus_factor,
                        "total_human_contributors": total_humans,
                        "active_human_contributors": active_humans,
                    },
                )
            )
            if active_humans == 0 and contributors[0]["inactive_days"] > safe_inactive_days:
                findings.append(
                    EngineeringFinding(
                        id="ownership:knowledge-loss-repo",
                        kind="knowledge_loss",
                        severity="medium",
                        title="Maintainer inactivity exceeds 180 days",
                        summary=(
                            f"Primary maintainer {sole_author} last committed "
                            f"{contributors[0]['inactive_days']} days ago."
                        ),
                        confidence=calibrated_confidence,
                        why_it_matters="Extended maintainer inactivity raises onboarding and maintenance risk.",
                        how_to_fix="Confirm maintenance status in README.md or publish a fresh release.",
                        metrics={"inactive_days": contributors[0]["inactive_days"]},
                    )
                )
    else:
        if bus_factor <= 1:
            top = contributors[0]
            findings.append(
                EngineeringFinding(
                    id="ownership:bus-factor-team",
                    kind="bus_factor",
                    severity="high",
                    title="Low team bus factor (1)",
                    summary=(
                        f"{top['author']} authored {top['share_pct']:.1f}% of sampled human commits "
                        f"across {total_humans} contributors."
                    ),
                    confidence=calibrated_confidence,
                    why_it_matters=(
                        "Heavy concentration on one engineer creates review bottlenecks and continuity risk."
                    ),
                    how_to_fix=(
                        "Rotate code reviews and pair another engineer on the highest-churn modules."
                    ),
                    metrics={
                        "bus_factor": bus_factor,
                        "active_bus_factor": active_bus_factor,
                        "top_author": top["author"],
                        "top_share_pct": top["share_pct"],
                    },
                )
            )

        for island in knowledge_islands[:5]:
            findings.append(
                EngineeringFinding(
                    id=f"knowledge_island:{island['file']}",
                    kind="knowledge_island",
                    severity="medium",
                    title=f"Knowledge island in {island['file']}",
                    summary=(
                        f"{island['primary_author']} owns {island['primary_share_pct']:.1f}% of "
                        f"{island['touches']} touches in hotspot {island['file']}."
                    ),
                    confidence=calibrated_confidence,
                    file=island["file"],
                    file_bucket=island["file_bucket"],
                    why_it_matters=(
                        "Single-author concentration in a frequently changed file increases review latency "
                        "and regression risk when that author is unavailable."
                    ),
                    how_to_fix=(
                        f"Assign a secondary reviewer and add module documentation for {island['file']}."
                    ),
                    evidence=(
                        EvidenceReference(
                            kind="file",
                            label=island["file"],
                            ref=island["file"],
                            detail=f"{island['primary_author']} ({island['primary_share_pct']:.1f}%)",
                        ),
                    ),
                    metrics=island,
                )
            )

        for loss in knowledge_loss_files[:5]:
            findings.append(
                EngineeringFinding(
                    id=f"knowledge_loss:{loss['file']}",
                    kind="knowledge_loss",
                    severity="high",
                    title=f"Knowledge loss risk in {loss['file']}",
                    summary=(
                        f"Primary author {loss['primary_author']} ({loss['primary_share_pct']:.1f}% share) "
                        f"has been inactive for {loss['primary_author_inactive_days']} days "
                        f"(active ownership: {loss['active_share_pct']:.1f}%)."
                    ),
                    confidence=calibrated_confidence,
                    file=loss["file"],
                    file_bucket=loss["file_bucket"],
                    why_it_matters=(
                        "Code primarily authored by inactive contributors is harder and slower to modify safely."
                    ),
                    how_to_fix=(
                        f"Add characterization tests and assign an active owner for {loss['file']} before major edits."
                    ),
                    evidence=(
                        EvidenceReference(
                            kind="file",
                            label=loss["file"],
                            ref=loss["file"],
                            detail=f"Primary author inactive {loss['primary_author_inactive_days']}d",
                        ),
                    ),
                    metrics=loss,
                )
            )

    return {
        "profile_mode": resolved_mode,
        "bus_factor": bus_factor,
        "active_bus_factor": active_bus_factor,
        "total_human_contributors": total_humans,
        "active_human_contributors": active_humans,
        "bots_excluded": bots_excluded,
        "active_share_pct": active_share_pct,
        "contributors": contributors[:25],
        "file_ownership": file_ownership[:50],
        "knowledge_islands": knowledge_islands[:20],
        "knowledge_island_count": len(knowledge_islands),
        "knowledge_loss_files": knowledge_loss_files[:20],
        "knowledge_loss_count": len(knowledge_loss_files),
        "findings": findings,
        "informational_badge": informational_badge,
    }


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_ownership_history(
    commits: Sequence[NormalizedCommit | Mapping[str, Any]],
    *,
    bucket_days: int = 30,
) -> dict[str, Any]:
    """Build chronological ownership windows from observed Git history only.

    Excludes bot accounts and tracks active owners, bus factor, onboarding
    contributors (first window observed), and returning contributors (active
    again after being absent in the immediately preceding window) without
    emitting individual productivity scores or rankings.
    """
    safe_bucket_days = max(1, min(int(bucket_days), 365))
    bots_excluded = 0
    human_events: list[tuple[datetime, str, str]] = []

    for commit in commits:
        author = _author_from_commit(commit)
        if author.is_bot:
            bots_excluded += 1
            continue
        key = _canonical_human_key(author)
        if key == "unknown":
            continue
        raw_date = (
            commit.committed_at
            if isinstance(commit, NormalizedCommit)
            else (commit.get("committed_at") or commit.get("date"))
        )
        committed_dt = _parse_utc(raw_date)
        if committed_dt is None:
            continue
        display = (author.login or author.name or key).strip() or key
        human_events.append((committed_dt, key, display))

    if not human_events:
        return {
            "bucket_days": safe_bucket_days,
            "total_commits_analyzed": 0,
            "bots_excluded": bots_excluded,
            "windows": [],
        }

    human_events.sort(key=lambda item: item[0])
    origin_dt = human_events[0][0]
    bucket_seconds = float(safe_bucket_days) * 86400.0

    buckets: dict[int, list[tuple[str, str]]] = {}
    max_idx = 0
    for dt, key, display in human_events:
        idx = int((dt - origin_dt).total_seconds() // bucket_seconds)
        if idx > max_idx:
            max_idx = idx
        buckets.setdefault(idx, []).append((key, display))

    seen_ever: set[str] = set()
    prev_window_keys: set[str] = set()
    windows: list[dict[str, Any]] = []

    for idx in sorted(buckets.keys()):
        win_start = origin_dt + timedelta(days=idx * safe_bucket_days)
        win_end = win_start + timedelta(days=safe_bucket_days)
        entries = buckets[idx]

        counts: Counter[str] = Counter()
        display_by_key: dict[str, str] = {}
        for key, display in entries:
            counts[key] += 1
            display_by_key.setdefault(key, display)

        current_keys = set(counts.keys())
        onboarding_keys = current_keys - seen_ever
        returning_keys = (current_keys & seen_ever) - prev_window_keys

        active_owners = sorted(
            (display_by_key[k] for k in current_keys),
            key=lambda name: (name.casefold(), name),
        )
        onboarding = sorted(
            (display_by_key[k] for k in onboarding_keys),
            key=lambda name: (name.casefold(), name),
        )
        returning = sorted(
            (display_by_key[k] for k in returning_keys),
            key=lambda name: (name.casefold(), name),
        )

        windows.append(
            {
                "start": _format_utc(win_start),
                "end": _format_utc(win_end),
                "commit_count": len(entries),
                "active_owners": active_owners,
                "active_owner_count": len(active_owners),
                "bus_factor": _compute_bus_factor(counts),
                "onboarding_contributors": onboarding,
                "onboarding_count": len(onboarding),
                "returning_contributors": returning,
                "returning_count": len(returning),
            }
        )

        seen_ever.update(current_keys)
        prev_window_keys = current_keys

    return {
        "bucket_days": safe_bucket_days,
        "total_commits_analyzed": len(human_events),
        "bots_excluded": bots_excluded,
        "windows": windows,
    }


__all__ = ["build_ownership_history", "compute_ownership_metrics"]
