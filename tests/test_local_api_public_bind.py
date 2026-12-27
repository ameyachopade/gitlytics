# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for local dashboard public-bind authentication on local analysis routes."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gitlytics.api.app import create_app


def _init_sample_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Local Dev"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "dev@example.com"], check=True)
    (repo_dir / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "Initial commit"], check=True)


def test_local_analyze_rejects_unauthenticated_shared_mode_with_spoofed_localhost_host(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("GITLYTICS_ALLOW_ENV_TOKEN", raising=False)
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    _init_sample_repo(tmp_path / "repo")

    client = TestClient(create_app())
    resp = client.post(
        "/api/local/analyze",
        json={"path": "repo", "days": 30},
        headers={"Host": "localhost:8000"},
    )
    assert resp.status_code == 401

    with patch("gitlytics.api.cache._validate_token_cached", return_value=(False, "")):
        bad_auth = client.post(
            "/api/local/analyze",
            json={"path": "repo", "days": 30},
            headers={"Host": "localhost:8000", "Authorization": "Bearer invalid_tok"},
        )
    assert bad_auth.status_code == 401


def test_local_risk_check_rejects_unauthenticated_shared_mode_with_spoofed_localhost_host(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("GITLYTICS_ALLOW_ENV_TOKEN", raising=False)
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    _init_sample_repo(tmp_path / "repo")

    client = TestClient(create_app())
    resp = client.post(
        "/api/local/risk-check",
        json={"path": "repo", "files": ["app.py"], "days": 30},
        headers={"Host": "localhost:8000"},
    )
    assert resp.status_code == 401

    with patch("gitlytics.api.cache._validate_token_cached", return_value=(False, "")):
        bad_auth = client.post(
            "/api/local/risk-check",
            json={"path": "repo", "files": ["app.py"], "days": 30},
            headers={"Host": "localhost:8000", "Authorization": "Bearer invalid_tok"},
        )
    assert bad_auth.status_code == 401


def test_local_analyze_and_risk_check_allow_valid_bearer_token_in_shared_mode(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("GITLYTICS_ALLOW_ENV_TOKEN", raising=False)
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    _init_sample_repo(tmp_path / "repo")

    client = TestClient(create_app())
    headers = {"Host": "localhost:8000", "Authorization": "Bearer valid_tok"}
    with patch("gitlytics.api.cache._validate_token_cached", return_value=(True, "octocat")):
        r_analyze = client.post("/api/local/analyze", json={"path": "repo", "days": 30}, headers=headers)
        r_risk = client.post(
            "/api/local/risk-check",
            json={"path": "repo", "files": ["app.py"], "days": 30},
            headers=headers,
        )

    assert r_analyze.status_code == 200
    assert r_analyze.json()["repo_name"] == "repo"
    assert r_risk.status_code == 200
    assert r_risk.json()["repo_name"] == "repo"


def test_local_analyze_and_risk_check_allow_loopback_mode_without_bearer_header(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("GITLYTICS_ALLOW_ENV_TOKEN", "1")
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    _init_sample_repo(tmp_path / "repo")

    client = TestClient(create_app())
    headers = {"Host": "localhost:8000"}
    r_analyze = client.post("/api/local/analyze", json={"path": "repo", "days": 30}, headers=headers)
    r_risk = client.post(
        "/api/local/risk-check",
        json={"path": "repo", "files": ["app.py"], "days": 30},
        headers=headers,
    )

    assert r_analyze.status_code == 200
    assert r_risk.status_code == 200


def test_local_analyze_and_vault_allow_zero_token_loopback_bind(
    tmp_path: Path, monkeypatch
):
    from gitlytics.api.security import _get_token

    monkeypatch.delenv("GITLYTICS_ALLOW_ENV_TOKEN", raising=False)
    monkeypatch.setenv("GITLYTICS_LOOPBACK_ONLY", "1")
    monkeypatch.setenv("GITLYTICS_TOKEN", "should-not-leak")
    monkeypatch.setenv("GITLYTICS_ANALYZE_ROOT", str(tmp_path))
    monkeypatch.setenv("GITLYTICS_DATA_DIR", str(tmp_path))
    _init_sample_repo(tmp_path / "repo")

    assert _get_token("") is None

    client = TestClient(create_app())
    headers = {"Host": "127.0.0.1:8000"}
    assert client.get("/api/local/vault", headers=headers).status_code == 200
    r_analyze = client.post("/api/local/analyze", json={"path": "repo", "days": 30}, headers=headers)
    r_risk = client.post(
        "/api/local/risk-check",
        json={"path": "repo", "files": ["app.py"], "days": 30},
        headers=headers,
    )
    assert r_analyze.status_code == 200
    assert r_analyze.json()["repo_name"] == "repo"
    assert r_risk.status_code == 200
