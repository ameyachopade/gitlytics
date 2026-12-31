# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for pre-release readiness gate, symbol diffing, and CLI release-check."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from gitlytics.intelligence import (
    diff_exported_symbols,
    evaluate_release_readiness,
    extract_exported_symbols,
    run_local_release_check,
)

ROOT = Path(__file__).resolve().parents[1]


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


def test_extract_and_diff_exported_symbols_for_python_and_typescript():
    py_base = """
def public_api(a: int, b: str = "x") -> bool:
    return True

def removed_helper(x: int) -> int:
    return x + 1

def _internal_only() -> None:
    pass

class Client:
    def __init__(self, token: str) -> None:
        self.token = token
    def fetch(self, repo: str) -> dict:
        return {}
"""
    py_head = """
def public_api(a: int, b: str, c: bool = False) -> bool:
    # Signature changed (b lost default, c added)
    return False

def brand_new_api() -> str:
    return "ok"

def _internal_only(changed: int) -> None:
    pass

class Client:
    def __init__(self, token: str) -> None:
        # Body change only - signature hash stays identical
        self.token = token.strip()
    def fetch(self, repo: str) -> dict:
        return {"ok": True}
"""

    ts_base = """
export function formatScore(value: number): string {
  return String(value);
}
export const parseSlug = (raw: string) => raw.trim();
export interface RepoSummary { id: string; }
"""
    ts_head = """
export function formatScore(value: number, precision: number): string {
  return value.toFixed(precision);
}
export interface RepoSummary { id: string; }
"""

    base_map = {
        "src/sdk.py": extract_exported_symbols("src/sdk.py", py_base),
        "web/api.ts": extract_exported_symbols("web/api.ts", ts_base),
    }
    head_map = {
        "src/sdk.py": extract_exported_symbols("src/sdk.py", py_head),
        "web/api.ts": extract_exported_symbols("web/api.ts", ts_head),
    }

    diff = diff_exported_symbols(base_map, head_map)
    by_key = {(item["file"], item["name"]): item["change_type"] for item in diff}

    assert by_key == {
        ("src/sdk.py", "removed_helper"): "removed",
        ("web/api.ts", "parseSlug"): "removed",
        ("src/sdk.py", "public_api"): "signature_changed",
        ("web/api.ts", "formatScore"): "signature_changed",
    }


def test_evaluate_release_readiness_verdicts_and_release_notes():
    clean = evaluate_release_readiness(
        head_ci_status="passing",
        open_critical_cves=0,
        unreviewed_hotspot_prs=0,
        breaking_symbols=[],
        immutable_releases_enabled=True,
        slsa_attestation_present=True,
        flaky_ci_pct=1.2,
        commits_since_tag=[
            {"sha": "1111111", "subject": "feat: add coverage uploader"},
            {"sha": "2222222", "subject": "fix: stabilize lockfile parser"},
        ],
    )
    assert clean["score"] == 100
    assert clean["verdict"] == "ready"
    assert "### Features" in clean["release_notes_markdown"]
    assert "### Fixes" in clean["release_notes_markdown"]
    assert "\u2014" not in clean["release_notes_markdown"]
    assert "\u2013" not in clean["release_notes_markdown"]

    breaking = evaluate_release_readiness(
        head_ci_status="passing",
        breaking_symbols=[
            {
                "file": "src/sdk.py",
                "name": "legacy_fn",
                "kind": "function",
                "change_type": "removed",
            }
        ],
    )
    assert breaking["verdict"] == "caution"
    assert breaking["breaking_symbol_count"] == 1
    assert "### Breaking Changes" in breaking["release_notes_markdown"]
    assert "legacy_fn" in breaking["release_notes_markdown"]

    failing_ci = evaluate_release_readiness(head_ci_status="failing")
    assert failing_ci["verdict"] == "hold"
    assert failing_ci["score"] < 60

    critical_cve = evaluate_release_readiness(
        head_ci_status="passing",
        open_critical_cves=2,
    )
    assert critical_cve["verdict"] == "hold"


def test_cli_release_check_detects_breaking_exports_since_tag(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "api.py").write_text(
        "def stable_fn(x: int) -> int:\n    return x\n\ndef drop_me() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "index.ts").write_text(
        "export function greet(name: string): string { return name; }\n",
        encoding="utf-8",
    )
    base_sha = _commit(tmp_path, "feat: initial v1 release")
    _git(tmp_path, "tag", "v1.0.0", base_sha)

    (tmp_path / "pkg" / "api.py").write_text(
        "def stable_fn(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "index.ts").write_text(
        "export function greet(name: string, loud: boolean): string { return name; }\n",
        encoding="utf-8",
    )
    _commit(tmp_path, "feat: refine greeting and remove legacy helper", parent=base_sha)

    direct = run_local_release_check(tmp_path)
    assert direct["since_tag"] == "v1.0.0"
    assert direct["verdict"] == "caution"
    assert direct["commit_count"] == 1
    assert {(b["file"], b["name"], b["change_type"]) for b in direct["breaking_symbols"]} == {
        ("pkg/api.py", "drop_me", "removed"),
        ("pkg/index.ts", "greet", "signature_changed"),
    }

    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); from gitlytics.cli import main; main()",
            "release-check",
            "--since-tag",
            "v1.0.0",
            "--path",
            str(tmp_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["verdict"] == "caution"
    assert cli_out["breaking_symbol_count"] == 2

    # Flag injection in --since-tag is rejected cleanly with exit code 2.
    bad = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); from gitlytics.cli import main; main()",
            "release-check",
            "--since-tag=--help",
            "--path",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert bad.returncode == 2
    assert "Traceback" not in bad.stderr


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); from gitlytics.cli import main; main()",
            *args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_run_local_release_check_compares_explicit_base_and_head_without_checkout(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "api.py").write_text(
        "def alpha(x: int) -> int:\n    return x\n\ndef legacy() -> None:\n    pass\n",
        encoding="utf-8",
    )
    c1 = _commit(tmp_path, "feat: v1 baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)

    (tmp_path / "pkg" / "api.py").write_text(
        "def alpha(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    c2 = _commit(tmp_path, "feat: drop legacy in candidate", parent=c1)
    _git(tmp_path, "branch", "release/v2", c2)

    (tmp_path / "pkg" / "api.py").write_text(
        "def beta() -> str:\n    return 'later'\n",
        encoding="utf-8",
    )
    c3 = _commit(tmp_path, "feat: unrelated head work", parent=c2)
    # Also introduce an uncommitted working tree change that must be ignored.
    (tmp_path / "pkg" / "api.py").write_text(
        "def dirty() -> None:\n    pass\n",
        encoding="utf-8",
    )

    result = run_local_release_check(tmp_path, base="v1.0.0", head="release/v2")
    assert result["base_ref"] == "v1.0.0"
    assert result["base_sha"] == c1
    assert result["head_ref"] == "release/v2"
    assert result["head_sha"] == c2
    assert result["checkout_head_sha"] == c3
    assert result["commit_count"] == 1
    assert {(b["file"], b["name"], b["change_type"]) for b in result["breaking_symbols"]} == {
        ("pkg/api.py", "legacy", "removed"),
    }

    # Commit-SHA pair comparison produces the same exact diff.
    by_sha = run_local_release_check(tmp_path, base=c1, head=c2)
    assert by_sha["base_sha"] == c1
    assert by_sha["head_sha"] == c2
    assert by_sha["checkout_head_sha"] == c3
    assert by_sha["breaking_symbols"] == result["breaking_symbols"]


def test_run_local_release_check_marks_moved_tag_outdated_when_expected_head_sha_differs(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    c1 = _commit(tmp_path, "feat: initial release")
    _git(tmp_path, "tag", "v1.0.0", c1)

    (tmp_path / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    c2 = _commit(tmp_path, "fix: reviewed candidate", parent=c1)
    _git(tmp_path, "tag", "-f", "v1.1.0", c2)

    (tmp_path / "app.py").write_text("def run() -> int:\n    return 3\n", encoding="utf-8")
    c3 = _commit(tmp_path, "fix: moved tag commit", parent=c2)
    _git(tmp_path, "tag", "-f", "v1.1.0", c3)

    changed = run_local_release_check(
        tmp_path,
        base="v1.0.0",
        head="v1.1.0",
        expected_head_sha=c2,
    )
    assert changed["status"] == "outdated"
    assert changed["verdict"] == "outdated"
    assert changed["head_sha"] == c3
    assert changed["evidence"]["state"] == "stale"
    assert changed["evidence"]["verified_ready"] is False


def test_run_local_release_check_missing_baseline_never_ready_and_reports_partial_coverage(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _commit(tmp_path, "feat: no tags yet")

    missing = run_local_release_check(tmp_path)
    assert missing["verdict"] != "ready"
    assert missing["verdict"] == "insufficient_evidence"
    assert missing["status"] == "insufficient_evidence"
    assert missing["base_ref"] is None
    assert missing["base_sha"] is None
    assert missing["coverage"]["status"] == "partial"
    assert "no_baseline" in missing["coverage"]["reasons"]

    checks_by_id = {c["id"]: c for c in missing["checks"]}
    assert checks_by_id["head_ci"]["tier"] == "unavailable"
    assert checks_by_id["head_ci"]["required"] is True
    assert checks_by_id["breaking_symbols"]["tier"] == "unavailable"
    assert checks_by_id["immutable_releases"]["required"] is False


def test_run_local_release_check_rename_and_generated_files_avoid_false_breaking_claims(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "old_mod.py").write_text(
        "def keep_me(value: int) -> int:\n    return value\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "generated_pb.py").write_text(
        "# Code generated by tool. DO NOT EDIT.\ndef gen_fn() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    c1 = _commit(tmp_path, "feat: baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)

    (tmp_path / "pkg" / "old_mod.py").unlink()
    (tmp_path / "pkg" / "new_mod.py").write_text(
        "def keep_me(value: int) -> int:\n    return value\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "generated_pb.py").unlink()
    _commit(tmp_path, "refactor: rename module and drop generated artifact", parent=c1)

    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert result["breaking_symbols"] == []
    assert result["breaking_symbol_count"] == 0
    assert result["coverage"]["renamed_files_count"] == 1


def test_run_local_release_check_marks_unsupported_language_partial(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "main.go").write_text("package main\nfunc Old() {}\n", encoding="utf-8")
    c1 = _commit(tmp_path, "feat: go baseline")
    _git(tmp_path, "tag", "v0.1.0", c1)

    (tmp_path / "main.go").write_text("package main\nfunc New() {}\n", encoding="utf-8")
    _commit(tmp_path, "feat: change go api", parent=c1)

    result = run_local_release_check(tmp_path, base="v0.1.0", head="HEAD")
    assert result["coverage"]["status"] == "partial"
    assert "unsupported_language" in result["coverage"]["reasons"]
    assert "go" in result["coverage"]["unsupported_languages"]
    assert result["verdict"] != "ready"

    checks_by_id = {c["id"]: c for c in result["checks"]}
    assert checks_by_id["breaking_symbols"]["tier"] == "required"
    assert checks_by_id["head_ci"]["tier"] == "unavailable"


def test_cli_release_check_conflict_require_ready_and_mcp_parity(tmp_path):
    from gitlytics.mcp.intelligence_tools import local_release_check

    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run(x: int) -> int:\n    return x\n", encoding="utf-8")
    c1 = _commit(tmp_path, "feat: v1")
    _git(tmp_path, "tag", "v1.0.0", c1)
    (tmp_path / "app.py").write_text("def run(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    c2 = _commit(tmp_path, "fix: patch", parent=c1)

    conflict = _run_cli(
        "release-check",
        "--since-tag",
        "v1.0.0",
        "--base",
        "v1.0.0",
        "--path",
        str(tmp_path),
    )
    assert conflict.returncode == 2
    assert "Traceback" not in conflict.stderr

    req_ready = _run_cli(
        "release-check",
        "--base",
        "v1.0.0",
        "--head",
        "HEAD",
        "--require-ready",
        "--path",
        str(tmp_path),
    )
    assert req_ready.returncode == 1
    assert "limited evidence" in req_ready.stdout.lower() or "partial" in req_ready.stdout.lower()

    cli_json_proc = _run_cli(
        "release-check",
        "--since-tag",
        "v1.0.0",
        "--path",
        str(tmp_path),
        "--json",
    )
    assert cli_json_proc.returncode == 0, cli_json_proc.stderr
    cli_payload = json.loads(cli_json_proc.stdout)

    mcp_payload = local_release_check(
        path=str(tmp_path),
        since_tag="v1.0.0",
        allowed_root=tmp_path,
    )
    assert cli_payload["verdict"] == mcp_payload["verdict"]
    assert cli_payload["base_sha"] == mcp_payload["base_sha"] == c1
    assert cli_payload["head_sha"] == mcp_payload["head_sha"] == c2
    assert cli_payload["checkout_head_sha"] == mcp_payload["checkout_head_sha"] == c2
    assert cli_payload["coverage"]["status"] == mcp_payload["coverage"]["status"]


def test_syntax_error_in_head_does_not_report_base_symbols_as_removed(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "api.py").write_text(
        "def alpha(x: int) -> int:\n    return x\n\ndef beta() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )
    c1 = _commit(tmp_path, "feat: baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)

    (tmp_path / "pkg" / "api.py").write_text(
        "def alpha(:\n    return 1\n",
        encoding="utf-8",
    )
    _commit(tmp_path, "wip: syntax error in head", parent=c1)

    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert result["breaking_symbols"] == []
    assert result["breaking_symbol_count"] == 0
    assert result["coverage"]["status"] == "partial"
    assert "symbol_parse_incomplete" in result["coverage"]["reasons"]
    assert result["evidence"]["state"] == "partial"
    assert result["verdict"] != "ready"


def test_oversized_head_file_does_not_report_base_symbols_as_removed(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "big.py").write_text(
        "def keep_one(x: int) -> int:\n    return x\n\ndef keep_two() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )
    c1 = _commit(tmp_path, "feat: baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)

    padding = "# generated padding line for size threshold\n" * 13000
    (tmp_path / "pkg" / "big.py").write_text(
        "def keep_one(x: int) -> int:\n    return x\n\ndef keep_two() -> str:\n    return 'ok'\n"
        + padding,
        encoding="utf-8",
    )
    _commit(tmp_path, "chore: expand module past blob limit", parent=c1)

    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert result["breaking_symbols"] == []
    assert result["breaking_symbol_count"] == 0
    assert result["coverage"]["status"] == "partial"
    assert "oversized_file" in result["coverage"]["reasons"]
    assert result["evidence"]["state"] == "partial"
    assert result["verdict"] != "ready"


def test_heavily_edited_rename_below_fifty_percent_similarity_pairs_properly(tmp_path):
    _git(tmp_path, "init", "--template=")
    (tmp_path / "pkg").mkdir()
    shared = (
        "def compute_score(alpha: int, beta: int) -> int:\n"
        "    total = alpha + beta\n"
        "    adjusted = total * 2\n"
        "    return adjusted\n"
    )
    (tmp_path / "pkg" / "old_service.py").write_text(shared, encoding="utf-8")
    c1 = _commit(tmp_path, "feat: baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)

    (tmp_path / "pkg" / "old_service.py").unlink()
    extra_lines = "\n".join(f"def _helper_{i}(val: int) -> int:\n    return val + {i}\n" for i in range(4))
    # Roughly 30-35% similarity: missed by default -M (50%), paired by -M25%.
    (tmp_path / "pkg" / "new_service.py").write_text(
        shared + "\n" + extra_lines,
        encoding="utf-8",
    )
    _commit(tmp_path, "refactor: rename and extend service module", parent=c1)

    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert result["breaking_symbols"] == []
    assert result["coverage"]["renamed_files_count"] == 1


def test_generated_source_detection_skips_pb2_generated_ext_and_output_dirs(tmp_path):
    _git(tmp_path, "init", "--template=")
    paths = [
        "pkg/api_pb2.py",
        "pkg/api_pb2_grpc.py",
        "pkg/generated/models.py",
        "pkg/build/compiled.py",
        "pkg/src_builder/keep.py",
    ]
    for rel in paths:
        full = tmp_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text("def exported_fn() -> int:\n    return 1\n", encoding="utf-8")

    ts_paths = [
        "web/schema.generated.ts",
        "web/dist/bundle_out.js",
    ]
    for rel in ts_paths:
        full = tmp_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text("export function genFn(): number { return 1; }\n", encoding="utf-8")

    c1 = _commit(tmp_path, "feat: baseline with generated and normal source")
    _git(tmp_path, "tag", "v1.0.0", c1)

    for rel in paths + ts_paths:
        (tmp_path / rel).unlink()
    _commit(tmp_path, "chore: remove generated outputs and one real source file", parent=c1)

    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert [(b["file"], b["name"], b["change_type"]) for b in result["breaking_symbols"]] == [
        ("pkg/src_builder/keep.py", "exported_fn", "removed")
    ]


def test_evaluate_release_readiness_partial_coverage_never_ready_or_verified():
    result = evaluate_release_readiness(
        head_ci_status="passing",
        open_critical_cves=0,
        unreviewed_hotspot_prs=0,
        breaking_symbols=[],
        immutable_releases_enabled=True,
        slsa_attestation_present=True,
        coverage={"status": "partial", "reasons": ["shallow_history"]},
    )
    assert result["verdict"] != "ready"
    assert result["score"] < 80
    assert result["evidence"]["state"] == "partial"
    assert result["evidence"]["verified_ready"] is False


def test_evaluate_release_readiness_all_live_checks_absent_returns_insufficient_evidence():
    result = evaluate_release_readiness(
        head_ci_status="unknown",
        open_critical_cves=None,
        unreviewed_hotspot_prs=None,
        breaking_symbols=[],
    )
    assert result["score"] < 80
    assert result["verdict"] == "insufficient_evidence"
    assert result["status"] == "insufficient_evidence"
    assert result["evidence"]["state"] == "partial"
    assert result["evidence"]["verified_ready"] is False


def test_git_log_and_diff_failures_record_partial_coverage_reasons(tmp_path, monkeypatch):
    import gitlytics.intelligence.release_readiness as rr

    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    c1 = _commit(tmp_path, "feat: baseline")
    _git(tmp_path, "tag", "v1.0.0", c1)
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    _commit(tmp_path, "fix: update", parent=c1)

    orig_run = rr._run_git_bytes

    def _fail_log_and_diff(repo_dir, args, **kwargs):
        if "log" in args or "diff" in args:
            return subprocess.CompletedProcess(
                args=["git", *args],
                returncode=128,
                stdout=b"",
                stderr=b"simulated git failure",
            )
        return orig_run(repo_dir, args, **kwargs)

    monkeypatch.setattr(rr, "_run_git_bytes", _fail_log_and_diff)
    result = run_local_release_check(tmp_path, base="v1.0.0", head="HEAD")
    assert result["coverage"]["status"] == "partial"
    assert "git_log_failed" in result["coverage"]["reasons"]
    assert "git_diff_failed" in result["coverage"]["reasons"]
    assert result["verdict"] != "ready"
    assert result["evidence"]["verified_ready"] is False
    checks_by_id = {c["id"]: c for c in result["checks"]}
    assert checks_by_id["breaking_symbols"]["status"] == "unknown"


def test_run_local_release_check_marks_moved_base_tag_outdated_when_expected_base_sha_differs(
    tmp_path,
):
    from gitlytics.mcp.intelligence_tools import local_release_check

    _git(tmp_path, "init", "--template=")
    (tmp_path / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    c1 = _commit(tmp_path, "feat: original base")
    _git(tmp_path, "tag", "-f", "v1.0.0", c1)

    (tmp_path / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    c2 = _commit(tmp_path, "fix: moved base", parent=c1)
    _git(tmp_path, "tag", "-f", "v1.0.0", c2)

    (tmp_path / "app.py").write_text("def run() -> int:\n    return 3\n", encoding="utf-8")
    _commit(tmp_path, "feat: candidate head", parent=c2)

    direct = run_local_release_check(
        tmp_path,
        base="v1.0.0",
        head="HEAD",
        expected_base_sha=c1,
    )
    assert direct["status"] == "outdated"
    assert direct["verdict"] == "outdated"
    assert direct["outdated"] is True
    assert direct["base_sha"] == c2
    assert direct["expected_base_sha"] == c1
    assert direct["evidence"]["state"] == "stale"
    assert direct["evidence"]["verified_ready"] is False

    mcp_out = local_release_check(
        path=str(tmp_path),
        base="v1.0.0",
        head="HEAD",
        expected_base_sha=c1,
        allowed_root=tmp_path,
    )
    assert mcp_out["verdict"] == "outdated"
    assert mcp_out["outdated"] is True


def test_local_release_check_output_schema_declares_optional_typed_keys():
    from gitlytics.mcp.schemas import LOCAL_TOOL_BY_NAME

    schema = LOCAL_TOOL_BY_NAME["local_release_check"]["outputSchema"]
    props = schema["properties"]
    required = set(schema.get("required") or ())

    expected_keys = {
        "status",
        "base_ref",
        "head_ref",
        "checkout_head_sha",
        "expected_head_sha",
        "coverage",
        "version_suggestion",
        "changelog",
        "changelog_template",
        "outdated",
    }
    assert expected_keys <= set(props.keys())
    assert expected_keys.isdisjoint(required)
    assert props["status"]["type"] == "string"
    assert props["base_ref"]["type"] == ["string", "null"]
    assert props["coverage"]["type"] == "object"
    assert props["version_suggestion"]["type"] == "object"
    assert props["outdated"]["type"] == "boolean"
