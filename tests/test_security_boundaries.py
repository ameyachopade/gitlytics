"""Regression tests for local dashboard DNS rebinding, CSV formula neutralization, coverage upload, and MCP tools."""
from __future__ import annotations

import csv
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gitlytics.api.app import create_app
from gitlytics.automation.storage import _merge_csv_locked
from gitlytics.intelligence.coverage import request_github_oidc_token, upload_coverage_summary
from gitlytics.io.atomic import sanitize_csv_cell
from gitlytics.mcp.vault_tools import query_csv_vault
from gitlytics.mcp.widget_tools import build_widget_embed


def test_local_dashboard_rejects_untrusted_host_without_origin_or_referer():
    client = TestClient(create_app())

    r_vault = client.get("/api/local/vault", headers={"Host": "evil.example:8000"})
    assert r_vault.status_code == 403

    r_cfg = client.get("/api/config", headers={"Host": "evil.example:8000"})
    assert r_cfg.status_code == 403

    r_ok = client.get("/api/config", headers={"Host": "127.0.0.1:8000"})
    assert r_ok.status_code == 200


def test_csv_formula_cells_are_neutralized_while_preserving_numbers(tmp_path: Path):
    assert sanitize_csv_cell("=HYPERLINK(\"https://evil.example\")").startswith("'=")
    assert sanitize_csv_cell("+cmd|' /C calc'!A0").startswith("'+")
    assert sanitize_csv_cell("@SUM(1+1)").startswith("'@")
    assert sanitize_csv_cell("-42") == "-42"
    assert sanitize_csv_cell("github.com") == "github.com"

    csv_file = tmp_path / "traffic_2026-12.csv"
    rows = [
        {
            "date": "2026-12-14",
            "repository": "acme/demo",
            "views": 10,
            "top_referrer": "=1+1",
        }
    ]
    _merge_csv_locked(rows, str(csv_file))
    with open(csv_file, "r", encoding="utf-8", newline="") as handle:
        written = list(csv.DictReader(handle))
    assert written[0]["top_referrer"] == "'=1+1"


def test_coverage_uploader_rejects_non_loopback_http_and_non_https_oidc(monkeypatch):
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "http://evil.example/oidc")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "secret-token")
    assert request_github_oidc_token() is None

    with pytest.raises(ValueError, match="loopback"):
        upload_coverage_summary(
            {"format": "lcov", "line_rate_pct": 80.0, "total_lines_hit": 8, "total_lines_found": 10, "files": {}},
            repo="acme/demo",
            bearer_token="glt_live_test",
            api_url="http://evil.example",
        )


def test_vault_query_skips_non_vault_csv_files(tmp_path: Path):
    bogus = tmp_path / "traffic_2026-12.csv"
    bogus.write_text("secret_key,secret_val\napi_key,hunter2\n", encoding="utf-8")
    res = query_csv_vault(tmp_path, days=30, granularity="daily")
    assert res["files_read"] == 0
    assert res["rows"] == []


def test_widget_builder_rejects_path_traversal_slugs_and_sanitizes_markdown_alt():
    with pytest.raises(ValueError, match="Invalid card_type"):
        build_widget_embed(
            api_base="https://api.gitlytics.dev",
            kind="card",
            username="octocat",
            card_type="../admin?x=1",
        )

    with pytest.raises(ValueError, match="Invalid slug"):
        build_widget_embed(
            api_base="https://api.gitlytics.dev",
            kind="logo",
            slug="../../etc/passwd",
        )

    res = build_widget_embed(
        api_base="https://api.gitlytics.dev",
        kind="logo",
        slug="python",
        alt_text="Python](https://evil.example)[img",
    )
    assert "](" not in res["markdown"].split("](")[0]
    assert "evil.example" not in res["markdown"] or "](https://evil.example)" not in res["markdown"]
