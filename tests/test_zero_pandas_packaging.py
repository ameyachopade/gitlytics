# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for zero-pandas core operation, optional dataframe extras, and PEP 561 typing."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PYPROJECT = ROOT / "pyproject.toml"


def _package_name(spec: str) -> str:
    """Extract the normalized distribution name from a PEP 508 requirement string."""
    match = re.match(r"^\s*([A-Za-z0-9_.-]+)", spec)
    assert match, f"Unparseable requirement spec: {spec!r}"
    return match.group(1).lower().replace("_", "-")


def _init_temp_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Local Tester"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "tester@example.com"],
        check=True,
    )
    (repo_dir / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def run():\n    return 42\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-q", "-m", "Initial commit"],
        check=True,
    )


def test_py_typed_marker_exists_and_is_declared_in_package_data():
    """PEP 561 py.typed marker must ship inside the package and wheel metadata."""
    marker = SRC / "gitlytics" / "py.typed"
    assert marker.is_file(), "src/gitlytics/py.typed marker file is missing"

    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    package_data = data["tool"]["setuptools"]["package-data"]["gitlytics"]
    assert "py.typed" in package_data


def test_pyproject_version_and_optional_extras_contract():
    """Core dependencies must exclude pandas/numpy while extras preserve required pins."""
    from gitlytics import _version

    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    project = data["project"]
    assert project["version"] == "0.15.0"
    assert _version.__version__ == "0.15.0"

    base_deps = {_package_name(req) for req in project["dependencies"]}
    assert "pandas" not in base_deps
    assert "numpy" not in base_deps

    extras = project["optional-dependencies"]
    assert "dataframe" in extras
    dataframe_deps = {_package_name(req) for req in extras["dataframe"]}
    assert {"pandas", "numpy"}.issubset(dataframe_deps)

    dashboard_deps = {_package_name(req) for req in extras["dashboard"]}
    assert {"fastapi", "uvicorn", "pandas", "numpy"}.issubset(dashboard_deps)

    dev_specs = extras["dev"]
    assert any(req.startswith("httpx2>=2.16.2") for req in dev_specs)
    dev_deps = {_package_name(req) for req in dev_specs}
    assert {"ruff", "mypy"}.issubset(dev_deps)


def test_core_and_cli_flows_succeed_with_pandas_and_numpy_blocked(tmp_path: Path):
    """Import, doctor, report, analyze, audit, and local MCP work with zero pandas/numpy."""
    repo_dir = tmp_path / "sample-repo"
    _init_temp_git_repo(repo_dir)

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "traffic_2026-10.csv").write_text(
        "date,repository,is_private,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "2026-10-01,octocat/demo,False,120,45,10,4,50,8\n",
        encoding="utf-8",
    )

    probe = (
        "import json, sys\n"
        "sys.modules['pandas'] = None\n"
        "sys.modules['numpy'] = None\n"
        "import gitlytics\n"
        "from gitlytics.cli.audit import run_repo_audit\n"
        "from gitlytics.core.diagnostics import (\n"
        "    build_maintainer_report,\n"
        "    render_markdown_report,\n"
        "    run_doctor,\n"
        ")\n"
        "from gitlytics.intelligence.local_git import analyze_local_repo\n"
        "from gitlytics.mcp.server import LocalMcpServer\n"
        "repo_dir = sys.argv[1]\n"
        "vault_dir = sys.argv[2]\n"
        "doctor = run_doctor(token=None, data_dir=vault_dir)\n"
        "report = build_maintainer_report(data_dir=vault_dir, days=3650)\n"
        "md = render_markdown_report(report)\n"
        "analysis = analyze_local_repo(repo_dir, days=90)\n"
        "audit = run_repo_audit(repo_dir, days=90)\n"
        "srv = LocalMcpServer(data_dir=vault_dir)\n"
        "tools_resp = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})\n"
        "print(json.dumps({\n"
        "    'version': gitlytics.__version__,\n"
        "    'doctor_files': doctor['vault']['file_count'],\n"
        "    'report_has_md': bool(md.strip()),\n"
        "    'analysis_repo': analysis['repo_name'],\n"
        "    'audit_sections': sorted(audit.keys()),\n"
        "    'mcp_tool_count': len(tools_resp['result']['tools']),\n"
        "}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, str(repo_dir), str(vault_dir)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(SRC)},
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    payload = json.loads(result.stdout)
    assert payload["version"] == "0.15.0"
    assert payload["doctor_files"] == 1
    assert payload["report_has_md"] is True
    assert payload["analysis_repo"] == "sample-repo"
    assert payload["mcp_tool_count"] == 11
    assert "agent_readiness" in payload["audit_sections"]


def test_local_vault_endpoint_runs_pure_python_with_pandas_blocked(
    tmp_path: Path, monkeypatch
):
    """GET /api/local/vault must work without pandas/numpy and preserve deduplication and auth."""
    from fastapi.testclient import TestClient

    from gitlytics.api.app import create_app

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    # Yearly archive has stale count for 2026-10-01; monthly archive must win.
    (vault_dir / "traffic_2026.csv").write_text(
        "date,repository,is_private,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "2026-10-01,octocat/alpha,False,50,20,5,2,10,1\n"
        "2026-10-02,other/beta,False,30,15,3,1,4,0\n",
        encoding="utf-8",
    )
    (vault_dir / "traffic_2026-10.csv").write_text(
        "date,repo_name,is_private,Total Views,unique_visitors,clones,unique_cloners,stars,forks\n"
        '2026-10-01,octocat/alpha,False,"1,000",200,40,12,15,2\n',
        encoding="utf-8",
    )
    # Non-matching filename must be ignored.
    (vault_dir / "notes.csv").write_text("date,repository,views\n2026-10-01,evil/x,999\n", encoding="utf-8")

    monkeypatch.setenv("GITLYTICS_DATA_DIR", str(vault_dir))
    monkeypatch.setenv("GITLYTICS_ALLOW_ENV_TOKEN", "1")
    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.setitem(sys.modules, "numpy", None)

    client = TestClient(create_app())
    resp = client.get("/api/local/vault", headers={"Host": "localhost:8000"})
    assert resp.status_code == 200
    body = resp.json()

    assert body["data_dir"] == str(vault_dir)
    assert body["repositories"] == ["octocat/alpha", "other/beta"]
    assert body["summary"] == {
        "total_views": 1030,
        "total_unique_visitors": 215,
        "total_clones": 43,
        "total_unique_cloners": 13,
    }
    alpha = next(item for item in body["traffic"] if item["repository"] == "octocat/alpha")
    assert alpha["views"] == 1000
    assert alpha["stars"] == 15

    # Shared-mode auth must still block unauthenticated callers and scope by login.
    monkeypatch.delenv("GITLYTICS_ALLOW_ENV_TOKEN", raising=False)
    unauth = client.get("/api/local/vault", headers={"Host": "localhost:8000"})
    assert unauth.status_code == 401

    with patch("gitlytics.api.cache._validate_token_cached", return_value=(True, "octocat")):
        scoped = client.get(
            "/api/local/vault",
            headers={"Host": "localhost:8000", "Authorization": "Bearer valid_tok"},
        )
    assert scoped.status_code == 200
    scoped_body = scoped.json()
    assert scoped_body["repositories"] == ["octocat/alpha"]
    assert scoped_body["summary"]["total_views"] == 1000


def test_dataframe_helpers_raise_actionable_import_error_without_pandas(
    tmp_path: Path, monkeypatch
):
    """DataFrame-only helpers must raise ImportError instructing gitlytics[dataframe]."""
    from gitlytics.core.traffic import fetch_traffic_data
    from gitlytics.io.csv import process_uploaded_csv, read_csv_df
    from gitlytics.sdk import fetch_traffic

    csv_path = tmp_path / "sample.csv"
    csv_path.write_text(
        "date,repository,views\n2026-10-01,octocat/demo,10\n",
        encoding="utf-8",
    )

    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.setitem(sys.modules, "numpy", None)

    expected_hint = 'pip install "gitlytics[dataframe]"'

    with pytest.raises(ImportError) as exc_csv:
        read_csv_df(csv_path)
    assert expected_hint in str(exc_csv.value)

    with pytest.raises(ImportError) as exc_upload:
        process_uploaded_csv(csv_path)
    assert expected_hint in str(exc_upload.value)

    with pytest.raises(ImportError) as exc_fetch:
        fetch_traffic("ghp_dummy", return_format="dataframe")
    assert expected_hint in str(exc_fetch.value)

    with pytest.raises(ImportError) as exc_data:
        fetch_traffic_data("ghp_dummy")
    assert expected_hint in str(exc_data.value)


def test_read_csv_df_normalizes_headers_when_pandas_is_available(tmp_path: Path):
    """read_csv_df returns a normalized DataFrame when pandas is installed."""
    import pandas as pd

    from gitlytics.io.csv import read_csv_df

    csv_path = tmp_path / "legacy.csv"
    csv_path.write_text(
        "Date,repo_name,Total Views\n2026-10-01,octocat/demo,42\n",
        encoding="utf-8",
    )

    df = read_csv_df(csv_path)
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == ["date", "repository", "views"]
    assert df.iloc[0]["repository"] == "octocat/demo"
    assert int(df.iloc[0]["views"]) == 42


def test_read_csv_df_rejects_uris_and_enforces_size_and_row_guards(tmp_path: Path):
    """read_csv_df must reject URI schemes and enforce regular-file size and row limits."""
    from gitlytics.io.csv import read_csv_df

    for uri in (
        "https://example.com/traffic.csv",
        "http://127.0.0.1:8000/traffic.csv",
        "file:///etc/passwd",
        "ftp://example.com/data.csv",
    ):
        with pytest.raises(ValueError, match="non-local|URI"):
            read_csv_df(uri)

    csv_path = tmp_path / "bounded.csv"
    csv_path.write_text(
        "date,repository,views\n"
        "2026-10-01,octocat/demo,10\n"
        "2026-10-02,octocat/demo,20\n"
        "2026-10-03,octocat/demo,30\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="maximum allowed size"):
        read_csv_df(csv_path, max_file_bytes=20)

    with pytest.raises(ValueError, match="maximum allowed row count"):
        read_csv_df(csv_path, max_rows=2)


def test_fetch_traffic_records_honors_save_file_print_table_and_private_filter(
    tmp_path: Path, monkeypatch
):
    """return_format='records' must filter repo-wide private rows, save files, and support print_table."""
    import pandas as pd

    from gitlytics.sdk import fetch_traffic

    sample_rows = [
        {"date": "2026-10-01", "repository": "octocat/secret", "is_private": False, "views": 10},
        {"date": "2026-10-02", "repository": "octocat/secret", "is_private": True, "views": 20},
        {"date": "2026-10-01", "repository": "octocat/public", "is_private": False, "views": 50},
    ]

    # Zero-pandas fast path: repo-wide private filtering + CSV save_file + empty-overwrite guard.
    out_csv = tmp_path / "records.csv"
    with patch("gitlytics.sdk.fetch_traffic_rows", return_value=sample_rows):
        monkeypatch.setitem(sys.modules, "pandas", None)
        monkeypatch.setitem(sys.modules, "numpy", None)
        records = fetch_traffic(
            "ghp_dummy",
            return_format="records",
            save_file=str(out_csv),
            export_public_only=True,
        )

    assert len(records) == 1
    assert records[0]["repository"] == "octocat/public"
    assert out_csv.is_file()
    saved_text = out_csv.read_text(encoding="utf-8")
    assert "octocat/public" in saved_text
    assert "octocat/secret" not in saved_text

    # Existing save_file must not be overwritten when zero records return unless opted in.
    with patch("gitlytics.sdk.fetch_traffic_rows", return_value=[]):
        with pytest.raises(ValueError, match="Refusing to overwrite"):
            fetch_traffic("ghp_dummy", return_format="records", save_file=str(out_csv))

    # Post-DataFrame path (print_table=True) must also return records cleanly without ValueError.
    monkeypatch.undo()
    with patch("gitlytics.sdk.fetch_traffic_data", return_value=pd.DataFrame(sample_rows)):
        printed_records = fetch_traffic(
            "ghp_dummy",
            return_format="records",
            print_table=True,
            export_public_only=True,
        )
    assert isinstance(printed_records, list)
    assert [r["repository"] for r in printed_records] == ["octocat/public"]

    with pytest.raises(ValueError, match="records"):
        fetch_traffic("ghp_dummy", return_format="bogus")


def test_cli_fetch_handles_missing_pandas_and_records_format_cleanly(
    monkeypatch, capsys
):
    """CLI fetch exits cleanly on missing pandas and supports --return-format records."""
    from gitlytics.cli.commands import main
    from gitlytics.cli.parser import _result_is_empty, build_parser

    parsed = build_parser().parse_args(
        ["fetch", "--token", "ghp_dummy", "--return-format", "records"]
    )
    assert parsed.return_format == "records"

    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.setitem(sys.modules, "numpy", None)

    assert _result_is_empty([]) is True
    assert _result_is_empty([{"repository": "o/r", "views": 1}]) is False

    with pytest.raises(SystemExit) as exc:
        main(["fetch", "--token", "ghp_dummy"])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert 'pip install "gitlytics[dataframe]"' in captured.err


def test_api_traffic_and_upload_csv_return_503_when_pandas_missing(
    tmp_path: Path, monkeypatch
):
    """POST /api/traffic and POST /api/upload-csv return HTTP 503 with install hint when pandas is absent."""
    from fastapi.testclient import TestClient

    from gitlytics.api.app import create_app

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "traffic_2026-10.csv").write_text(
        "date,repository,views\n2026-10-01,octocat/demo,10\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("GITLYTICS_DATA_DIR", str(vault_dir))
    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.setitem(sys.modules, "numpy", None)

    client = TestClient(create_app())
    with patch("gitlytics.api.cache._validate_token_cached", return_value=(True, "octocat")):
        traffic_resp = client.post(
            "/api/traffic",
            json={"token": "valid_tok"},
            headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"},
        )
    assert traffic_resp.status_code == 503
    assert 'pip install "gitlytics[dataframe]"' in traffic_resp.json()["detail"]

    upload_resp = client.post(
        "/api/upload-csv",
        files={"file": ("sample.csv", b"date,repository,views\n2026-10-01,o/r,5\n", "text/csv")},
        headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"},
    )
    assert upload_resp.status_code == 503
    assert 'pip install "gitlytics[dataframe]"' in upload_resp.json()["detail"]


def test_top_level_lazy_export_read_csv_df():
    """read_csv_df is lazily exported at top-level gitlytics without eagerly loading pandas."""
    import gitlytics
    from gitlytics.io.csv import read_csv_df

    assert "read_csv_df" in gitlytics.__all__
    assert gitlytics.read_csv_df is read_csv_df


def test_base_cli_commands_load_zero_heavy_modules(tmp_path: Path):
    """--help, doctor --offline, and mcp list-tools must load zero heavy modules."""
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    probe = (
        "import contextlib, io, json, sys\n"
        "from gitlytics.cli.commands import main\n"
        "heavy = ('pandas', 'numpy', 'fastapi', 'uvicorn')\n"
        "def run_cmd(argv):\n"
        "    buf = io.StringIO()\n"
        "    with contextlib.redirect_stdout(buf):\n"
        "        try:\n"
        "            main(argv)\n"
        "        except SystemExit as exc:\n"
        "            assert exc.code in (0, None), f'{argv} exited {exc.code}'\n"
        "    return buf.getvalue()\n"
        "run_cmd(['--help'])\n"
        "run_cmd(['doctor', '--offline', '--data-dir', sys.argv[1], '--json'])\n"
        "out_mcp = run_cmd(['mcp', 'list-tools', '--json'])\n"
        "assert json.loads(out_mcp)['count'] == 11\n"
        "loaded = sorted(m for m in heavy if m in sys.modules)\n"
        "print(json.dumps({'heavy_modules_loaded': loaded}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe, str(vault_dir)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(SRC)},
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    heavy_modules_loaded = set(json.loads(proc.stdout)["heavy_modules_loaded"])
    assert heavy_modules_loaded == set()


def test_opencode_integration_template_declared_in_package_data():
    """integrations/opencode/*.ts must be declared in pyproject.toml package-data."""
    template = SRC / "gitlytics" / "integrations" / "opencode" / "server.ts"
    assert template.is_file()
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    package_data = data["tool"]["setuptools"]["package-data"]["gitlytics"]
    assert "integrations/opencode/*.ts" in package_data

