# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Plain/non-TTY and optional interactive terminal dashboard with zero heavy core imports."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from gitlytics.intelligence.context import build_local_context
from gitlytics.intelligence.local_git import analyze_local_repo
from gitlytics.mcp.vault_tools import query_csv_vault


def _render_plain_dashboard(
    *,
    overview: dict[str, Any],
    context: dict[str, Any],
    traffic: dict[str, Any],
) -> str:
    lines: list[str] = [
        "=== Gitlytics Terminal Dashboard ===",
        "",
        "[Overview]",
        f"  Repository : {overview.get('repo_name', 'unknown')}",
        f"  Branch     : {overview.get('branch', 'unknown')}",
        f"  Commits    : {overview.get('total_commits', 0)}",
        f"  Authors    : {overview.get('active_authors', 0)}",
        f"  Bus Factor : {overview.get('bus_factor', 'n/a')}",
        "",
        "[History]",
        f"  Window Days: {overview.get('days', 90)}",
        f"  Hotspots   : {len(overview.get('hotspots') or [])}",
        "",
        "[Risk]",
        f"  Level      : {context.get('risk_level', 'low')}",
        f"  Blockers   : {len(context.get('blockers') or [])}",
        "",
        "[Tests]",
        f"  Impacted   : {len(context.get('impacted_tests') or [])}",
        f"  Commands   : {len(context.get('suggested_test_commands') or [])}",
        "",
        "[Traffic]",
        f"  Vault Files: {traffic.get('files_read', 0)}",
        f"  Vault Rows : {traffic.get('row_count', 0)}",
    ]
    return "\n".join(lines) + "\n"


def run_terminal_dashboard(
    root: Path,
    *,
    data_dir: Path | None = None,
    interactive: bool = False,
    no_color: bool = False,
    is_tty: bool | None = None,
) -> int:
    """Render an offline terminal dashboard covering Overview, History, Risk, Tests, and Traffic."""
    repo_root = Path(root).expanduser().resolve()
    resolved_tty = sys.stdout.isatty() if is_tty is None else bool(is_tty)
    _use_color = (not no_color) and (not bool(os.environ.get("NO_COLOR"))) and resolved_tty

    overview = analyze_local_repo(
        repo_root,
        days=90,
        allowed_root=repo_root,
        include_diff_maintainability=False,
    )
    # Context rebuilds history through the same Git runner, so a warm HEAD cache
    # avoids a second `git log` scan in this process.
    context = build_local_context(repo_root, budget=2000)
    traffic = (
        query_csv_vault(Path(data_dir).expanduser().resolve(), days=90, granularity="summary")
        if data_dir is not None
        else {"files_read": 0, "row_count": 0}
    )

    if interactive and resolved_tty:
        try:
            import importlib

            importlib.import_module("textual")
        except ImportError:
            print(
                'Interactive terminal extra is not installed. Install with: pip install "gitlytics[terminal]"',
                file=sys.stderr,
            )
        else:
            print(
                "Interactive TUI not yet enabled; rendering plain terminal view.",
                file=sys.stderr,
            )

    plain = _render_plain_dashboard(overview=overview, context=context, traffic=traffic)
    print(plain, end="")
    return 0


__all__ = ["run_terminal_dashboard"]
