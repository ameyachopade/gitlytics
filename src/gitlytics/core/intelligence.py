# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Compatibility re-export shim for gitlytics.intelligence."""

from __future__ import annotations

from gitlytics.intelligence import (
    analyze_local_diff_maintainability,
    analyze_local_repo,
    build_churn_findings,
    build_deterministic_recommendations,
    calibrate_confidence,
    classify_author,
    classify_file_bucket,
    compute_14d_rework_rate,
    compute_ownership_metrics,
    compute_temporal_coupling,
    compute_unified_health_score,
    detect_profile_mode,
    evaluate_change_risk,
    evaluate_working_agreements,
    extract_coauthors,
    get_staged_files,
    health_label_for_score,
    load_local_repo_rules,
)

__all__ = [
    "analyze_local_diff_maintainability",
    "analyze_local_repo",
    "build_churn_findings",
    "build_deterministic_recommendations",
    "calibrate_confidence",
    "classify_author",
    "classify_file_bucket",
    "compute_14d_rework_rate",
    "compute_ownership_metrics",
    "compute_temporal_coupling",
    "compute_unified_health_score",
    "detect_profile_mode",
    "evaluate_change_risk",
    "evaluate_working_agreements",
    "extract_coauthors",
    "get_staged_files",
    "health_label_for_score",
    "load_local_repo_rules",
]
