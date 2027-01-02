# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for release readiness evidence completeness and offline guarantees."""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

from gitlytics.intelligence.release_readiness import (
    evaluate_release_readiness,
    run_local_release_check,
)


def _git(cwd: Path, *args: str, data: str | None = None) -> str:
    return (
        subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            input=data.encode("utf-8") if data is not None else None,
            capture_output=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _commit(cwd: Path, message: str, parent: str | None = None) -> str:
    _git(cwd, "add", "-A")
    tree = _git(cwd, "write-tree")
    parents = f"parent {parent}\n" if parent else ""
    who = "Maintainer <dev@example.org> 1700000000 +0000\n"
    raw = f"tree {tree}\n{parents}author {who}committer {who}\n{message}\n"
    sha = _git(cwd, "hash-object", "-w", "-t", "commit", "--stdin", data=raw)
    _git(cwd, "update-ref", "HEAD", sha)
    return sha


def test_missing_required_evidence_cannot_be_verified_ready():
    result = evaluate_release_readiness(
        head_ci_status="unknown",
        open_critical_cves=None,
        unreviewed_hotspot_prs=None,
        breaking_symbols=[],
        breaking_symbols_checked=False,
    )

    assert result["verdict"] != "ready"
    assert result["score"] < 80
    assert "evidence" in result
    assert result["evidence"]["state"] != "verified"
    assert result["evidence"]["verified_ready"] is False
    assert set(result["missing_sources"]) >= {
        "head_ci",
        "critical_cves",
        "breaking_symbols",
        "unreviewed_hotspots",
    }

    checks_by_id = {c["id"]: c for c in result["checks"]}
    assert checks_by_id["head_ci"]["status"] == "unknown"
    assert checks_by_id["critical_cves"]["status"] == "unknown"
    assert checks_by_id["breaking_symbols"]["status"] == "unknown"
    assert checks_by_id["unreviewed_hotspots"]["status"] == "unknown"


def test_complete_evidence_remains_verified_ready_and_preserves_scalar_fields():
    result = evaluate_release_readiness(
        head_ci_status="passing",
        open_critical_cves=0,
        unreviewed_hotspot_prs=0,
        breaking_symbols=[],
        immutable_releases_enabled=True,
        slsa_attestation_present=True,
        flaky_ci_pct=1.0,
        commits_since_tag=[{"sha": "abc1234", "subject": "feat: add provenance"}],
        requested_window="v1.0.0..HEAD",
        actual_window="v1.0.0..HEAD",
    )

    assert result["verdict"] == "ready"
    assert result["score"] == 100
    assert result["missing_sources"] == []
    assert result["evidence"]["state"] == "verified"
    assert result["evidence"]["verified_ready"] is True
    assert result["requested_window"] == "v1.0.0..HEAD"
    assert result["actual_window"] == "v1.0.0..HEAD"


def test_window_mismatch_prevents_verified_ready():
    result = evaluate_release_readiness(
        head_ci_status="passing",
        open_critical_cves=0,
        unreviewed_hotspot_prs=0,
        breaking_symbols=[],
        immutable_releases_enabled=True,
        slsa_attestation_present=True,
        requested_window="v2.0.0..HEAD",
        actual_window="v1.0.0..HEAD",
    )

    assert result["verdict"] != "ready"
    assert result["evidence"]["window_mismatch"] is True
    assert result["evidence"]["state"] == "stale"
    assert result["evidence"]["verified_ready"] is False

    missing_explicit = evaluate_release_readiness(
        head_ci_status="unknown",
        open_critical_cves=None,
        unreviewed_hotspot_prs=None,
        breaking_symbols=[],
        breaking_symbols_checked=False,
        requested_window="v2.0.0..HEAD",
        actual_window="history..HEAD",
    )
    assert missing_explicit["evidence"]["window_mismatch"] is True
    assert missing_explicit["evidence"]["state"] == "stale"
    assert missing_explicit["verdict"] != "ready"


def test_local_release_check_is_never_verified_ready_without_ci_or_cve_and_uses_no_network(
    tmp_path, monkeypatch
):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(
        "def stable(x: int) -> int:\n    return x\n",
        encoding="utf-8",
    )
    base_sha = _commit(tmp_path, "feat: initial release")
    _git(tmp_path, "tag", "v1.0.0", base_sha)

    (tmp_path / "pkg" / "mod.py").write_text(
        "def stable(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    _commit(tmp_path, "fix: increment output", parent=base_sha)

    def _forbid_network(*_args, **_kwargs):
        raise AssertionError("Offline release check must never open network sockets")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    result = run_local_release_check(tmp_path)

    assert result["verdict"] != "ready"
    assert result["evidence"]["window_mismatch"] is False
    assert result["evidence"]["state"] in ("partial", "unavailable")
    assert result["evidence"]["state"] != "stale"
    assert result["evidence"]["state"] != "verified"
    assert result["evidence"]["verified_ready"] is False
    assert "head_ci" in result["missing_sources"]
    assert "critical_cves" in result["missing_sources"]
    assert "unreviewed_hotspots" in result["missing_sources"]
    assert result["requested_window"]
    assert result["actual_window"]
    assert result["head_sha"]
    assert result["commit_count"] == 1
    assert result["breaking_symbol_count"] == 0

    # Explicit --since-tag matching resolved tag must also avoid false window_mismatch / stale.
    explicit = run_local_release_check(tmp_path, since_tag="v1.0.0")
    assert explicit["verdict"] != "ready"
    assert explicit["requested_window"] == "v1.0.0..HEAD"
    assert explicit["actual_window"] == "v1.0.0..HEAD"
    assert explicit["evidence"]["window_mismatch"] is False
    assert explicit["evidence"]["state"] == "partial"
    assert explicit["evidence"]["verified_ready"] is False


def test_local_release_check_without_baseline_tag_marks_missing_baseline(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _commit(tmp_path, "feat: untagged repo")

    result = run_local_release_check(tmp_path)

    assert result["verdict"] != "ready"
    assert result["evidence"]["state"] != "verified"
    assert result["evidence"]["state"] != "stale"
    assert result["evidence"]["window_mismatch"] is False
    assert "baseline_tag" in result["missing_sources"]
    assert "breaking_symbols" in result["missing_sources"]
