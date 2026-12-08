# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Compatibility re-export shim for gitlytics.intelligence.local_git."""

from __future__ import annotations

from gitlytics.intelligence.local_git import (
    _COMMIT_MARKER,
    _GIT_TIMEOUT_SECONDS,
    _MAX_COMMITS_SCANNED,
    _build_agent_prompt,
    _compute_bus_factor,
    _has_head_commit,
    _resolve_repo_root,
    _run_git,
    analyze_local_repo,
    get_staged_files,
)

__all__ = [
    "_COMMIT_MARKER",
    "_GIT_TIMEOUT_SECONDS",
    "_MAX_COMMITS_SCANNED",
    "_build_agent_prompt",
    "_compute_bus_factor",
    "_has_head_commit",
    "_resolve_repo_root",
    "_run_git",
    "analyze_local_repo",
    "get_staged_files",
]
