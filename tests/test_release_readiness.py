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
