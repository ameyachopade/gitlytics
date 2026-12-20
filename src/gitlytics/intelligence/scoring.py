# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Calibrated confidence, unified 4-pillar health scoring, agreements, and recommendations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .models import (
    EngineeringFinding,
    HealthScoreBreakdown,
    PillarScore,
    ProfileMode,
    WorkingAgreementResult,
)

_SOLO_AGREEMENT_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "metric_key": "ci_pass_rate_pct",
        "label": "CI pass rate >= 90%",
        "operator": ">=",
        "target_value": 90.0,
        "unit": "%",
    },
    {
        "metric_key": "rework_14d_pct",
        "label": "14-day rework rate <= 25%",
        "operator": "<=",
        "target_value": 25.0,
        "unit": "%",
    },
    {
        "metric_key": "oss_readiness_pct",
        "label": "OSS readiness >= 75%",
        "operator": ">=",
        "target_value": 75.0,
        "unit": "%",
    },
    {
        "metric_key": "days_since_last_commit",
        "label": "Active commit cadence <= 30 days",
        "operator": "<=",
        "target_value": 30.0,
        "unit": "days",
    },
)

_TEAM_AGREEMENT_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "metric_key": "ci_pass_rate_pct",
        "label": "CI pass rate >= 90%",
        "operator": ">=",
        "target_value": 90.0,
        "unit": "%",
    },
    {
        "metric_key": "pr_review_coverage_pct",
        "label": "PR review coverage >= 80%",
        "operator": ">=",
        "target_value": 80.0,
        "unit": "%",
    },
    {
        "metric_key": "median_merge_hours",
        "label": "Median PR merge time <= 48h",
        "operator": "<=",
        "target_value": 48.0,
        "unit": "hours",
    },
    {
        "metric_key": "bus_factor",
        "label": "Repository bus factor >= 2",
        "operator": ">=",
        "target_value": 2.0,
        "unit": "contributors",
    },
    {
        "metric_key": "rework_14d_pct",
        "label": "14-day rework rate <= 20%",
        "operator": "<=",
        "target_value": 20.0,
        "unit": "%",
    },
)

_PRIORITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def calibrate_confidence(
    *,
    sampled_items: int,
    total_estimated: int | None = None,
    enriched_ratio: float = 1.0,
    truncated: bool = False,
    min_threshold: int = 10,
) -> float:
    """Compute a calibrated 0.40..0.95 confidence score from sample completeness.

    Replaces hardcoded 0.95 confidence values by penalizing partial file
    enrichment, small sample windows, and API truncation caps.
    """
    safe_sampled = max(0, int(sampled_items))
    if safe_sampled == 0:
        return 0.40

    safe_enriched = _clamp(float(enriched_ratio), 0.0, 1.0)
    safe_threshold = max(1, int(min_threshold))
    sample_factor = min(1.0, safe_sampled / float(safe_threshold))

    if total_estimated is not None and total_estimated > 0:
        coverage_factor = min(1.0, safe_sampled / float(total_estimated))
    else:
        coverage_factor = 1.0

    raw = 0.40 + 0.55 * (
        0.40 * sample_factor + 0.40 * safe_enriched + 0.20 * coverage_factor
    )
    if truncated:
        raw -= 0.08

    return round(_clamp(raw, 0.40, 0.95), 2)


def health_label_for_score(score: float | int | None) -> str:
    """Return the unified health tier label shared across CLI, API, UI, and MCP."""
    if score is None:
        return "Insufficient Data"
    numeric = float(score)
    if numeric >= 80.0:
        return "Excellent"
    if numeric >= 65.0:
        return "Good"
    if numeric >= 45.0:
        return "Fair"
    return "Needs Attention"


def _score_ci_pillar(ci_stats: Mapping[str, Any], weight: float) -> PillarScore:
    explicit = _to_float(ci_stats.get("score"))
    total_runs = _to_float(ci_stats.get("total_runs")) or 0.0
    pass_rate_pct = _to_float(ci_stats.get("pass_rate_pct"))
    if pass_rate_pct is None:
        raw_rate = _to_float(ci_stats.get("pass_rate"))
        if raw_rate is not None:
            pass_rate_pct = raw_rate * 100.0 if 0.0 <= raw_rate <= 1.0 else raw_rate
    if pass_rate_pct is None and total_runs > 0:
        passed = _to_float(ci_stats.get("passed_runs"))
        if passed is not None:
            pass_rate_pct = (passed / total_runs) * 100.0

    observed = explicit is not None or pass_rate_pct is not None or total_runs > 0
    if not observed:
        return PillarScore(
            key="ci",
            label="CI Reliability",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No CI runs observed in window.",
        )

    head_status = str(ci_stats.get("head_status") or "unknown").lower()
    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    else:
        score = _clamp(pass_rate_pct if pass_rate_pct is not None else 0.0, 0.0, 100.0)
        if head_status == "failing":
            score = _clamp(score - 10.0, 0.0, 100.0)

    return PillarScore(
        key="ci",
        label="CI Reliability",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=f"Pass rate {round(score, 1)}% (HEAD: {head_status}).",
        metrics={
            "pass_rate_pct": round(pass_rate_pct, 1) if pass_rate_pct is not None else None,
            "total_runs": int(total_runs),
            "head_status": head_status,
        },
    )


def _score_stability_pillar(stability_stats: Mapping[str, Any], weight: float) -> PillarScore:
    explicit = _to_float(stability_stats.get("score"))
    rework_pct = _to_float(stability_stats.get("rework_14d_pct"))
    revert_pct = _to_float(stability_stats.get("revert_rate_pct"))
    copy_paste_pct = _to_float(stability_stats.get("copy_pasted_block_pct"))
    concentration_pct = _to_float(stability_stats.get("hotspot_concentration_pct"))
    total_commits = _to_float(stability_stats.get("total_commits")) or 0.0
    files_changed = _to_float(stability_stats.get("files_changed")) or 0.0

    observed = any(
        val is not None
        for val in (explicit, rework_pct, revert_pct, copy_paste_pct, concentration_pct)
    ) or total_commits > 0 or files_changed > 0

    if not observed:
        return PillarScore(
            key="code_stability",
            label="Code Stability",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No commit stability signals observed.",
        )

    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    else:
        score = 100.0
        if rework_pct is not None and rework_pct > 10.0:
            score -= min(45.0, (rework_pct - 10.0) * 1.2)
        if revert_pct is not None and revert_pct > 0.0:
            score -= min(25.0, revert_pct * 2.0)
        if copy_paste_pct is not None and copy_paste_pct > 10.0:
            score -= min(20.0, (copy_paste_pct - 10.0) * 0.8)
        if concentration_pct is not None and concentration_pct > 40.0:
            score -= min(20.0, (concentration_pct - 40.0) * 0.5)
        score = _clamp(score, 0.0, 100.0)

    return PillarScore(
        key="code_stability",
        label="Code Stability",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=(
            f"14-day rework {round(rework_pct, 1)}%"
            if rework_pct is not None
            else f"Stability score {round(score, 1)}/100."
        ),
        metrics={
            "rework_14d_pct": rework_pct,
            "revert_rate_pct": revert_pct,
            "copy_pasted_block_pct": copy_paste_pct,
        },
    )


def _score_oss_readiness_pillar(
    oss_readiness: Mapping[str, Any] | None,
    weight: float,
) -> PillarScore:
    data = oss_readiness or {}
    explicit = _to_float(data.get("score"))
    if explicit is None:
        explicit = _to_float(data.get("readiness_pct"))
    passed = _to_float(data.get("passed_checks"))
    total = _to_float(data.get("total_checks"))
    checks = data.get("checks")

    score: float | None = None
    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    elif passed is not None and total is not None and total > 0:
        score = _clamp((passed / total) * 100.0, 0.0, 100.0)
    elif isinstance(checks, Mapping) and checks:
        bool_items = [bool(v) for v in checks.values()]
        score = _clamp(sum(bool_items) / len(bool_items) * 100.0, 0.0, 100.0)
    elif isinstance(checks, Sequence) and not isinstance(checks, (str, bytes)) and checks:
        passed_count = sum(
            1 for item in checks if isinstance(item, Mapping) and item.get("passed")
        )
        score = _clamp(passed_count / len(checks) * 100.0, 0.0, 100.0)

    if score is None:
        return PillarScore(
            key="oss_readiness",
            label="OSS Readiness",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No OSS readiness checks available.",
        )

    return PillarScore(
        key="oss_readiness",
        label="OSS Readiness",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=f"OSS readiness {round(score, 1)}%.",
        metrics={"readiness_pct": round(score, 1)},
    )


def _score_activity_pillar(
    activity_stats: Mapping[str, Any] | None,
    weight: float,
) -> PillarScore:
    data = activity_stats or {}
    explicit = _to_float(data.get("score"))
    commits = _to_float(data.get("commits_in_window"))
    if commits is None:
        commits = _to_float(data.get("commits_90d"))
    releases = _to_float(data.get("releases_in_window"))
    if releases is None:
        releases = _to_float(data.get("releases_90d"))
    days_since = _to_float(data.get("days_since_last_commit"))

    observed = any(v is not None for v in (explicit, commits, releases, days_since))
    if not observed:
        return PillarScore(
            key="activity_releases",
            label="Activity & Releases",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No recent activity or release signals observed.",
        )

    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    else:
        commit_count = commits or 0.0
        if commit_count >= 20:
            commit_pts = 60.0
        elif commit_count >= 10:
            commit_pts = 50.0
        elif commit_count >= 5:
            commit_pts = 40.0
        elif commit_count >= 1:
            commit_pts = 30.0
        else:
            commit_pts = 10.0

        if days_since is not None:
            if days_since > 180:
                commit_pts -= 25.0
            elif days_since > 90:
                commit_pts -= 15.0
            elif days_since > 30:
                commit_pts -= 5.0

        release_count = releases or 0.0
        if release_count >= 2:
            release_pts = 40.0
        elif release_count >= 1:
            release_pts = 32.0
        else:
            release_pts = 18.0 if commit_count >= 5 else 8.0

        score = _clamp(commit_pts + release_pts, 0.0, 100.0)

    return PillarScore(
        key="activity_releases",
        label="Activity & Releases",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=(
            f"{int(commits or 0)} commits, {int(releases or 0)} releases in window."
        ),
        metrics={
            "commits_in_window": int(commits) if commits is not None else None,
            "releases_in_window": int(releases) if releases is not None else None,
            "days_since_last_commit": days_since,
        },
    )


def _score_pr_flow_pillar(pr_stats: Mapping[str, Any], weight: float) -> PillarScore:
    explicit = _to_float(pr_stats.get("score"))
    total_prs = _to_float(pr_stats.get("total_prs")) or _to_float(pr_stats.get("merged_prs")) or 0.0
    review_cov = _to_float(pr_stats.get("review_coverage_pct"))
    merge_hours = _to_float(pr_stats.get("median_merge_hours"))
    if merge_hours is None:
        merge_hours = _to_float(pr_stats.get("avg_merge_hours"))
    unreviewed_pct = _to_float(pr_stats.get("unreviewed_merge_pct"))
    median_lines = _to_float(pr_stats.get("median_pr_lines"))

    observed = (
        explicit is not None
        or total_prs > 0
        or review_cov is not None
        or merge_hours is not None
    )
    if not observed:
        return PillarScore(
            key="pr_flow",
            label="PR Flow & Review",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No pull requests observed in window.",
        )

    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    else:
        cov_val = _clamp(review_cov if review_cov is not None else 60.0, 0.0, 100.0)
        review_pts = cov_val * 0.45

        if merge_hours is None:
            speed_pts = 25.0
        elif merge_hours <= 24.0:
            speed_pts = 35.0
        elif merge_hours <= 48.0:
            speed_pts = 30.0
        elif merge_hours <= 72.0:
            speed_pts = 24.0
        elif merge_hours <= 168.0:
            speed_pts = 16.0
        else:
            speed_pts = 8.0

        hygiene_pts = 20.0
        if unreviewed_pct is not None and unreviewed_pct > 20.0:
            hygiene_pts -= min(12.0, (unreviewed_pct - 20.0) * 0.25)
        if median_lines is not None and median_lines > 800.0:
            hygiene_pts -= min(8.0, (median_lines - 800.0) / 200.0)

        score = _clamp(review_pts + speed_pts + max(0.0, hygiene_pts), 0.0, 100.0)

    return PillarScore(
        key="pr_flow",
        label="PR Flow & Review",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=(
            f"Review coverage {round(review_cov, 1)}%"
            if review_cov is not None
            else f"PR flow score {round(score, 1)}/100."
        ),
        metrics={
            "total_prs": int(total_prs),
            "review_coverage_pct": review_cov,
            "median_merge_hours": merge_hours,
        },
    )


def _score_ownership_pillar(ownership_stats: Mapping[str, Any], weight: float) -> PillarScore:
    explicit = _to_float(ownership_stats.get("score"))
    bus_factor = _to_float(ownership_stats.get("bus_factor"))
    active_share = _to_float(ownership_stats.get("active_share_pct"))
    total_humans = _to_float(ownership_stats.get("total_human_contributors"))
    islands = _to_float(ownership_stats.get("knowledge_island_count")) or 0.0
    losses = _to_float(ownership_stats.get("knowledge_loss_count")) or 0.0

    observed = any(
        val is not None for val in (explicit, bus_factor, active_share, total_humans)
    )
    if not observed:
        return PillarScore(
            key="ownership",
            label="Bus Factor & Knowledge",
            weight=weight,
            score=None,
            weighted_points=None,
            observed=False,
            detail="No contributor ownership signals observed.",
        )

    if explicit is not None:
        score = _clamp(explicit, 0.0, 100.0)
    else:
        bf = int(bus_factor) if bus_factor is not None else 1
        if bf >= 3:
            bf_pts = 50.0
        elif bf == 2:
            bf_pts = 38.0
        elif bf == 1:
            bf_pts = 18.0
        else:
            bf_pts = 0.0

        active_pts = _clamp(active_share if active_share is not None else 100.0, 0.0, 100.0) * 0.30
        distribution_pts = max(0.0, 20.0 - 4.0 * islands - 6.0 * losses)
        score = _clamp(bf_pts + active_pts + distribution_pts, 0.0, 100.0)

    return PillarScore(
        key="ownership",
        label="Bus Factor & Knowledge",
        weight=weight,
        score=round(score, 1),
        weighted_points=round(score * weight, 2),
        observed=True,
        detail=f"Bus factor {int(bus_factor or 0)}, active ownership {round(active_share or 0.0, 1)}%.",
        metrics={
            "bus_factor": int(bus_factor) if bus_factor is not None else None,
            "active_share_pct": active_share,
            "knowledge_island_count": int(islands),
            "knowledge_loss_count": int(losses),
        },
    )


def compute_unified_health_score(
    *,
    profile_mode: ProfileMode,
    ci_stats: Mapping[str, Any],
    pr_stats: Mapping[str, Any],
    ownership_stats: Mapping[str, Any],
    stability_stats: Mapping[str, Any],
    oss_readiness: Mapping[str, Any] | None = None,
    activity_stats: Mapping[str, Any] | None = None,
) -> HealthScoreBreakdown:
    """Compute transparent 4-pillar health score tailored to solo_oss or team mode.

    In solo_oss mode, bus factor is surfaced as an informational badge rather
    than a scored penalty so healthy solo OSS projects are never penalized for
    having a single maintainer.
    """
    informational_badges: list[dict[str, Any]] = []

    if profile_mode == "solo_oss":
        pillars = (
            _score_ci_pillar(ci_stats, 0.30),
            _score_stability_pillar(stability_stats, 0.25),
            _score_oss_readiness_pillar(oss_readiness, 0.25),
            _score_activity_pillar(activity_stats, 0.20),
        )
        bus_factor = _to_float(ownership_stats.get("bus_factor"))
        if bus_factor is not None:
            informational_badges.append(
                {
                    "key": "bus_factor",
                    "label": "Bus Factor",
                    "value": int(bus_factor),
                    "informational": True,
                    "detail": "Informational in solo_oss mode (not scored as a penalty).",
                }
            )
    else:
        pillars = (
            _score_pr_flow_pillar(pr_stats, 0.30),
            _score_ci_pillar(ci_stats, 0.25),
            _score_ownership_pillar(ownership_stats, 0.25),
            _score_stability_pillar(stability_stats, 0.20),
        )

    observed_pillars = [p for p in pillars if p.observed and p.score is not None]
    observed_count = len(observed_pillars)
    observed_weight = round(sum(p.weight for p in observed_pillars), 4)
    minimum_required = 2

    if observed_count < minimum_required or observed_weight <= 0.0:
        return HealthScoreBreakdown(
            score=None,
            label="Insufficient Data",
            profile_mode=profile_mode,
            pillars=pillars,
            informational_badges=tuple(informational_badges),
            observed_pillar_count=observed_count,
            minimum_required_pillars=minimum_required,
            observed_weight=observed_weight,
        )

    weighted_sum = sum((p.score or 0.0) * p.weight for p in observed_pillars)
    normalized = int(round(_clamp(weighted_sum / observed_weight, 0.0, 100.0)))

    return HealthScoreBreakdown(
        score=normalized,
        label=health_label_for_score(normalized),
        profile_mode=profile_mode,
        pillars=pillars,
        informational_badges=tuple(informational_badges),
        observed_pillar_count=observed_count,
        minimum_required_pillars=minimum_required,
        observed_weight=observed_weight,
    )


def _compare_metric(actual: float, operator: str, target: float) -> bool:
    if operator == ">=":
        return actual >= target
    if operator == "<=":
        return actual <= target
    if operator == ">":
        return actual > target
    if operator == "<":
        return actual < target
    raise ValueError(f"Unsupported working agreement operator: {operator!r}")


def evaluate_working_agreements(
    metrics: Mapping[str, Any],
    profile_mode: ProfileMode,
    custom_rules: Sequence[Mapping[str, Any]] | None = None,
) -> list[WorkingAgreementResult]:
    """Evaluate preset and custom working agreements against measured metrics."""
    base_presets = (
        _SOLO_AGREEMENT_PRESETS if profile_mode == "solo_oss" else _TEAM_AGREEMENT_PRESETS
    )
    ordered_keys: list[str] = []
    specs: dict[str, dict[str, Any]] = {}

    for preset in base_presets:
        key = preset["metric_key"]
        ordered_keys.append(key)
        specs[key] = dict(preset)

    for rule in custom_rules or ():
        key = str(rule.get("metric_key") or "").strip()
        if not key:
            continue
        if rule.get("enabled") is False:
            specs.pop(key, None)
            if key in ordered_keys:
                ordered_keys.remove(key)
            continue
        existing = specs.get(key, {})
        operator = str(rule.get("operator") or existing.get("operator") or ">=").strip()
        target = _to_float(rule.get("target_value"))
        if target is None:
            target = _to_float(existing.get("target_value"))
        if target is None:
            continue
        unit = str(rule.get("unit") if "unit" in rule else existing.get("unit", ""))
        label = str(
            rule.get("label")
            or existing.get("label")
            or f"{key} {operator} {target:g}{unit}"
        )
        merged = {
            "metric_key": key,
            "label": label,
            "operator": operator,
            "target_value": target,
            "unit": unit,
            "streak_weeks": int(rule.get("streak_weeks") or existing.get("streak_weeks") or 0),
        }
        if key not in ordered_keys:
            ordered_keys.append(key)
        specs[key] = merged

    results: list[WorkingAgreementResult] = []
    for key in ordered_keys:
        spec = specs[key]
        actual = _to_float(metrics.get(key))
        operator = spec["operator"]
        target = float(spec["target_value"])
        unit = spec.get("unit", "")
        if actual is None:
            status = "insufficient_data"
            detail = f"Metric '{key}' not observed in current window."
        else:
            met = _compare_metric(actual, operator, target)
            status = "met" if met else "drifting"
            detail = f"Measured {actual:g}{unit} vs target {operator} {target:g}{unit}."
        results.append(
            WorkingAgreementResult(
                metric_key=key,
                label=spec["label"],
                operator=operator,
                target_value=target,
                actual_value=actual,
                status=status,
                profile_mode=profile_mode,
                unit=unit,
                detail=detail,
                streak_weeks=int(spec.get("streak_weeks", 0)),
            )
        )
    return results


def _finding_attr(item: EngineeringFinding | Mapping[str, Any], key: str, default: Any = None) -> Any:
    if isinstance(item, EngineeringFinding):
        return getattr(item, key, default)
    return item.get(key, default)


def _sanitize_prompt_identifier(raw: str, *, max_len: int = 120) -> str:
    """Strip control characters and wrap untrusted repo/file identifiers as data-only text."""
    cleaned = "".join(ch if ch.isprintable() and ch not in "\r\n\t`" else " " for ch in str(raw or ""))
    collapsed = " ".join(cleaned.split())
    if len(collapsed) > max_len:
        collapsed = collapsed[: max_len - 3].rstrip() + "..."
    return f"`{collapsed}`" if collapsed else "`unknown`"


def _default_fix_and_prompt(
    kind: str,
    repo_name: str,
    files: list[str],
    title: str,
) -> tuple[str, str]:
    safe_repo = _sanitize_prompt_identifier(repo_name, max_len=100)
    safe_files = [_sanitize_prompt_identifier(f, max_len=120) for f in files[:3] if str(f or "").strip()]
    file_hint = ", ".join(safe_files) if safe_files else "the affected modules"
    safe_title = _sanitize_prompt_identifier(title, max_len=140)
    if kind == "churn_hotspot":
        return (
            f"Split high-churn responsibilities in {file_hint} into smaller modules and add regression tests.",
            f"Inspect {file_hint} in {safe_repo}. Identify why it changes frequently, extract cohesive helpers, and add targeted unit tests.",
        )
    if kind == "temporal_coupling":
        return (
            f"Decouple co-changing files ({file_hint}) behind a shared interface or co-locate shared contracts.",
            f"Review coupled files {file_hint} in {safe_repo} and propose a refactor that reduces implicit cross-file edits.",
        )
    if kind == "ci_failure":
        return (
            "Inspect the latest failing workflow logs on the default branch and stabilize the failing job before merging new work.",
            f"Check the failing CI workflow in {safe_repo}, reproduce the failure locally, fix the root cause, and re-run the test suite.",
        )
    if kind == "knowledge_island":
        return (
            f"Broaden ownership of {file_hint} via rotating reviews, pair sessions, and brief module README notes.",
            f"Document the architecture and invariants of {file_hint} in {safe_repo} and add tests covering its critical paths.",
        )
    if kind == "knowledge_loss":
        return (
            f"Assign an active owner and add characterization tests for {file_hint} before making behavioral edits.",
            f"Write characterization tests for {file_hint} in {safe_repo} to lock current behavior before refactoring.",
        )
    if kind == "bus_factor":
        return (
            "Distribute code reviews across active contributors and document release/onboarding workflows.",
            f"Review maintainer onboarding docs in {safe_repo} and add clear local setup and contribution instructions.",
        )
    if kind == "oss_readiness":
        return (
            "Add missing community health or workflow security controls (least-privilege permissions, pinned Actions, SECURITY.md).",
            f"Audit OSS readiness gaps in {safe_repo} and harden workflow permissions and pinned action SHAs.",
        )
    return (
        f"Address {safe_title} in {file_hint} and verify with automated tests.",
        f"Investigate {safe_title} in {safe_repo} ({file_hint}), implement a minimal verified fix, and run the test suite.",
    )


def build_deterministic_recommendations(
    findings: Sequence[EngineeringFinding | Mapping[str, Any]],
    *,
    repo_name: str,
) -> list[dict[str, Any]]:
    """Build actionable zero-LLM recommendations traced to exact finding IDs."""
    if not findings:
        return []

    non_info = [
        f for f in findings if str(_finding_attr(f, "severity", "medium")).lower() != "info"
    ]
    selected = non_info if non_info else list(findings)

    grouped: dict[str, list[EngineeringFinding | Mapping[str, Any]]] = {}
    for item in selected:
        kind = str(_finding_attr(item, "kind", "general"))
        grouped.setdefault(kind, []).append(item)

    recommendations: list[dict[str, Any]] = []
    for kind, items in grouped.items():
        items_sorted = sorted(
            items,
            key=lambda f: _PRIORITY_ORDER.get(
                str(_finding_attr(f, "severity", "medium")).lower(), 2
            ),
        )
        top = items_sorted[0]
        severity = str(_finding_attr(top, "severity", "medium")).lower()
        priority = "high" if severity in ("critical", "high") else (
            "medium" if severity == "medium" else "low"
        )
        finding_ids = [
            str(_finding_attr(item, "id", ""))
            for item in items_sorted
            if _finding_attr(item, "id")
        ]
        files = [
            str(_finding_attr(item, "file"))
            for item in items_sorted
            if _finding_attr(item, "file")
        ]
        title = str(_finding_attr(top, "title", f"Improve {kind}"))
        default_fix, default_prompt = _default_fix_and_prompt(kind, repo_name, files, title)

        how_to_fix = str(_finding_attr(top, "how_to_fix") or "").strip() or default_fix
        agent_prompt = str(_finding_attr(top, "agent_prompt") or "").strip() or default_prompt
        if repo_name and repo_name not in agent_prompt:
            agent_prompt = f"[{repo_name}] {agent_prompt}"

        recommendations.append(
            {
                "id": f"rec:{kind}",
                "kind": kind,
                "title": title,
                "priority": priority,
                "finding_ids": finding_ids,
                "how_to_fix": how_to_fix,
                "agent_prompt": agent_prompt,
                "provenance": "measured",
            }
        )

    recommendations.sort(key=lambda r: _PRIORITY_ORDER.get(r["priority"], 2))
    return recommendations


__all__ = [
    "build_deterministic_recommendations",
    "calibrate_confidence",
    "compute_unified_health_score",
    "evaluate_working_agreements",
    "health_label_for_score",
]
