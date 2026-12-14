# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for AI durability scorecard, compact coverage parser, and OIDC upload."""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gitlytics.intelligence import (
    MAX_COVERAGE_PAYLOAD_BYTES,
    compute_ai_durability_scorecard,
    compute_uncovered_hotspots,
    parse_coverage_summary,
)
from gitlytics.intelligence.coverage import request_github_oidc_token, upload_coverage_summary

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "gate" / "run_gate.py"


def _make_pr(
    number: int,
    author: str,
    created_at: str,
    merged_at: str,
    files: list[str],
    *,
    body: str = "",
    ci_first_pass: bool = True,
    merge_commit_sha: str = "",
    state: str = "merged",
) -> dict:
    return {
        "number": number,
        "author": author,
        "created_at": created_at,
        "merged_at": merged_at,
        "state": state,
        "files": files,
        "body": body,
        "ci_first_pass": ci_first_pass,
        "merge_commit_sha": merge_commit_sha or f"sha-pr-{number}",
    }


def test_ai_durability_splits_cohorts_excludes_dependency_bots_and_computes_deltas():
    prs = [
        # 3 AI-assisted PRs (co-author trailers + AI bot author)
        _make_pr(
            1,
            "alice",
            "2026-01-01T00:00:00Z",
            "2026-01-01T04:00:00Z",
            ["src/auth/login.py"],
            body="Add session guard\n\nCo-authored-by: Claude <noreply@anthropic.com>",
            ci_first_pass=False,
        ),
        _make_pr(
            2,
            "copilot-swe-agent[bot]",
            "2026-01-02T00:00:00Z",
            "2026-01-02T06:00:00Z",
            ["src/auth/tokens.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            3,
            "bob",
            "2026-01-03T00:00:00Z",
            "2026-01-03T02:00:00Z",
            ["src/billing/charge.py"],
            body="Co-authored-by: Cursor <cursor@cursor.sh>",
            ci_first_pass=True,
        ),
        # 3 human-only PRs
        _make_pr(
            4,
            "carol",
            "2026-01-01T00:00:00Z",
            "2026-01-01T10:00:00Z",
            ["src/core/db.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            5,
            "dave",
            "2026-01-02T00:00:00Z",
            "2026-01-02T12:00:00Z",
            ["src/core/cache.py"],
            ci_first_pass=True,
        ),
        _make_pr(
            6,
            "erin",
            "2026-01-03T00:00:00Z",
            "2026-01-03T08:00:00Z",
            ["src/core/router.py"],
            ci_first_pass=True,
        ),
        # Dependency bots (even mentioning AI SDK in PR body) must be excluded
        _make_pr(
            7,
            "dependabot[bot]",
            "2026-01-04T00:00:00Z",
            "2026-01-04T01:00:00Z",
            ["requirements.txt"],
            body="Bump anthropic-claude-sdk from 1.0 to 1.1",
        ),
        _make_pr(
            8,
            "renovate[bot]",
            "2026-01-04T00:00:00Z",
            "2026-01-04T01:00:00Z",
            ["package.json"],
            body="Co-authored-by: Claude <noreply@anthropic.com>",
        ),
        # Open unmerged PR must be excluded
        {
            "number": 9,
            "author": "alice",
            "state": "open",
            "merged_at": None,
            "created_at": "2026-01-05T00:00:00Z",
            "files": ["src/auth/login.py"],
        },
    ]

    commits = [
        # PR 1's own merge commit (same sha - must not count as rework)
        {
            "sha": "sha-pr-1",
            "date": "2026-01-01T04:00:00Z",
            "subject": "Merge PR 1",
            "files": [{"path": "src/auth/login.py", "changes": 20}],
        },
        # Follow-up rework within 14d for PR 1 and PR 2 (AI auth module)
        {
            "sha": "fix-1",
            "date": "2026-01-05T04:00:00Z",
            "subject": "fix: patch login edge case",
            "files": [{"path": "src/auth/login.py", "changes": 10}],
        },
        {
            "sha": "fix-2",
            "date": "2026-01-06T04:00:00Z",
            "subject": "fix: tighten token parser",
            "files": [{"path": "src/auth/tokens.py", "changes": 12}],
        },
        # Touch on PR 3's file AFTER 14 days (20 days later) - must NOT count as 14d rework
        {
            "sha": "later-3",
            "date": "2026-01-25T02:00:00Z",
            "subject": "feat: extend billing",
            "files": [{"path": "src/billing/charge.py", "changes": 15}],
        },
        # Touch on PR 4's file within 14d (1 of 3 human touches reworked)
        {
            "sha": "fix-4",
            "date": "2026-01-08T00:00:00Z",
            "subject": "fix: db pool retry",
            "files": [{"path": "src/core/db.py", "changes": 8}],
        },
    ]

    ast_by_file = {
        "src/auth/login.py": {"incoming_importers": 6},
        "src/auth/tokens.py": {"incoming_importers": 4},
        "src/billing/charge.py": {"incoming_importers": 2},
        "src/core/db.py": {"incoming_importers": 3},
        "src/core/cache.py": {"incoming_importers": 1},
        "src/core/router.py": {"incoming_importers": 2},
    }

    card = compute_ai_durability_scorecard(prs, commits, ast_by_file=ast_by_file, min_cohort_size=3)

    assert card["status"] == "ready"
    assert card["total_merged_prs"] == 6
    assert card["excluded_bot_pr_count"] == 2
    assert card["unmerged_pr_count"] == 1

    ai = card["ai_assisted"]
    human = card["human_only"]
    assert ai["pr_count"] == 3
    assert human["pr_count"] == 3
    assert ai["median_cycle_hours"] == 4.0
    assert human["median_cycle_hours"] == 10.0
    assert ai["rework_14d_pct"] == pytest.approx(66.7, abs=0.1)
    assert human["rework_14d_pct"] == pytest.approx(33.3, abs=0.1)
    assert ai["ci_first_pass_pct"] == pytest.approx(66.7, abs=0.1)
    assert human["ci_first_pass_pct"] == 100.0
    assert ai["avg_ast_blast_radius"] == 4.0
    assert human["avg_ast_blast_radius"] == 2.0

    assert card["delta"]["suppressed"] is False
    assert card["delta"]["median_cycle_hours"] == -6.0
    assert card["delta"]["rework_14d_pct"] == pytest.approx(33.4, abs=0.2)
    assert card["delta"]["avg_ast_blast_radius"] == 2.0

    assert card["rework_hotspots"][0]["module"] == "src/auth"
    assert card["rework_hotspots"][0]["ai_rework_touches"] == 2

    # Anti-surveillance invariant: never emit per-user rankings or login identifiers.
    serialized = json.dumps(card)
    for forbidden in ("alice", "bob", "carol", "dave", "erin", "leaderboard", "developers", "by_author"):
        assert forbidden not in serialized


def test_ai_durability_enforces_minimum_sample_hygiene():
    prs = [
        _make_pr(
            1,
            "alice",
            "2026-01-01T00:00:00Z",
            "2026-01-01T02:00:00Z",
            ["src/a.py"],
            body="Co-authored-by: Devin <devin@cognition.ai>",
        ),
        _make_pr(
            2,
            "bob",
            "2026-01-02T00:00:00Z",
            "2026-01-02T03:00:00Z",
            ["src/b.py"],
            body="Co-authored-by: Windsurf <noreply@codeium.com>",
        ),
        _make_pr(3, "carol", "2026-01-01T00:00:00Z", "2026-01-01T05:00:00Z", ["src/c.py"]),
        _make_pr(4, "dave", "2026-01-02T00:00:00Z", "2026-01-02T05:00:00Z", ["src/d.py"]),
        _make_pr(5, "erin", "2026-01-03T00:00:00Z", "2026-01-03T05:00:00Z", ["src/e.py"]),
    ]

    card = compute_ai_durability_scorecard(prs, [], min_cohort_size=3)

    assert card["status"] == "insufficient_sample"
    assert card["ai_assisted"]["pr_count"] == 2
    assert card["ai_assisted"]["rework_14d_pct"] is None
    assert card["ai_assisted"]["median_cycle_hours"] is None
    assert card["delta"]["suppressed"] is True
    assert card["delta"]["rework_14d_pct"] is None
    assert card["delta"]["median_cycle_hours"] is None
    assert card["rework_hotspots"] == []


def test_parse_lcov_and_cobertura_summaries_and_reject_unsafe_xml(tmp_path):
    lcov = tmp_path / "lcov.info"
    lcov.write_text(
        "\n".join(
            [
                f"SF:{(tmp_path / 'src' / 'app.py').as_posix()}",
                "DA:1,1",
                "DA:2,0",
                "DA:3,2",
                "DA:4,0",
                "end_of_record",
                "SF:src/utils.py",
                "LH:9",
                "LF:10",
                "end_of_record",
            ]
        ),
        encoding="utf-8",
    )
    parsed_lcov = parse_coverage_summary(lcov, repo_root=tmp_path)
    assert parsed_lcov["format"] == "lcov"
    assert parsed_lcov["total_lines_hit"] == 11
    assert parsed_lcov["total_lines_found"] == 14
    assert parsed_lcov["line_rate_pct"] == pytest.approx(78.57, abs=0.01)
    assert parsed_lcov["files"]["src/app.py"] == {"hit": 2, "found": 4, "line_rate_pct": 50.0}
    assert parsed_lcov["files"]["src/utils.py"] == {"hit": 9, "found": 10, "line_rate_pct": 90.0}

    cobertura = tmp_path / "coverage.xml"
    cobertura.write_text(
        """<?xml version="1.0" ?>
        <coverage line-rate="0.75">
          <packages>
            <package name="pkg">
              <classes>
                <class name="A" filename="src/core.py">
                  <lines>
                    <line number="1" hits="1"/>
                    <line number="2" hits="0"/>
                    <line number="3" hits="1"/>
                    <line number="4" hits="1"/>
                  </lines>
                </class>
              </classes>
            </package>
          </packages>
        </coverage>
        """,
        encoding="utf-8",
    )
    parsed_xml = parse_coverage_summary(cobertura)
    assert parsed_xml["format"] == "cobertura"
    assert parsed_xml["total_lines_hit"] == 3
    assert parsed_xml["total_lines_found"] == 4
    assert parsed_xml["line_rate_pct"] == 75.0
    assert parsed_xml["files"]["src/core.py"] == {"hit": 3, "found": 4, "line_rate_pct": 75.0}

    xxe_xml = tmp_path / "xxe.xml"
    xxe_xml.write_text(
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<coverage/>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="DOCTYPE|ENTITY"):
        parse_coverage_summary(xxe_xml)

    broken_xml = tmp_path / "broken.xml"
    broken_xml.write_text("<coverage><packages></coverage>", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed"):
        parse_coverage_summary(broken_xml)


def test_parse_coverage_prunes_deterministically_to_50kb_budget(tmp_path):
    records = []
    # Include one high-impact uncovered file that MUST survive pruning.
    records.append("SF:src/critical_uncovered_module.py\nLH:0\nLF:500\nend_of_record")
    for idx in range(1400):
        records.append(f"SF:packages/service_{idx:04d}/module_{idx:04d}.py\nLH:10\nLF:10\nend_of_record")

    big_lcov = tmp_path / "big_lcov.info"
    big_lcov.write_text("\n".join(records), encoding="utf-8")

    summary = parse_coverage_summary(big_lcov)
    serialized = json.dumps(summary, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert len(serialized) <= MAX_COVERAGE_PAYLOAD_BYTES
    assert summary["total_lines_found"] == 500 + 1400 * 10
    assert summary["total_lines_hit"] == 1400 * 10
    assert "src/critical_uncovered_module.py" in summary["files"]
    assert summary["pruned_file_count"] > 0


def test_compute_uncovered_hotspots_ranks_by_churn_fanin_and_coverage_gap():
    coverage_files = {
        "src/auth/core.py": {"hit": 20, "found": 100, "line_rate_pct": 20.0},
        "src/ui/button.py": {"hit": 10, "found": 100, "line_rate_pct": 10.0},
        "src/perfect.py": {"hit": 50, "found": 50, "line_rate_pct": 100.0},
    }
    hotspots = [
        {"file": "src/auth/core.py", "hotspot_score": 80.0},
        {"file": "src/ui/button.py", "hotspot_score": 40.0},
        {"file": "src/perfect.py", "hotspot_score": 95.0},
    ]
    ast_by_file = {
        "src/auth/core.py": {"incoming_importers": 9},
        "src/ui/button.py": {"incoming_importers": 0},
        "src/perfect.py": {"incoming_importers": 5},
    }

    ranked = compute_uncovered_hotspots(coverage_files, hotspots, ast_by_file, limit=10)
    assert [item["file"] for item in ranked] == ["src/auth/core.py", "src/ui/button.py"]
    # 80 * (1 + 9) * (1 - 0.2) = 640.0
    assert ranked[0]["uncovered_risk"] == 640.0
    # 40 * (1 + 0) * (1 - 0.1) = 36.0
    assert ranked[1]["uncovered_risk"] == 36.0


def test_cli_coverage_upload_uses_api_key_and_never_logs_tokens(tmp_path, monkeypatch, capsys):
    from gitlytics.cli.commands import main

    lcov = tmp_path / "lcov.info"
    lcov.write_text("SF:src/a.py\nLH:8\nLF:10\nend_of_record\n", encoding="utf-8")

    # Missing API key exits 1.
    monkeypatch.delenv("GITLYTICS_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["coverage", "upload", str(lcov), "--repo", "acme/demo"])
    assert exc.value.code == 1

    # Valid API key uploads without echoing the secret anywhere.
    secret = "glt_live_super_secret_token_999"
    monkeypatch.setenv("GITLYTICS_API_KEY", secret)
    captured = {}

    def fake_upload(summary, *, repo, bearer_token, sha=None, api_url="https://api.gitlytics.dev", timeout=15.0):
        captured["repo"] = repo
        captured["bearer_token"] = bearer_token
        captured["sha"] = sha
        captured["api_url"] = api_url
        captured["summary"] = summary
        return {"status": "uploaded", "http_status": 200, "bytes_sent": 128, "response": {"ok": True}}

    with patch("gitlytics.intelligence.coverage.upload_coverage_summary", side_effect=fake_upload):
        main(
            [
                "coverage",
                "upload",
                str(lcov),
                "--repo",
                "acme/demo",
                "--sha",
                "abc1234",
                "--api-url",
                "https://api.gitlytics.dev",
                "--json",
            ]
        )

    io = capsys.readouterr()
    assert secret not in io.out
    assert secret not in io.err
    payload = json.loads(io.out)
    assert payload["repo"] == "acme/demo"
    assert payload["sha"] == "abc1234"
    assert payload["status"] == "uploaded"
    assert captured["bearer_token"] == secret


def test_gate_action_coverage_upload_oidc_fallback_and_fork_fail_open(tmp_path, monkeypatch):
    runner = runpy.run_path(str(RUNNER))
    upload_from_action = runner["upload_coverage_from_action"]

    lcov = tmp_path / "lcov.info"
    lcov.write_text("SF:src/app.py\nLH:4\nLF:5\nend_of_record\n", encoding="utf-8")

    # 1. Fork PR fails open immediately without calling OIDC or upload.
    res_fork = upload_from_action(
        str(lcov),
        repository="acme/demo",
        head_sha="deadbeef",
        is_fork=True,
        oidc_fn=lambda _: (_ for _ in ()).throw(AssertionError("OIDC must not run on fork")),
    )
    assert res_fork == {"status": "skipped", "reason": "fork_pr"}

    # 2. OIDC token succeeds cleanly.
    sent = {}

    def fake_upload(summary, *, repo, bearer_token, sha=None, api_url="https://api.gitlytics.dev"):
        sent["token"] = bearer_token
        sent["repo"] = repo
        sent["sha"] = sha
        return {"status": "uploaded", "bytes_sent": 99}

    res_oidc = upload_from_action(
        str(lcov),
        repository="acme/demo",
        head_sha="deadbeef",
        is_fork=False,
        oidc_fn=lambda aud: "oidc-jwt-token",
        upload_fn=fake_upload,
    )
    assert res_oidc["status"] == "uploaded"
    assert res_oidc["auth_mode"] == "oidc"
    assert sent["token"] == "oidc-jwt-token"

    # 3. Missing OIDC falls back to GITLYTICS_API_KEY, and without either fails open.
    monkeypatch.delenv("GITLYTICS_API_KEY", raising=False)
    res_missing = upload_from_action(
        str(lcov),
        repository="acme/demo",
        head_sha="deadbeef",
        oidc_fn=lambda aud: None,
        upload_fn=fake_upload,
    )
    assert res_missing == {"status": "skipped", "reason": "missing_credentials"}

    monkeypatch.setenv("GITLYTICS_API_KEY", "glt_live_fallback")
    res_key = upload_from_action(
        str(lcov),
        repository="acme/demo",
        head_sha="deadbeef",
        oidc_fn=lambda aud: None,
        upload_fn=fake_upload,
    )
    assert res_key["status"] == "uploaded"
    assert res_key["auth_mode"] == "api_key"
    assert sent["token"] == "glt_live_fallback"

    # 4. Upload HTTP/network error fails open gracefully without raising.
    def fail_upload(*args, **kwargs):
        raise RuntimeError("Coverage upload failed with HTTP 403.")

    res_err = upload_from_action(
        str(lcov),
        repository="acme/demo",
        head_sha="deadbeef",
        oidc_fn=lambda aud: "oidc-jwt-token",
        upload_fn=fail_upload,
    )
    assert res_err["status"] == "failed"


def test_intelligence_imports_stay_stdlib_and_pandas_free_under_isolated_python():
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
                "import gitlytics.intelligence as intel; "
                "assert 'pandas' not in sys.modules; "
                "assert hasattr(intel, 'compute_ai_durability_scorecard'); "
                "assert hasattr(intel, 'parse_coverage_summary'); "
                "assert hasattr(intel, 'evaluate_release_readiness')"
            ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
