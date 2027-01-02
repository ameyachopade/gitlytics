# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for lazy public intelligence SDK exports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def _git(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Alice Dev")
    _git(repo_dir, "config", "user.email", "alice@example.org")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _run_python(code: str) -> dict:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    out = subprocess.check_output(
        [sys.executable, "-c", code],
        text=True,
        env=env,
        timeout=60,
    )
    return json.loads(out)


def test_import_gitlytics_does_not_load_requests_until_traffic_use():
    loaded = _run_python(
        "import json, sys, gitlytics; "
        "print(json.dumps({"
        "'requests_after_import': 'requests' in sys.modules, "
        "'pandas_after_import': 'pandas' in sys.modules, "
        "'fastapi_after_import': 'fastapi' in sys.modules, "
        "'uvicorn_after_import': 'uvicorn' in sys.modules, "
        "'has_analyze': hasattr(gitlytics, 'analyze_local_repo'), "
        "'has_context': hasattr(gitlytics, 'build_local_context'), "
        "'has_release': hasattr(gitlytics, 'run_local_release_check'), "
        "'has_error': hasattr(gitlytics, 'GitlyticsError')"
        "}))"
    )
    assert loaded["requests_after_import"] is False
    assert loaded["pandas_after_import"] is False
    assert loaded["fastapi_after_import"] is False
    assert loaded["uvicorn_after_import"] is False
    assert loaded["has_analyze"] is True
    assert loaded["has_context"] is True
    assert loaded["has_release"] is True
    assert loaded["has_error"] is True


def test_intelligence_exports_are_lazy_and_typed(tmp_path: Path):
    repo = _init_repo(tmp_path / "sdk_repo")
    repo_literal = json.dumps(str(repo))
    loaded = _run_python(
        "import json, sys, gitlytics\n"
        "assert 'requests' not in sys.modules\n"
        f"report = gitlytics.analyze_local_repo({repo_literal}, days=30, include_diff_maintainability=False)\n"
        f"context = gitlytics.build_local_context({repo_literal}, budget=2000)\n"
        f"release = gitlytics.run_local_release_check({repo_literal})\n"
        "print(json.dumps({"
        "'requests_after_intelligence': 'requests' in sys.modules, "
        "'has_hotspots': 'hotspots' in report, "
        "'has_risk': 'risk_level' in context, "
        "'has_verdict': 'verdict' in release, "
        "'error_name': gitlytics.GitlyticsError.__name__"
        "}))"
    )
    assert loaded["requests_after_intelligence"] is False
    assert loaded["has_hotspots"] is True
    assert loaded["has_risk"] is True
    assert loaded["has_verdict"] is True
    assert loaded["error_name"] == "GitlyticsError"


def test_intelligence_exports_match_submodules(tmp_path: Path):
    import gitlytics
    from gitlytics.exceptions import GitlyticsError
    from gitlytics.intelligence.context import build_local_context
    from gitlytics.intelligence.local_git import analyze_local_repo
    from gitlytics.intelligence.release_readiness import run_local_release_check

    repo = _init_repo(tmp_path / "sdk_match_repo")
    assert gitlytics.analyze_local_repo is analyze_local_repo
    assert gitlytics.build_local_context is build_local_context
    assert gitlytics.run_local_release_check is run_local_release_check
    assert gitlytics.GitlyticsError is GitlyticsError
    report = gitlytics.analyze_local_repo(repo, days=30, include_diff_maintainability=False)
    assert "hotspots" in report
    assert "analyze_local_repo" in dir(gitlytics)
    assert "build_local_context" in dir(gitlytics)
    assert "run_local_release_check" in dir(gitlytics)
