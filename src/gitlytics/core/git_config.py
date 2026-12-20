# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pure-Python `.git/config` remote detector for Gitlytics CLI commands.

Walks upward from the current working directory without spawning a subprocess
so commands like `gitlytics stars`, `gitlytics report`, and `gitlytics doctor`
can infer `owner/repo` automatically inside a GitHub working tree.
"""
from __future__ import annotations

import configparser
import re
from pathlib import Path
from typing import Optional

from gitlytics.core.validation import validate_owner_repo

_GITHUB_HTTPS_RE = re.compile(
    r"^https?://(?:[^/@\s]+@)?github\.com[:/](?P<owner>[^/\s]+)/(?P<repo>[^/\s]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_GITHUB_SSH_RE = re.compile(
    r"^(?:ssh://)?git@github\.com[:/](?P<owner>[^/\s]+)/(?P<repo>[^/\s]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def parse_github_remote_url(url: str) -> Optional[str]:
    """Extract a validated 'owner/repo' slug from a GitHub HTTPS or SSH remote URL."""
    cleaned = (url or "").strip()
    if not cleaned:
        return None
    match = _GITHUB_HTTPS_RE.match(cleaned) or _GITHUB_SSH_RE.match(cleaned)
    if not match:
        return None
    owner = match.group("owner").strip()
    repo = match.group("repo").strip()
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    try:
        clean_owner, clean_repo = validate_owner_repo(owner, repo)
    except ValueError:
        return None
    return f"{clean_owner}/{clean_repo}"


def _resolve_git_config_file(start_dir: Path) -> Optional[Path]:
    """Locate the nearest `.git/config` walking upward (supports git worktrees)."""
    current = start_dir.resolve()
    for directory in (current, *current.parents):
        dot_git = directory / ".git"
        if dot_git.is_symlink():
            return None
        if dot_git.is_dir():
            cfg = dot_git / "config"
            if cfg.is_file() and not cfg.is_symlink():
                try:
                    if cfg.stat().st_size <= 65536:
                        return cfg
                except OSError:
                    return None
        elif dot_git.is_file():
            # Worktrees and submodules store a `gitdir: <path>` pointer file.
            try:
                if dot_git.stat().st_size > 4096:
                    return None
                text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return None
            if text.lower().startswith("gitdir:"):
                raw_target = text.split(":", 1)[1].strip()
                # Reject Windows UNC / network paths (including mixed-slash forms) and control chars.
                normalized_target = raw_target.replace("\\", "/")
                if not raw_target or normalized_target.startswith("//") or "\x00" in raw_target:
                    return None
                target = Path(raw_target)
                if not target.is_absolute():
                    target = (directory / target).resolve()
                else:
                    target = target.resolve()
                # Worktree config lives either in gitdir/config or commondir/config.
                for candidate in (target / "config", target.parent.parent / "config"):
                    if candidate.is_file() and not candidate.is_symlink():
                        try:
                            if candidate.stat().st_size <= 65536:
                                return candidate
                        except OSError:
                            continue
            return None
    return None


def detect_repo_from_git_config(
    start_dir: str | Path | None = None,
) -> Optional[str]:
    """Detect 'owner/repo' from `.git/config` (prefers remote 'origin')."""
    base = Path(start_dir) if start_dir is not None else Path.cwd()
    cfg_path = _resolve_git_config_file(base)
    if cfg_path is None:
        return None

    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read(cfg_path, encoding="utf-8")
    except (OSError, configparser.Error):
        return None

    # Prefer [remote "origin"], then fall back to any other GitHub remote.
    sections: list[str] = []
    if parser.has_section('remote "origin"'):
        sections.append('remote "origin"')
    for section in parser.sections():
        if section.startswith('remote "') and section not in sections:
            sections.append(section)

    for section in sections:
        url = parser.get(section, "url", fallback="").strip()
        slug = parse_github_remote_url(url)
        if slug:
            return slug
    return None
