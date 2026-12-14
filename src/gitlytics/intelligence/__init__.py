# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Shared forge-agnostic deterministic intelligence engine."""

from __future__ import annotations

from .agent_readiness import evaluate_agent_readiness
from .ai_durability import compute_ai_durability_scorecard
from .architecture import (
    build_monorepo_package_graph,
    detect_god_modules,
    detect_import_cycles,
    diff_new_cycles,
    new_import_cycles,
    render_architecture_mermaid,
)
from .classifier import (
    classify_author,
    classify_file_bucket,
    detect_profile_mode,
    extract_coauthors,
)
from .codeowners import (
    CodeownerRule,
    detect_codeowners_drift,
    parse_codeowners,
    rank_pr_triage_inbox,
    resolve_codeowners_for_path,
)
from .coverage import (
    MAX_COVERAGE_PAYLOAD_BYTES,
    compute_uncovered_hotspots,
    parse_coverage_summary,
    request_github_oidc_token,
    upload_coverage_summary,
)
from .diff_metrics import analyze_local_diff_maintainability
from .dora import compute_dora_metrics
from .hotspots import (
    build_churn_findings,
    compute_14d_rework_rate,
    compute_temporal_coupling,
)
from .local_git import analyze_local_repo, get_staged_files
from .models import (
    AgreementStatus,
    CapabilityLevel,
    CoverageEnvelope,
    EngineeringFinding,
    EvidenceReference,
    FileBucket,
    HealthScoreBreakdown,
    NormalizedAuthor,
    NormalizedChangeRequest,
    NormalizedCommit,
    NormalizedFileChange,
    NormalizedReviewEvent,
    NormalizedVerificationRun,
    PillarScore,
    ProfileMode,
    ProvenanceKind,
    RepoRule,
    RiskGateResult,
    RiskLevel,
    SeverityLevel,
    TemporalCouplingPair,
    WorkingAgreementResult,
)
from .ownership import compute_ownership_metrics
from .release_readiness import (
    diff_exported_symbols,
    evaluate_release_readiness,
    extract_exported_symbols,
    run_local_release_check,
)
from .risk_gate import (
    evaluate_change_risk,
    glob_matches_path,
    load_local_repo_config,
    load_local_repo_rules,
    parse_repo_config,
)
from .sarif import build_sarif_report
from .scoring import (
    build_deterministic_recommendations,
    calibrate_confidence,
    compute_unified_health_score,
    evaluate_working_agreements,
    health_label_for_score,
)

__all__ = [
    "AgreementStatus",
    "CapabilityLevel",
    "CodeownerRule",
    "CoverageEnvelope",
    "EngineeringFinding",
    "EvidenceReference",
    "FileBucket",
    "HealthScoreBreakdown",
    "MAX_COVERAGE_PAYLOAD_BYTES",
    "NormalizedAuthor",
    "NormalizedChangeRequest",
    "NormalizedCommit",
    "NormalizedFileChange",
    "NormalizedReviewEvent",
    "NormalizedVerificationRun",
    "PillarScore",
    "ProfileMode",
    "ProvenanceKind",
    "RepoRule",
    "RiskGateResult",
    "RiskLevel",
    "SeverityLevel",
    "TemporalCouplingPair",
    "WorkingAgreementResult",
    "analyze_local_diff_maintainability",
    "analyze_local_repo",
    "build_churn_findings",
    "build_deterministic_recommendations",
    "build_monorepo_package_graph",
    "build_sarif_report",
    "calibrate_confidence",
    "classify_author",
    "classify_file_bucket",
    "compute_14d_rework_rate",
    "compute_ai_durability_scorecard",
    "compute_dora_metrics",
    "compute_ownership_metrics",
    "compute_temporal_coupling",
    "compute_uncovered_hotspots",
    "compute_unified_health_score",
    "detect_codeowners_drift",
    "detect_god_modules",
    "detect_import_cycles",
    "detect_profile_mode",
    "diff_exported_symbols",
    "diff_new_cycles",
    "evaluate_agent_readiness",
    "evaluate_change_risk",
    "evaluate_release_readiness",
    "evaluate_working_agreements",
    "extract_coauthors",
    "extract_exported_symbols",
    "get_staged_files",
    "glob_matches_path",
    "health_label_for_score",
    "load_local_repo_config",
    "load_local_repo_rules",
    "new_import_cycles",
    "parse_codeowners",
    "parse_coverage_summary",
    "parse_repo_config",
    "rank_pr_triage_inbox",
    "render_architecture_mermaid",
    "request_github_oidc_token",
    "resolve_codeowners_for_path",
    "run_local_release_check",
    "upload_coverage_summary",
]
