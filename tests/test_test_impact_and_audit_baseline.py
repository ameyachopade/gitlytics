# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for local test-impact mapping, test-deletion guard, audit baseline/workspace, and SARIF links."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Dev",
        "GIT_AUTHOR_EMAIL": "dev@example.org",
        "GIT_COMMITTER_NAME": "Dev",
        "GIT_COMMITTER_EMAIL": "dev@example.org",
    }
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Dev")
    _git(repo_dir, "config", "user.email", "dev@example.org")


def _commit_all(repo_dir: Path, message: str) -> None:
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", message)


def test_test_impact_direct_imports_cochange_and_naming(tmp_path: Path):
    from gitlytics.intelligence.test_impact import compute_test_impact, is_test_file

    assert is_test_file("tests/test_billing.py") is True
    assert is_test_file("src/billing.test.ts") is True
    assert is_test_file("src/billing.spec.tsx") is True
    assert is_test_file("pkg/billing_test.go") is True
    assert is_test_file("crates/core/billing_test.rs") is True
    assert is_test_file("src/billing.py") is False

    repo = tmp_path / "svc"
    _init_repo(repo)
    (repo / "src").mkdir()
    (repo / "tests").mkdir()

    # Python module + direct importer + naming match + co-changed unrelated test
    (repo / "src" / "billing.py").write_text("def charge(x):\n    return x\n", encoding="utf-8")
    (repo / "tests" / "test_billing_flow.py").write_text(
        "from src.billing import charge\n\ndef test_charge():\n    assert charge(1) == 1\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "def test_stub():\n    assert True\n", encoding="utf-8"
    )
    (repo / "tests" / "test_ledger_sync.py").write_text(
        "def test_sync():\n    assert True\n", encoding="utf-8"
    )
    # JS/TS module + direct importer
    (repo / "src" / "router.ts").write_text("export const route = '/';\n", encoding="utf-8")
    (repo / "src" / "router.test.ts").write_text(
        "import { route } from './router';\nconsole.log(route);\n", encoding="utf-8"
    )
    _commit_all(repo, "initial")

    # Add a co-change commit touching billing.py and test_ledger_sync.py together
    (repo / "src" / "billing.py").write_text("def charge(x):\n    return x * 2\n", encoding="utf-8")
    (repo / "tests" / "test_ledger_sync.py").write_text(
        "def test_sync():\n    assert 1 == 1\n", encoding="utf-8"
    )
    _commit_all(repo, "update billing and sync test")

    result = compute_test_impact(repo, files=["src/billing.py", "src/router.ts"])
    assert result["repo_name"] == "svc"
    assert result["target_files"] == ["src/billing.py", "src/router.ts"]
    assert result["impacted_count"] == len(result["impacted_tests"])
    assert result["test_deletion_guard"]["triggered"] is False

    by_path = {item["path"]: item for item in result["impacted_tests"]}

    assert "tests/test_billing_flow.py" in by_path
    assert "direct_import" in by_path["tests/test_billing_flow.py"]["reasons"]
    assert by_path["tests/test_billing_flow.py"]["confidence"] == "high"

    assert "src/router.test.ts" in by_path
    assert "direct_import" in by_path["src/router.test.ts"]["reasons"]
    assert by_path["src/router.test.ts"]["confidence"] == "high"

    assert "tests/test_billing.py" in by_path
    assert "naming_match" in by_path["tests/test_billing.py"]["reasons"]

    assert "tests/test_ledger_sync.py" in by_path
    assert "temporal_cochange" in by_path["tests/test_ledger_sync.py"]["reasons"]
    assert by_path["tests/test_ledger_sync.py"]["cochange_ratio"] > 0

    assert any("pytest" in cmd for cmd in result["suggested_commands"])


def test_test_deletion_and_shrink_guard_and_path_validation(tmp_path: Path):
    from gitlytics.intelligence.test_impact import compute_test_impact

    repo = tmp_path / "guard_repo"
    _init_repo(repo)
    (repo / "src").mkdir()
    (repo / "tests").mkdir()

    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tests" / "test_old.py").write_text("def test_old():\n    assert True\n", encoding="utf-8")
    many_tests = "\n".join(f"def test_{i}():\n    assert {i} == {i}" for i in range(12)) + "\n"
    (repo / "tests" / "test_shrink.py").write_text(many_tests, encoding="utf-8")
    _commit_all(repo, "init")

    # Stage deletion of test_old.py and shrink of test_shrink.py (>= 10 deleted lines)
    _git(repo, "rm", "tests/test_old.py")
    (repo / "tests" / "test_shrink.py").write_text("def test_0():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "tests/test_shrink.py")

    res = compute_test_impact(repo, staged=True)
    guard = res["test_deletion_guard"]
    assert guard["triggered"] is True
    assert "tests/test_old.py" in guard["deleted_tests"]
    assert any(
        s["path"] == "tests/test_shrink.py" and s["deleted"] >= 10 and s["deleted"] > s["added"]
        for s in guard["shrunk_tests"]
    )
    assert guard["warning"]

    # Reject path traversal and leading flag injection
    with pytest.raises(ValueError):
        compute_test_impact(repo, files=["../outside.py"])
    with pytest.raises(ValueError):
        compute_test_impact(repo, files=["-flag"])
    with pytest.raises(ValueError):
        compute_test_impact(tmp_path / "missing_repo")


def test_compare_audit_baseline_and_workspace_audit(tmp_path: Path):
    from gitlytics.cli.audit import compare_audit_baseline, run_workspace_audit

    baseline_path = tmp_path / "baseline.json"
    baseline_data = {
        "summary": {"agent_readiness_score": 80},
        "agent_readiness": {"score": 80},
        "codeowners_drift": {"unowned_hotspots": [{"file": "src/old.py"}]},
        "god_modules": [{"file": "src/old_god.py"}],
        "monorepo_package_graph": {"cycles": []},
    }
    baseline_path.write_text(json.dumps(baseline_data), encoding="utf-8")

    regressed_audit = {
        "summary": {"agent_readiness_score": 65},
        "agent_readiness": {"score": 65},
        "codeowners_drift": {"unowned_hotspots": [{"file": "src/new_hot.py"}]},
        "god_modules": [{"file": "src/new_god.py"}],
        "monorepo_package_graph": {"cycles": [["pkg-a", "pkg-b", "pkg-a"]]},
    }
    delta = compare_audit_baseline(regressed_audit, baseline_path)
    assert delta["readiness_score_delta"] == -15
    assert delta["new_unowned_hotspots"] == ["src/new_hot.py"]
    assert delta["resolved_unowned_hotspots"] == ["src/old.py"]
    assert delta["new_god_modules"] == ["src/new_god.py"]
    assert delta["resolved_god_modules"] == ["src/old_god.py"]
    assert len(delta["new_package_cycles"]) == 1
    assert delta["regressed"] is True

    improved_audit = {
        "summary": {"agent_readiness_score": 90},
        "agent_readiness": {"score": 90},
        "codeowners_drift": {"unowned_hotspots": []},
        "god_modules": [],
        "monorepo_package_graph": {"cycles": []},
    }
    delta_ok = compare_audit_baseline(improved_audit, baseline_path)
    assert delta_ok["readiness_score_delta"] == 10
    assert delta_ok["regressed"] is False

    # Missing baseline rejected cleanly
    with pytest.raises(ValueError):
        compare_audit_baseline(improved_audit, tmp_path / "does_not_exist.json")

    # Workspace audit discovers 2 direct child Git repos
    ws = tmp_path / "workspace"
    for name in ("repo_alpha", "repo_beta"):
        r = ws / name
        _init_repo(r)
        (r / "app.py").write_text("print('hi')\n", encoding="utf-8")
        _commit_all(r, "init")
    (ws / "node_modules" / "ignored_pkg").mkdir(parents=True)

    ws_report = run_workspace_audit(ws, days=30, max_repos=10)
    assert ws_report["repos_audited"] == 2
    assert ws_report["avg_readiness_score"] is not None
    assert {r["repo_name"] for r in ws_report["repos"]} == {"repo_alpha", "repo_beta"}


def test_sarif_related_locations_fingerprints_and_uri_sanitization():
    from gitlytics.intelligence.sarif import build_sarif_report

    report = build_sarif_report(
        {
            "target_files": ["a.py"],
            "missing_cochange_files": [
                {"file": "partner.py", "coupled_with": "edit.py", "coupling_ratio": 0.85}
            ],
            "new_cycles": [["a.py", "b.py", "c.py", "a.py"]],
            "hotspot_matches": [
                {"file": "https://evil.example/x.py", "touches": 5},
                {"file": "javascript:alert(1)", "touches": 5},
                {"file": "../escape.py", "touches": 5},
            ],
        },
        tool_version="0.14.0",
    )
    results = report["runs"][0]["results"]
    uris = [r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in results]
    assert "edit.py" in uris
    assert "a.py" in uris
    assert len(results) == 2

    for r in results:
        assert "partialFingerprints" in r
        fp = r["partialFingerprints"]["primaryLocationLineHash"]
        assert isinstance(fp, str) and len(fp) == 32

    coupling = next(r for r in results if r["ruleId"] == "gitlytics/coupling")
    assert len(coupling["relatedLocations"]) == 1
    assert coupling["relatedLocations"][0]["id"] == 1
    assert coupling["relatedLocations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "partner.py"

    cycle = next(r for r in results if r["ruleId"] == "gitlytics/cycle")
    related_ids = [loc["id"] for loc in cycle["relatedLocations"]]
    related_uris = [loc["physicalLocation"]["artifactLocation"]["uri"] for loc in cycle["relatedLocations"]]
    assert related_ids == [1, 2]
    assert related_uris == ["b.py", "c.py"]
