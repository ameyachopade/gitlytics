# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline unit tests for Gitlytics CLI v0.11.0 commands and .git/config auto-detection."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gitlytics import __version__
from gitlytics.cli.commands import main
from gitlytics.core.diagnostics import (
    build_maintainer_report,
    render_markdown_report,
    run_doctor,
)
from gitlytics.core.git_config import (
    detect_repo_from_git_config,
    parse_github_remote_url,
)


def _write_sample_csv(data_dir: Path, rows: list[tuple[str, str, int, int, int, int, int, int]]) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    csv_path = data_dir / "traffic_2026-12.csv"
    header = "date,repository,views,unique_visitors,clones,unique_cloners,stars,forks\n"
    body = "\n".join(
        f"{d},{repo},{v},{uv},{c},{uc},{s},{f}" for d, repo, v, uv, c, uc, s, f in rows
    )
    csv_path.write_text(header + body + "\n", encoding="utf-8")
    return csv_path


class TestGitConfigDetection:
    def test_parses_https_and_ssh_github_urls(self):
        assert parse_github_remote_url("https://github.com/octocat/hello-world.git") == "octocat/hello-world"
        assert parse_github_remote_url("https://github.com/octocat/hello-world") == "octocat/hello-world"
        assert parse_github_remote_url("https://token@github.com/octocat/hello-world.git") == "octocat/hello-world"
        assert parse_github_remote_url("git@github.com:octocat/hello-world.git") == "octocat/hello-world"
        assert parse_github_remote_url("ssh://git@github.com/octocat/hello-world.git") == "octocat/hello-world"
        assert parse_github_remote_url("https://gitlab.com/group/project.git") is None
        assert parse_github_remote_url("") is None

    def test_walks_upward_from_nested_directory(self, tmp_path: Path):
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text(
            '[core]\n\trepositoryformatversion = 0\n'
            '[remote "origin"]\n\turl = git@github.com:acme/rocket.git\n',
            encoding="utf-8",
        )
        nested = tmp_path / "src" / "pkg"
        nested.mkdir(parents=True)
        assert detect_repo_from_git_config(nested) == "acme/rocket"

    def test_supports_worktree_gitdir_pointer(self, tmp_path: Path):
        real_git = tmp_path / "main-git"
        real_git.mkdir()
        (real_git / "config").write_text(
            '[remote "origin"]\n\turl = https://github.com/acme/worktree-app.git\n',
            encoding="utf-8",
        )
        wt = tmp_path / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {real_git}\n", encoding="utf-8")
        assert detect_repo_from_git_config(wt) == "acme/worktree-app"


class TestDoctorCommand:
    def test_doctor_flags_missing_token_and_retention_gaps(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        old_day = (date.today() - timedelta(days=30)).isoformat()
        older_day = (date.today() - timedelta(days=50)).isoformat()
        _write_sample_csv(
            data_dir,
            [
                (older_day, "acme/stale-repo", 10, 5, 2, 1, 50, 4),
                (old_day, "acme/stale-repo", 12, 6, 3, 2, 52, 4),
            ],
        )
        res = run_doctor(token=None, data_dir=data_dir, cwd=tmp_path)
        assert res["version"] == __version__
        assert res["status"] == "warn"
        assert res["token"]["configured"] is False
        assert len(res["vault"]["stale_repositories"]) == 1
        assert len(res["vault"]["gap_warnings"]) == 1
        assert any("14-day" in w for w in res["warnings"])

    def test_doctor_validates_token_scopes_and_rate_limits(self, tmp_path: Path, capsys):
        data_dir = tmp_path / "data"
        today_str = date.today().isoformat()
        _write_sample_csv(
            data_dir,
            [(today_str, "acme/fresh-repo", 120, 80, 30, 15, 210, 12)],
        )
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.content = b'{"resources": {}}'
        fake_resp.headers = {"X-OAuth-Scopes": "repo, read:user"}
        fake_resp.json.return_value = {
            "resources": {
                "core": {"limit": 5000, "remaining": 4912, "reset": 1700000000},
                "graphql": {"limit": 5000, "remaining": 4990, "reset": 1700000000},
            }
        }
        with patch("gitlytics.core.diagnostics._http_get", return_value=fake_resp):
            main(["doctor", "--token", "ghp_test_token", "--data-dir", str(data_dir), "--json"])

        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "ok"
        assert payload["token"]["valid"] is True
        assert payload["token"]["has_traffic_scope"] is True
        assert payload["token"]["rest"]["remaining"] == 4912
        assert payload["vault"]["repository_count"] == 1

    def test_doctor_exits_nonzero_on_invalid_token(self, tmp_path: Path, capsys):
        fake_resp = MagicMock()
        fake_resp.status_code = 401
        fake_resp.headers = {}
        fake_resp.content = b""
        with patch("gitlytics.core.diagnostics._http_get", return_value=fake_resp):
            with pytest.raises(SystemExit) as exc:
                main(["doctor", "--token", "bad_tok", "--data-dir", str(tmp_path / "missing"), "--json"])
        assert exc.value.code == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "error"
        assert payload["token"]["status"] == "unauthorized"


class TestReportCommand:
    def test_report_markdown_and_json(self, tmp_path: Path, capsys):
        data_dir = tmp_path / "data"
        d1 = (date.today() - timedelta(days=2)).isoformat()
        d2 = (date.today() - timedelta(days=1)).isoformat()
        _write_sample_csv(
            data_dir,
            [
                (d1, "acme/alpha", 100, 60, 20, 12, 400, 30),
                (d2, "acme/alpha", 150, 90, 30, 18, 405, 31),
                (d2, "acme/beta", 40, 25, 10, 5, 90, 7),
            ],
        )

        report = build_maintainer_report(data_dir=data_dir, days=14, cwd=tmp_path)
        assert report["repository_count"] == 2
        assert report["totals_window"]["views"] == 290
        assert report["totals_window"]["clones"] == 60
        assert report["totals_all_time"]["stars"] == 495

        md = render_markdown_report(report)
        assert "## Gitlytics Maintainer Report (all)" in md
        assert "`acme/alpha`" in md
        assert "`acme/beta`" in md
        assert "\u2014" not in md  # Never emit em dashes

        main(["report", "acme/alpha", "--data-dir", str(data_dir), "--format", "json"])
        out = json.loads(capsys.readouterr().out)
        assert out["scope"] == "acme/alpha"
        assert out["repository_count"] == 1
        assert out["totals_window"]["views"] == 250


class TestCliAutoDetectWiring:
    def test_stars_uses_git_config_when_repo_omitted(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.setattr(
            "gitlytics.core.git_config.detect_repo_from_git_config",
            lambda start_dir=None: "acme/auto-stars",
        )
        fake_stars = MagicMock(return_value=[{"date": "2026-12-01", "total": 42}])
        monkeypatch.setattr("gitlytics.cli.commands.fetch_star_history", fake_stars, raising=False)
        main(["stars"])
        fake_stars.assert_called_once_with("acme", "auto-stars", None)
        assert "42" in capsys.readouterr().out

    def test_fetch_current_flag_resolves_git_config(self, monkeypatch):
        monkeypatch.setattr(
            "gitlytics.core.git_config.detect_repo_from_git_config",
            lambda start_dir=None: "acme/current-repo",
        )
        fake_fetch = MagicMock(return_value={"repositories": ["acme/current-repo"]})
        monkeypatch.setattr("gitlytics.cli.commands.fetch_traffic", fake_fetch, raising=False)
        main(["fetch", "--token", "ghp_tok", "--current"])
        assert fake_fetch.call_args.kwargs["repo_name"] == ["acme/current-repo"]
