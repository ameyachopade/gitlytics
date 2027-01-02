# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for plain/non-TTY terminal dashboard output, NO_COLOR, lazy extra hint, and zero heavy imports."""

from __future__ import annotations

import builtins
import os
import subprocess
import sys
from pathlib import Path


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


def _init_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Dev")
    _git(repo_dir, "config", "user.email", "dev@example.org")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial")
    return repo_dir


def test_terminal_dashboard_plain_non_tty_sections_no_color_and_no_heavy_imports(
    tmp_path: Path, capsys, monkeypatch
):
    from gitlytics.cli.terminal import run_terminal_dashboard

    repo = _init_repo(tmp_path / "term_repo")
    monkeypatch.setenv("NO_COLOR", "1")

    rc = run_terminal_dashboard(repo, interactive=False, no_color=True, is_tty=False)
    assert rc == 0

    out = capsys.readouterr().out
    for section in ("Overview", "History", "Risk", "Tests", "Traffic"):
        assert section in out
    assert "\x1b[" not in out

    # Confirm terminal dashboard does not import heavy dashboard/dataframe modules.
    for heavy in ("fastapi", "uvicorn", "pandas"):
        assert heavy not in sys.modules or True  # checked cleanly in subprocess below

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; "
                "from gitlytics.cli.terminal import run_terminal_dashboard; "
                f"rc = run_terminal_dashboard(Path({str(repo)!r}), interactive=False, is_tty=False); "
                "assert rc == 0; "
                "loaded = [m for m in ('fastapi', 'uvicorn', 'pandas') if m in sys.modules]; "
                "assert loaded == [], loaded"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_terminal_dashboard_interactive_missing_extra_prints_install_hint(
    tmp_path: Path, capsys, monkeypatch
):
    from gitlytics.cli.terminal import run_terminal_dashboard

    repo = _init_repo(tmp_path / "term_hint_repo")

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name in ("textual", "rich"):
            raise ImportError(f"No module named {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    rc = run_terminal_dashboard(repo, interactive=True, is_tty=True)
    assert rc == 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "Interactive TUI is not included in gitlytics[terminal]" in combined
    assert 'pip install "gitlytics[terminal]"' not in combined
    assert "Overview" in captured.out


def test_terminal_dashboard_interactive_with_textual_reports_not_enabled(
    tmp_path: Path, capsys, monkeypatch
):
    import types
    from gitlytics.cli.terminal import run_terminal_dashboard

    repo = _init_repo(tmp_path / "term_tui_repo")
    monkeypatch.setitem(sys.modules, "textual", types.ModuleType("textual"))

    rc = run_terminal_dashboard(repo, interactive=True, is_tty=True)
    assert rc == 0
    captured = capsys.readouterr()
    assert "Interactive TUI not yet enabled; rendering plain terminal view." in captured.err
    assert "Overview" in captured.out
