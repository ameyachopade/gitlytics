# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Native DORA delivery metrics engine for GitHub Deployments and Releases."""

from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta, timezone
import math
import re
import statistics
from typing import Any, Mapping, Optional, Sequence

from .models import NormalizedCommit

_PROD_ENV_RE = re.compile(r"(?:prod(?:uction)?|live|release)", re.IGNORECASE)
_NON_PROD_ENV_RE = re.compile(
    r"(?:pre[-_]?prod|non[-_]?prod|staging|stage|dev(?:elopment)?|test(?:ing)?|qa|preview|sandbox)",
    re.IGNORECASE,
)
_SUCCESS_STATES = frozenset({"success", "active", "deployed", "completed"})
_FAILURE_STATES = frozenset({"failure", "error", "failed"})
_REVERT_OR_HOTFIX_RE = re.compile(
    r"\b(?:revert(?:ed|ing)?|hotfix|rollback|roll\s*back|emergency\s*fix)\b",
    re.IGNORECASE,
)
_DEPLOY_REWORK_RE = re.compile(
    r"(?:^|[\s:/_\-.])(?:revert(?:ed|ing)?|hotfix|rollback|roll\s*back|rolled[-_\s]*back|emergency\s*fix)(?:$|[\s:/_\-.])",
    re.IGNORECASE,
)
_BAND_TO_RANK = {
    "Low": 1,
    "Medium": 2,
    "High": 3,
    "Elite": 4,
}
_BAND_TO_SCORE_10 = {
    "Elite": 10.0,
    "High": 7.5,
    "Medium": 5.0,
    "Low": 2.5,
}
_CLASSIC_DORA_METRICS = (
    "deployment_frequency",
    "lead_time",
    "change_failure_rate",
    "mttr",
)
_THROUGHPUT_METRICS = ("deployment_frequency", "lead_time", "mttr")
_STABILITY_METRICS = ("change_failure_rate", "deployment_rework_rate")


def _parse_utc(value: Any) -> Optional[datetime]:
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


def _is_production_environment(environment: str) -> bool:
    clean = (environment or "").strip()
    if not clean:
        return False
    if _NON_PROD_ENV_RE.search(clean):
        return False
    return bool(_PROD_ENV_RE.search(clean))


def _band_deployment_frequency(per_week: Optional[float]) -> str:
    if per_week is None:
        return "Insufficient Data"
    if per_week >= 7.0:
        return "Elite"
    if per_week >= 1.0:
        return "High"
    if per_week >= 0.25:
        return "Medium"
    return "Low"


def _band_lead_time(hours: Optional[float]) -> str:
    if hours is None:
        return "Insufficient Data"
    if hours < 24.0:
        return "Elite"
    if hours <= 168.0:
        return "High"
    if hours <= 720.0:
        return "Medium"
    return "Low"


def _band_change_failure_rate(pct: Optional[float]) -> str:
    if pct is None:
        return "Insufficient Data"
    if pct <= 5.0:
        return "Elite"
    if pct <= 15.0:
        return "High"
    if pct <= 30.0:
        return "Medium"
    return "Low"


def _band_mttr(minutes: Optional[float]) -> str:
    if minutes is None:
        return "Insufficient Data"
    if minutes < 60.0:
        return "Elite"
    if minutes < 1440.0:
        return "High"
    if minutes <= 10080.0:
        return "Medium"
    return "Low"


def _band_deployment_rework_rate(pct: Optional[float]) -> str:
    if pct is None:
        return "Insufficient Data"
    if pct <= 5.0:
        return "Elite"
    if pct <= 15.0:
        return "High"
    if pct <= 30.0:
        return "Medium"
    return "Low"


def _is_rework_text(text: str) -> bool:
    if not text:
        return False
    return bool(_REVERT_OR_HOTFIX_RE.search(text) or _DEPLOY_REWORK_RE.search(text))


def _factor_score_10(metric_bands: Mapping[str, str], keys: Sequence[str]) -> tuple[Optional[float], Optional[float]]:
    scores = [
        _BAND_TO_SCORE_10[metric_bands[key]]
        for key in keys
        if metric_bands.get(key) in _BAND_TO_SCORE_10
    ]
    if not scores:
        return None, None
    raw_mean = sum(scores) / float(len(scores))
    return raw_mean, round(raw_mean, 1)


def _overall_band(metric_bands: Mapping[str, str]) -> str:
    ranks = [
        _BAND_TO_RANK[metric_bands[key]]
        for key in _CLASSIC_DORA_METRICS
        if metric_bands.get(key) in _BAND_TO_RANK
    ]
    if not ranks:
        return "Insufficient Data"
    avg = sum(ranks) / float(len(ranks))
    if avg >= 3.5:
        return "Elite"
    if avg >= 2.5:
        return "High"
    if avg >= 1.5:
        return "Medium"
    return "Low"


def _extract_commit_record(commit: NormalizedCommit | Mapping[str, Any]) -> Optional[tuple[datetime, str, str]]:
    if isinstance(commit, NormalizedCommit):
        dt = _parse_utc(commit.committed_at)
        if dt is None:
            return None
        sha = (commit.sha or "").strip()
        msg = (commit.message or commit.subject or "").strip()
        return dt, sha, msg

    if not isinstance(commit, Mapping):
        return None
    dt = (
        _parse_utc(commit.get("committed_at"))
        or _parse_utc(commit.get("authored_at"))
        or _parse_utc(commit.get("created_at"))
        or _parse_utc(commit.get("merged_at"))
        or _parse_utc(commit.get("date"))
    )
    if dt is None:
        return None
    sha = str(
        commit.get("sha")
        or commit.get("head_sha")
        or commit.get("merge_commit_sha")
        or ""
    ).strip()
    msg = str(
        commit.get("message")
        or commit.get("subject")
        or commit.get("title")
        or ""
    ).strip()
    return dt, sha, msg


def _normalize_deployments(deployments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in deployments:
        if not isinstance(item, Mapping):
            continue
        dt = (
            _parse_utc(item.get("created_at"))
            or _parse_utc(item.get("deployed_at"))
            or _parse_utc(item.get("timestamp"))
            or _parse_utc(item.get("updated_at"))
        )
        if dt is None:
            continue
        raw_status = str(item.get("status") or item.get("state") or "success").strip().lower()
        if raw_status in _SUCCESS_STATES:
            outcome = "success"
        elif raw_status in _FAILURE_STATES or _is_rework_text(raw_status):
            outcome = "failure"
        else:
            continue
        normalized.append(
            {
                "dt": dt,
                "environment": str(item.get("environment") or item.get("env") or "").strip(),
                "sha": str(
                    item.get("head_sha")
                    or item.get("sha")
                    or item.get("commit_sha")
                    or ""
                ).strip(),
                "outcome": outcome,
                "description": str(item.get("description") or "").strip(),
                "ref": str(item.get("ref") or item.get("branch") or "").strip(),
                "raw_status": raw_status,
            }
        )
    return normalized


def _normalize_releases(releases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    stable: list[dict[str, Any]] = []
    prereleases: list[dict[str, Any]] = []
    for item in releases:
        if not isinstance(item, Mapping):
            continue
        if item.get("draft") is True:
            continue
        dt = _parse_utc(item.get("published_at")) or _parse_utc(item.get("created_at"))
        if dt is None:
            continue
        record = {
            "dt": dt,
            "environment": "release",
            "sha": str(
                item.get("head_sha")
                or item.get("sha")
                or item.get("target_commitish")
                or ""
            ).strip(),
            "outcome": "success",
            "tag_name": str(item.get("tag_name") or item.get("name") or "").strip(),
            "description": str(item.get("description") or item.get("body") or "").strip(),
            "ref": str(item.get("ref") or item.get("target_commitish") or "").strip(),
            "raw_status": "",
        }
        if item.get("prerelease") is True:
            prereleases.append(record)
        else:
            stable.append(record)
    return stable if stable else prereleases


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def compute_metric_delta_pp(
    previous_pct: float | None,
    current_pct: float | None,
) -> float | None:
    """Return signed percentage-point delta (current - previous), or None if missing."""
    if previous_pct is None or current_pct is None:
        return None
    if isinstance(previous_pct, bool) or isinstance(current_pct, bool):
        return None
    try:
        prev_val = float(previous_pct)
        curr_val = float(current_pct)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(prev_val) and math.isfinite(curr_val)):
        return None
    return round(curr_val - prev_val, 2)


def compute_dora_metrics(
    deployments: Sequence[Mapping[str, Any]],
    releases: Sequence[Mapping[str, Any]],
    commits: Sequence[Mapping[str, Any]],
    *,
    window_days: int = 30,
    now_utc: Optional[datetime] = None,
    observed_days: Optional[int] = None,
    observed_start_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """Compute DORA delivery metrics from GitHub Deployments with Releases fallback.

    Filters production deployments (``prod|production|live|release``), falling back
    to all deployments if no production environment is present, and falling back to
    published GitHub Releases when deployment telemetry is absent. Tracks requested
    versus actual observed window coverage so partial caches are never marked verified.
    """
    safe_window_days = max(1, int(window_days))

    all_deploys = _normalize_deployments(deployments)
    all_releases = _normalize_releases(releases)

    explicit_now = _parse_utc(now_utc)
    if explicit_now is not None:
        ref_now = explicit_now
    else:
        candidate_times = [item["dt"] for item in all_deploys] or [item["dt"] for item in all_releases]
        ref_now = max(candidate_times) if candidate_times else datetime.now(timezone.utc)

    window_start = ref_now - timedelta(days=safe_window_days)
    requested_window = {
        "start": _format_utc(window_start),
        "end": _format_utc(ref_now),
        "days": safe_window_days,
    }

    window_deploys = [d for d in all_deploys if window_start <= d["dt"] <= ref_now]
    window_releases = [r for r in all_releases if window_start <= r["dt"] <= ref_now]

    if window_deploys:
        prod_deploys = [d for d in window_deploys if _is_production_environment(d["environment"])]
        if prod_deploys:
            events = prod_deploys
            env_filter = "production"
            source = "production_deployments"
        else:
            events = window_deploys
            env_filter = "all_deployments_fallback"
            source = "all_deployments_fallback"
        provenance = "github_deployments"
    elif window_releases:
        events = window_releases
        env_filter = "releases"
        source = "github_releases_fallback"
        provenance = "github_releases_fallback"
    else:
        return {
            "provenance": "insufficient_data",
            "environment_filter": "none",
            "window_days": safe_window_days,
            "requested_window": requested_window,
            "actual_window": None,
            "coverage": "none",
            "source": "none",
            "state": "insufficient_data",
            "evidence_classification": {
                "deployment_evidence": "none",
                "is_fallback": False,
                "rework_method": "none",
            },
            "deployment_frequency_per_week": None,
            "lead_time_hours": None,
            "change_failure_rate_pct": None,
            "deployment_rework_rate_pct": None,
            "mttr_minutes": None,
            "band": "Insufficient Data",
            "throughput_score": None,
            "stability_score": None,
            "overall_score_10": None,
            "metric_bands": {
                "deployment_frequency": "Insufficient Data",
                "lead_time": "Insufficient Data",
                "change_failure_rate": "Insufficient Data",
                "deployment_rework_rate": "Insufficient Data",
                "mttr": "Insufficient Data",
            },
            "counts": {
                "total_deployments": 0,
                "successful_deployments": 0,
                "failed_deployments": 0,
                "revert_or_hotfix_failures": 0,
                "lead_time_samples": 0,
                "mttr_incidents": 0,
            },
        }

    # Resolve actual observed coverage so partial caches never masquerade as full windows.
    parsed_observed_start = _parse_utc(observed_start_utc)
    if parsed_observed_start is not None:
        clamped_start = min(ref_now, max(window_start, parsed_observed_start))
        raw_days = max(0.0, (ref_now - clamped_start).total_seconds() / 86400.0)
        rounded_int = int(round(raw_days))
        actual_days: int | float = (
            rounded_int if abs(raw_days - rounded_int) < 1e-6 else round(raw_days, 2)
        )
        if actual_days <= 0:
            coverage = "none"
        elif clamped_start > window_start:
            coverage = "incomplete"
        else:
            coverage = "complete"
        actual_window: Optional[dict[str, Any]] = {
            "start": _format_utc(clamped_start),
            "end": _format_utc(ref_now),
            "days": actual_days,
        }
    elif observed_days is not None:
        clamped_days = max(0, min(int(observed_days), safe_window_days))
        actual_start = ref_now - timedelta(days=clamped_days)
        if clamped_days == 0:
            coverage = "none"
        elif clamped_days < safe_window_days:
            coverage = "incomplete"
        else:
            coverage = "complete"
        actual_window = {
            "start": _format_utc(actual_start),
            "end": _format_utc(ref_now),
            "days": clamped_days,
        }
    else:
        coverage = "complete"
        actual_window = {
            "start": _format_utc(window_start),
            "end": _format_utc(ref_now),
            "days": safe_window_days,
        }

    if coverage == "none":
        state = "insufficient_data"
    elif coverage == "incomplete":
        state = "partial"
    elif source == "production_deployments":
        state = "verified"
    else:
        state = "fallback"

    evidence_classification = {
        "deployment_evidence": source,
        "is_fallback": source != "production_deployments",
        "rework_method": "deployment_and_commit_rework_proxy",
    }

    events.sort(key=lambda item: item["dt"])

    successful_events = [ev for ev in events if ev["outcome"] == "success"]
    failed_events = [ev for ev in events if ev["outcome"] == "failure"]

    weeks = safe_window_days / 7.0
    deployment_frequency_per_week = round(len(successful_events) / weeks, 2)

    # Parse commits once for both lead time and 24-hour revert/hotfix attribution.
    parsed_commits: list[tuple[datetime, str, str]] = []
    for raw_commit in commits:
        rec = _extract_commit_record(raw_commit)
        if rec is not None:
            parsed_commits.append(rec)
    parsed_commits.sort(key=lambda item: item[0])

    # Lead time: median hours from commit timestamp to the first successful deploy
    # matching its SHA or chronologically following it.
    lead_time_samples: list[float] = []
    if successful_events and parsed_commits:
        success_times = [ev["dt"] for ev in successful_events]
        first_deploy_by_sha: dict[str, datetime] = {}
        for ev in successful_events:
            sha = ev["sha"]
            if sha and sha not in first_deploy_by_sha:
                first_deploy_by_sha[sha] = ev["dt"]

        last_deploy_dt = success_times[-1]
        for commit_dt, commit_sha, _ in parsed_commits:
            if commit_dt > last_deploy_dt:
                continue
            matched_deploy_dt: Optional[datetime] = None
            if commit_sha and commit_sha in first_deploy_by_sha:
                candidate_dt = first_deploy_by_sha[commit_sha]
                if candidate_dt >= commit_dt:
                    matched_deploy_dt = candidate_dt
            if matched_deploy_dt is None:
                pos = bisect_left(success_times, commit_dt)
                if pos < len(success_times):
                    matched_deploy_dt = success_times[pos]
            if matched_deploy_dt is not None:
                delta_hours = max(0.0, (matched_deploy_dt - commit_dt).total_seconds() / 3600.0)
                lead_time_samples.append(delta_hours)

    lead_time_hours = (
        round(float(statistics.median(lead_time_samples)), 2)
        if lead_time_samples
        else None
    )

    # Change failure rate: failed deployments plus successful deployments followed
    # within 24 hours by a revert or hotfix commit attributed to the most recent deploy.
    max_revert_window_s = 24.0 * 3600.0
    revert_attributed_indices: set[int] = set()
    if successful_events and parsed_commits:
        success_times = [ev["dt"] for ev in successful_events]
        for commit_dt, _, message in parsed_commits:
            if not _REVERT_OR_HOTFIX_RE.search(message):
                continue
            # Find the latest successful deploy strictly before this revert/hotfix commit.
            idx = bisect_left(success_times, commit_dt) - 1
            if idx < 0:
                continue
            delta_s = (commit_dt - success_times[idx]).total_seconds()
            if 0.0 < delta_s <= max_revert_window_s:
                revert_attributed_indices.add(idx)

    total_deploys = len(events)
    failed_count = len(failed_events)
    revert_failure_count = len(revert_attributed_indices)
    total_failures = min(total_deploys, failed_count + revert_failure_count)
    change_failure_rate_pct = (
        round((total_failures / float(total_deploys)) * 100.0, 1)
        if total_deploys > 0
        else None
    )

    # Deployment rework rate: window deployments representing rollback/hotfix/revert
    # metadata, commit message signals, or immediately followed within 24h by rework.
    commit_message_by_sha: dict[str, str] = {}
    for _, commit_sha, message in parsed_commits:
        if commit_sha and message:
            existing_msg = commit_message_by_sha.get(commit_sha, "")
            commit_message_by_sha[commit_sha] = f"{existing_msg}\n{message}" if existing_msg else message

    explicit_rework_indices: set[int] = set()
    for ev_idx, ev in enumerate(events):
        fields = (
            ev.get("environment", ""),
            ev.get("description", ""),
            ev.get("ref", ""),
            ev.get("raw_status", ""),
            ev.get("tag_name", ""),
            commit_message_by_sha.get(ev.get("sha", ""), ""),
        )
        if any(_is_rework_text(field) for field in fields if field):
            explicit_rework_indices.add(ev_idx)

    rework_indices: set[int] = set(explicit_rework_indices)
    success_event_indices = [i for i, ev in enumerate(events) if ev["outcome"] == "success"]
    for succ_idx in revert_attributed_indices:
        if 0 <= succ_idx < len(success_event_indices):
            rework_indices.add(success_event_indices[succ_idx])

    for ev_idx in range(len(events) - 1):
        if (ev_idx + 1) in explicit_rework_indices:
            delta_s = (events[ev_idx + 1]["dt"] - events[ev_idx]["dt"]).total_seconds()
            if 0.0 < delta_s <= max_revert_window_s:
                rework_indices.add(ev_idx)

    deployment_rework_rate_pct = (
        round(min(100.0, (len(rework_indices) / float(total_deploys)) * 100.0), 1)
        if total_deploys > 0
        else None
    )

    # MTTR: median minutes from the start of a failed deploy incident to the next
    # successful deployment (consecutive failures merge into a single outage window).
    mttr_samples: list[float] = []
    open_incident_start: Optional[datetime] = None
    for ev in events:
        if ev["outcome"] == "failure":
            if open_incident_start is None:
                open_incident_start = ev["dt"]
        elif ev["outcome"] == "success":
            if open_incident_start is not None:
                recovery_minutes = max(0.0, (ev["dt"] - open_incident_start).total_seconds() / 60.0)
                mttr_samples.append(recovery_minutes)
                open_incident_start = None

    mttr_minutes = (
        round(float(statistics.median(mttr_samples)), 2)
        if mttr_samples
        else None
    )

    metric_bands = {
        "deployment_frequency": _band_deployment_frequency(deployment_frequency_per_week),
        "lead_time": _band_lead_time(lead_time_hours),
        "change_failure_rate": _band_change_failure_rate(change_failure_rate_pct),
        "deployment_rework_rate": _band_deployment_rework_rate(deployment_rework_rate_pct),
        "mttr": _band_mttr(mttr_minutes),
    }

    throughput_raw, throughput_score = _factor_score_10(metric_bands, _THROUGHPUT_METRICS)
    stability_raw, stability_score = _factor_score_10(metric_bands, _STABILITY_METRICS)
    available_factors = [val for val in (throughput_raw, stability_raw) if val is not None]
    overall_score_10 = (
        round(sum(available_factors) / float(len(available_factors)), 1)
        if available_factors
        else None
    )

    return {
        "provenance": provenance,
        "environment_filter": env_filter,
        "window_days": safe_window_days,
        "requested_window": requested_window,
        "actual_window": actual_window,
        "coverage": coverage,
        "source": source,
        "state": state,
        "evidence_classification": evidence_classification,
        "deployment_frequency_per_week": deployment_frequency_per_week,
        "lead_time_hours": lead_time_hours,
        "change_failure_rate_pct": change_failure_rate_pct,
        "deployment_rework_rate_pct": deployment_rework_rate_pct,
        "mttr_minutes": mttr_minutes,
        "band": _overall_band(metric_bands),
        "throughput_score": throughput_score,
        "stability_score": stability_score,
        "overall_score_10": overall_score_10,
        "metric_bands": metric_bands,
        "counts": {
            "total_deployments": total_deploys,
            "successful_deployments": len(successful_events),
            "failed_deployments": failed_count,
            "revert_or_hotfix_failures": revert_failure_count,
            "lead_time_samples": len(lead_time_samples),
            "mttr_incidents": len(mttr_samples),
        },
    }


__all__ = ["compute_dora_metrics", "compute_metric_delta_pp"]
