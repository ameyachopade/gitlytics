# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Forge-agnostic deterministic intelligence data models.

All types use Python standard-library dataclasses and typing primitives so
CLI and local MCP startup stay fast with zero pandas or HTTP client overhead.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Literal

FileBucket = Literal[
    "source_code",
    "tests",
    "docs",
    "config_manifest",
    "generated_vendor",
]
ProfileMode = Literal["solo_oss", "team"]
CapabilityLevel = Literal["full", "partial", "unavailable"]
ProvenanceKind = Literal["measured", "ai_synthesis"]
SeverityLevel = Literal["critical", "high", "medium", "low", "info"]
RiskLevel = Literal["low", "medium", "high"]
AgreementStatus = Literal["met", "drifting", "insufficient_data"]


def _serialize_value(value: Any) -> Any:
    """Recursively convert dataclasses, tuples, and datetimes into JSON-safe types."""
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return value.to_dict()
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, (tuple, list)):
        return [_serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    return value


class _SerializableModel:
    """Mixin providing deterministic JSON-ready dict serialization."""

    def to_dict(self) -> dict[str, Any]:
        return {
            item.name: _serialize_value(getattr(self, item.name))
            for item in fields(self)
        }


@dataclass(frozen=True)
class NormalizedAuthor(_SerializableModel):
    """Normalized human, bot, or AI-assisted commit/review author identity."""

    login: str
    name: str = ""
    email: str = ""
    is_bot: bool = False
    ai_assisted: bool = False
    ai_tools: tuple[str, ...] = ()
    coauthors: tuple[str, ...] = ()


@dataclass(frozen=True)
class NormalizedFileChange(_SerializableModel):
    """Normalized file diff metadata inside a single commit."""

    path: str
    additions: int | None = None
    deletions: int | None = None
    changes: int | None = None
    status: str = "modified"
    previous_path: str | None = None
    bucket: FileBucket = "source_code"


@dataclass(frozen=True)
class NormalizedCommit(_SerializableModel):
    """Forge-neutral commit representation for behavioral analysis."""

    sha: str
    author: NormalizedAuthor
    committed_at: str
    subject: str = ""
    message: str = ""
    files: tuple[NormalizedFileChange, ...] = ()
    is_merge: bool = False
    url: str = ""


@dataclass(frozen=True)
class NormalizedChangeRequest(_SerializableModel):
    """Forge-neutral pull request or merge request record."""

    number: int
    title: str
    author: NormalizedAuthor
    state: str
    created_at: str
    merged_at: str | None = None
    closed_at: str | None = None
    first_commit_at: str | None = None
    first_review_at: str | None = None
    approved_at: str | None = None
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0
    labels: tuple[str, ...] = ()
    is_draft: bool = False
    url: str = ""


@dataclass(frozen=True)
class NormalizedReviewEvent(_SerializableModel):
    """Forge-neutral code review event attached to a change request."""

    change_request_number: int
    reviewer: NormalizedAuthor
    state: str
    submitted_at: str
    url: str = ""


@dataclass(frozen=True)
class NormalizedVerificationRun(_SerializableModel):
    """Forge-neutral CI workflow or pipeline execution record."""

    run_id: str
    name: str
    status: str
    conclusion: str | None = None
    head_sha: str = ""
    branch: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: float | None = None
    url: str = ""


@dataclass(frozen=True)
class EvidenceReference(_SerializableModel):
    """Verifiable proof pointer linking a finding to a commit, file, PR, or run."""

    kind: str
    label: str
    ref: str
    url: str = ""
    detail: str = ""


@dataclass(frozen=True)
class CoverageEnvelope(_SerializableModel):
    """Hoisted sampling and provenance metadata shared across findings."""

    window_days: int
    sampled_items: int
    total_estimated: int | None = None
    enriched_ratio: float = 1.0
    truncated: bool = False
    bots_excluded: int = 0
    source_limits: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ()


@dataclass(frozen=True)
class EngineeringFinding(_SerializableModel):
    """Evidence-backed engineering signal with calibrated confidence."""

    id: str
    kind: str
    severity: SeverityLevel
    title: str
    summary: str
    confidence: float
    provenance: ProvenanceKind = "measured"
    why_it_matters: str = ""
    how_to_fix: str = ""
    agent_prompt: str = ""
    file: str | None = None
    file_bucket: FileBucket | None = None
    evidence: tuple[EvidenceReference, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PillarScore(_SerializableModel):
    """Single scored pillar inside the unified 4-pillar health breakdown."""

    key: str
    label: str
    weight: float
    score: float | None
    weighted_points: float | None
    observed: bool = True
    informational: bool = False
    detail: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HealthScoreBreakdown(_SerializableModel):
    """Transparent 0-100 health score with full per-pillar math and badges."""

    score: int | None
    label: str
    profile_mode: ProfileMode
    pillars: tuple[PillarScore, ...] = ()
    informational_badges: tuple[dict[str, Any], ...] = ()
    observed_pillar_count: int = 0
    minimum_required_pillars: int = 2
    observed_weight: float = 0.0
    provenance: ProvenanceKind = "measured"


@dataclass(frozen=True)
class TemporalCouplingPair(_SerializableModel):
    """Pair of files that repeatedly change together in the same commits."""

    file_a: str
    file_b: str
    shared_commits: int
    commits_a: int
    commits_b: int
    coupling_ratio: float
    bucket_a: FileBucket = "source_code"
    bucket_b: FileBucket = "source_code"


@dataclass(frozen=True)
class WorkingAgreementResult(_SerializableModel):
    """Evaluation outcome for a preset or custom engineering working agreement."""

    metric_key: str
    label: str
    operator: str
    target_value: float
    actual_value: float | None
    status: AgreementStatus
    profile_mode: ProfileMode
    unit: str = ""
    detail: str = ""
    streak_weeks: int = 0


@dataclass(frozen=True)
class RepoRule(_SerializableModel):
    """Path-scoped engineering rule loaded from .gitlytics.yml or workspace config."""

    id: str
    pattern: str
    severity: SeverityLevel = "medium"
    message: str = ""
    title: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class RiskGateResult(_SerializableModel):
    """Compact pre-edit / pre-commit behavioral risk assessment."""

    risk_level: RiskLevel
    target_files: tuple[str, ...] = ()
    file_profiles: tuple[dict[str, Any], ...] = ()
    hotspot_matches: tuple[dict[str, Any], ...] = ()
    missing_cochange_files: tuple[dict[str, Any], ...] = ()
    matched_rules: tuple[dict[str, Any], ...] = ()
    suggested_reviewers: tuple[dict[str, Any], ...] = ()
    guardrail_checks: tuple[str, ...] = ()
    new_cycles: tuple[tuple[str, ...], ...] = ()
    ci_head_status: str | None = None
    confidence: float = 0.85
    coverage: dict[str, Any] | None = None

    def to_concise_dict(self) -> dict[str, Any]:
        """Return a token-budgeted (~300-token) projection for CLI and MCP agents."""
        return {
            "risk_level": self.risk_level,
            "target_files": list(self.target_files[:15]),
            "file_profiles": [
                {
                    "file": fp.get("file"),
                    "bucket": fp.get("file_bucket"),
                    "hotspot_rank": fp.get("hotspot_rank"),
                    "touches": fp.get("touches", 0),
                    "rework_14d_pct": fp.get("rework_14d_pct", 0.0),
                    "primary_author": fp.get("primary_author"),
                }
                for fp in self.file_profiles[:10]
            ],
            "missing_cochange_files": [
                {
                    "file": m.get("file"),
                    "coupled_with": m.get("coupled_with"),
                    "coupling_ratio": m.get("coupling_ratio"),
                    "shared_commits": m.get("shared_commits"),
                }
                for m in self.missing_cochange_files[:6]
            ],
            "matched_rules": [
                {
                    "id": r.get("id"),
                    "severity": r.get("severity"),
                    "pattern": r.get("pattern"),
                    "message": r.get("message"),
                }
                for r in self.matched_rules[:6]
            ],
            "suggested_reviewers": [
                {
                    "author": rev.get("author"),
                    "reason": rev.get("reason"),
                }
                for rev in self.suggested_reviewers[:3]
            ],
            "guardrail_checks": list(self.guardrail_checks[:6]),
            "new_cycles": [list(c) for c in self.new_cycles[:5]],
            "ci_head_status": self.ci_head_status,
            "confidence": self.confidence,
        }


__all__ = [
    "AgreementStatus",
    "CapabilityLevel",
    "CoverageEnvelope",
    "EngineeringFinding",
    "EvidenceReference",
    "FileBucket",
    "HealthScoreBreakdown",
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
]
