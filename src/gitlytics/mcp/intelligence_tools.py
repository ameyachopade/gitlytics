# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Local Git intelligence and pre-edit risk gate tool handlers for the local MCP server."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Sequence

from gitlytics.intelligence.local_git import analyze_local_repo, get_staged_files
from gitlytics.intelligence.risk_gate import evaluate_change_risk, load_local_repo_rules
from gitlytics.intelligence.scoring import calibrate_confidence

from .schemas import VALID_BUCKET_FILTERS, VALID_PROFILE_MODES, VALID_RESPONSE_FORMATS


def local_analyze_repo(
    *,
    path: str = ".",
    days: int = 90,
    files: Optional[Sequence[str]] = None,
    staged: bool = False,
    bucket_filter: str = "source_code",
    profile_mode: str = "auto",
    response_format: str = "concise",
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Run offline Git intelligence or pre-edit behavioral risk gate with compact meta envelope."""
    clean_bucket = (bucket_filter or "source_code").strip().lower()
    if clean_bucket not in VALID_BUCKET_FILTERS:
        raise ValueError(f"bucket_filter must be one of {list(VALID_BUCKET_FILTERS)}.")

    clean_profile = (profile_mode or "auto").strip().lower()
    if clean_profile not in VALID_PROFILE_MODES:
        raise ValueError(f"profile_mode must be one of {list(VALID_PROFILE_MODES)}.")
    profile_override = None if clean_profile == "auto" else clean_profile

    clean_format = (response_format or "concise").strip().lower()
    if clean_format not in VALID_RESPONSE_FORMATS:
        raise ValueError(f"response_format must be one of {list(VALID_RESPONSE_FORMATS)}.")

    if allowed_root is None:
        analyze_root_raw = (os.environ.get("GITLYTICS_ANALYZE_ROOT") or "").strip()
        resolved_root = (
            Path(analyze_root_raw).expanduser().resolve()
            if analyze_root_raw
            else Path(os.getcwd()).resolve()
        )
    else:
        resolved_root = allowed_root

    explicit_files = [str(f).strip() for f in (files or ()) if str(f).strip()]
    risk_mode = bool(explicit_files or staged)

    report = analyze_local_repo(
        path or ".",
        days=int(days),
        allowed_root=resolved_root,
        bucket_filter=clean_bucket,
        profile_override=profile_override,
        include_diff_maintainability=(not risk_mode and clean_format == "detailed"),
    )

    coverage = report.get("coverage") or {}
    meta_envelope: dict[str, Any] = {
        "source": "local_git",
        "window_days": int(coverage.get("window_days") or report["days"]),
        "sampled_commits": int(coverage.get("sampled_items") or report["total_commits"]),
        "bots_excluded": int(coverage.get("bots_excluded") or 0),
        "truncated": bool(coverage.get("truncated", False)),
        "bucket_filter": clean_bucket,
        "profile_mode": report["profile_mode"],
        "response_format": clean_format,
    }

    if risk_mode:
        target_files = list(explicit_files)
        if staged:
            for staged_path in get_staged_files(report["path"], allowed_root=resolved_root):
                if staged_path not in target_files:
                    target_files.append(staged_path)

        rules = load_local_repo_rules(Path(report["path"]))
        findings_list = report.get("engineering_findings") or []
        confidence = (
            float(findings_list[0]["confidence"])
            if findings_list and findings_list[0].get("confidence") is not None
            else calibrate_confidence(
                sampled_items=int(coverage.get("sampled_items") or report.get("total_commits") or 0),
                enriched_ratio=float(coverage.get("enriched_ratio", 1.0)),
                truncated=bool(coverage.get("truncated", False)),
            )
        )
        risk_result = evaluate_change_risk(
            target_files,
            hotspots=report.get("hotspots") or [],
            coupling_pairs=report.get("temporal_coupling") or [],
            ownership=report.get("ownership") or {},
            repo_rules=rules,
            confidence=confidence,
            coverage=coverage,
        )
        if clean_format == "concise":
            return {
                "repo_name": report["repo_name"],
                "branch": report["branch"],
                **risk_result.to_concise_dict(),
                "meta": meta_envelope,
            }
        return {
            "repo_name": report["repo_name"],
            "branch": report["branch"],
            "profile_mode": report["profile_mode"],
            **risk_result.to_dict(),
            "meta": meta_envelope,
        }

    if clean_format == "detailed":
        return {
            **report,
            "meta": meta_envelope,
        }

    rework_full = report.get("rework_14d") or {}
    rework_summary = {
        "window_days": rework_full.get("window_days", 14),
        "rework_14d_pct": rework_full.get("rework_14d_pct", 0.0),
        "revert_rate_pct": rework_full.get("revert_rate_pct", 0.0),
        "rework_touches": rework_full.get("rework_touches", 0),
        "total_touches": rework_full.get("total_touches", 0),
    }
    return {
        "path": report["path"],
        "repo_name": report["repo_name"],
        "branch": report["branch"],
        "days": report["days"],
        "profile_mode": report["profile_mode"],
        "total_commits": report["total_commits"],
        "active_authors": report["active_authors"],
        "bus_factor": report["bus_factor"],
        "commits_per_week": report["commits_per_week"],
        "health_score_breakdown": report["health_score_breakdown"],
        "file_bucket_counts": report["file_bucket_counts"],
        "hotspots": (report.get("hotspots") or [])[:5],
        "findings": (report.get("findings") or [])[:5],
        "temporal_coupling": (report.get("temporal_coupling") or [])[:5],
        "rework_14d": rework_summary,
        "recommendations": (report.get("recommendations") or [])[:5],
        "agent_prompt": report["agent_prompt"],
        "meta": meta_envelope,
    }


__all__ = ["local_analyze_repo"]
