# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Contract tests for intelligence data models and multi-forge provider seams."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest.mock import patch

import pytest


def test_repo_target_supports_nested_groups_and_standard_paths():
    from gitlytics.providers.base import RepoTarget

    nested = RepoTarget(
        provider="gitlab",
        canonical_path="org/sub/team/repo",
        host="gitlab.com",
        external_id="42",
    )
    assert nested.provider == "gitlab"
    assert nested.namespace == "org/sub/team"
    assert nested.name == "repo"
    assert nested.host == "gitlab.com"
    assert nested.external_id == "42"
    assert nested.to_dict()["canonical_path"] == "org/sub/team/repo"

    standard = RepoTarget.parse("ameyachopade/gitlytics")
    assert standard.provider == "github"
    assert standard.namespace == "ameyachopade"
    assert standard.name == "gitlytics"
    assert standard.host == "github.com"

    with pytest.raises(ValueError):
        RepoTarget(provider="github", canonical_path="noslash", host="github.com")
    with pytest.raises(ValueError):
        RepoTarget(provider="github", canonical_path="owner/../secret", host="github.com")


def test_forge_capabilities_exposes_tristate_fields_and_caveats():
    from gitlytics.providers.base import ForgeCapabilities

    caps = ForgeCapabilities(
        views="full",
        clones="partial",
        referrers="unavailable",
        reviews="full",
        ci="full",
        caveats=("Rolling 14-day traffic window",),
    )
    assert caps.views == "full"
    assert caps.clones == "partial"
    assert caps.referrers == "unavailable"
    assert caps.reviews == "full"
    assert caps.ci == "full"
    assert caps.caveats == ("Rolling 14-day traffic window",)
    serialized = caps.to_dict()
    assert serialized["referrers"] == "unavailable"
    assert serialized["caveats"] == ["Rolling 14-day traffic window"]


def test_intelligence_models_exist_and_serialize_to_json():
    from gitlytics.intelligence.models import (
        CoverageEnvelope,
        EngineeringFinding,
        EvidenceReference,
        HealthScoreBreakdown,
        NormalizedAuthor,
        NormalizedChangeRequest,
        NormalizedCommit,
        NormalizedFileChange,
        NormalizedReviewEvent,
        NormalizedVerificationRun,
        PillarScore,
        RepoRule,
        RiskGateResult,
        TemporalCouplingPair,
        WorkingAgreementResult,
    )

    author = NormalizedAuthor(login="ameyachopade", name="Ameya", is_bot=False)
    change = NormalizedFileChange(
        path="src/gitlytics/cli/commands.py",
        additions=10,
        deletions=2,
        changes=12,
        bucket="source_code",
    )
    commit = NormalizedCommit(
        sha="a" * 40,
        author=author,
        committed_at="2026-12-01T10:00:00Z",
        subject="Add risk check",
        files=(change,),
    )
    cr = NormalizedChangeRequest(
        number=12,
        title="Improve scoring",
        author=author,
        state="merged",
        created_at="2026-12-01T09:00:00Z",
        merged_at="2026-12-01T11:00:00Z",
    )
    review = NormalizedReviewEvent(
        change_request_number=12,
        reviewer=author,
        state="APPROVED",
        submitted_at="2026-12-01T10:30:00Z",
    )
    run = NormalizedVerificationRun(
        run_id="99",
        name="pytest",
        status="completed",
        conclusion="success",
        head_sha="a" * 40,
    )
    evidence = EvidenceReference(
        kind="commit",
        label="a" * 7,
        ref="a" * 40,
        url="https://github.com/ameyachopade/gitlytics/commit/" + "a" * 40,
    )
    coverage = CoverageEnvelope(window_days=90, sampled_items=40, enriched_ratio=0.75)
    finding = EngineeringFinding(
        id="hotspot:src/gitlytics/cli/commands.py",
        kind="churn_hotspot",
        severity="medium",
        title="High churn in commands.py",
        summary="Touched frequently",
        confidence=0.82,
        file="src/gitlytics/cli/commands.py",
        file_bucket="source_code",
        evidence=(evidence,),
    )
    pillar = PillarScore(
        key="ci",
        label="CI Reliability",
        weight=0.30,
        score=95.0,
        weighted_points=28.5,
    )
    breakdown = HealthScoreBreakdown(
        score=88,
        label="Excellent",
        profile_mode="solo_oss",
        pillars=(pillar,),
        observed_pillar_count=4,
    )
    pair = TemporalCouplingPair(
        file_a="src/a.py",
        file_b="src/b.py",
        shared_commits=5,
        commits_a=6,
        commits_b=5,
        coupling_ratio=0.833,
    )
    agreement = WorkingAgreementResult(
        metric_key="ci_pass_rate_pct",
        label="CI pass rate >= 90%",
        operator=">=",
        target_value=90.0,
        actual_value=96.0,
        status="met",
        profile_mode="solo_oss",
    )
    rule = RepoRule(
        id="auth-guard",
        pattern="src/auth/**",
        severity="high",
        message="Require auth tests",
    )
    gate = RiskGateResult(
        risk_level="medium",
        target_files=("src/a.py",),
    )

    for obj in (
        author,
        change,
        commit,
        cr,
        review,
        run,
        evidence,
        coverage,
        finding,
        pillar,
        breakdown,
        pair,
        agreement,
        rule,
        gate,
    ):
        payload = obj.to_dict()
        assert isinstance(payload, dict)
        # Ensure clean JSON serialization with zero non-serializable types.
        json.dumps(payload)


def test_github_local_provider_conforms_to_protocol_and_delegates_to_core():
    from gitlytics.providers.base import ForgeProvider, RepoTarget
    from gitlytics.providers.github import GitHubLocalProvider

    provider = GitHubLocalProvider()
    assert isinstance(provider, ForgeProvider)
    assert provider.provider_name == "github"
    assert provider.capabilities.views == "full"
    assert provider.capabilities.clones == "full"
    assert provider.capabilities.referrers == "full"
    assert provider.capabilities.reviews == "full"
    assert provider.capabilities.ci == "full"
    assert len(provider.capabilities.caveats) >= 1

    target = RepoTarget.parse("ameyachopade/gitlytics")

    with patch("gitlytics.core.users.validate_token", return_value=(True, "ameyachopade")) as m_val:
        assert provider.validate_token("tok") == (True, "ameyachopade")
        m_val.assert_called_once_with("tok")

    with patch("gitlytics.core.repos.get_all_repos", return_value=[{"full_name": "ameyachopade/gitlytics"}]) as m_list:
        assert provider.list_repositories("tok") == [{"full_name": "ameyachopade/gitlytics"}]
        m_list.assert_called_once_with("tok")

    with patch("gitlytics.core.repos.get_single_repo", return_value={"full_name": "ameyachopade/gitlytics"}) as m_repo:
        assert provider.get_repository("tok", target) == {"full_name": "ameyachopade/gitlytics"}
        m_repo.assert_called_once_with("tok", "ameyachopade/gitlytics")

    with patch("gitlytics.core.traffic.get_repo_traffic", return_value={"views": {"count": 10}}) as m_traffic:
        assert provider.fetch_traffic("tok", target) == {"views": {"count": 10}}
        m_traffic.assert_called_once_with("tok", "ameyachopade/gitlytics", metrics=None)

    with patch("gitlytics.core.stars.fetch_star_history", return_value=[{"date": "2026-12-01", "total": 5}]) as m_stars:
        assert provider.fetch_star_history(target, token="tok") == [{"date": "2026-12-01", "total": 5}]
        m_stars.assert_called_once_with("ameyachopade", "gitlytics", token="tok")

    with patch("gitlytics.core.users.get_public_user", return_value={"login": "ameyachopade"}) as m_pub:
        assert provider.fetch_public_profile("ameyachopade") == {"login": "ameyachopade"}
        m_pub.assert_called_once_with("ameyachopade", token=None)

    # Nested group paths are rejected cleanly by GitHub adapter (2-segment forge).
    nested = RepoTarget(provider="gitlab", canonical_path="org/sub/repo", host="gitlab.com")
    with pytest.raises(ValueError, match="GitHub repositories"):
        provider.get_repository("tok", nested)


def test_core_intelligence_backwards_compatibility_and_no_raw_requests_or_pandas():
    from gitlytics.core import RepoTarget, build_churn_findings as core_build_churn
    from gitlytics.core.intelligence import build_churn_findings
    from gitlytics.intelligence.models import EngineeringFinding, HealthScoreBreakdown

    assert core_build_churn is build_churn_findings
    assert RepoTarget is not None
    assert EngineeringFinding is not None
    assert HealthScoreBreakdown is not None

    # Verify zero raw requests.get() and zero eager pandas imports in intelligence/ and providers/.
    pkg_root = Path(__file__).resolve().parents[1] / "src" / "gitlytics"
    for folder in ("intelligence", "providers"):
        for py_file in (pkg_root / folder).rglob("*.py"):
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name != "pandas", f"Eager pandas import in {py_file}"
                elif isinstance(node, ast.ImportFrom):
                    assert node.module != "pandas", f"Eager pandas import in {py_file}"
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "requests"
                        and node.func.attr == "get"
                    ):
                        pytest.fail(f"Raw requests.get() call forbidden in {py_file}")
