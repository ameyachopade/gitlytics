# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pure-Git local repository intelligence analyzer (100% offline, zero external APIs).

Runs read-only `git log` / `git rev-parse` subprocesses without a shell to compute
commit velocity, contributor share, bus factor, high-churn file hotspots, and a
copyable coding-agent remediation prompt for any local Git checkout.
"""
from __future__ import annotations

import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gitlytics.core.intelligence import build_churn_findings

_COMMIT_MARKER = "---GITLYTICS-COMMIT---"
_GIT_TIMEOUT_SECONDS = 20
_MAX_COMMITS_SCANNED = 5000
_IGNORED_LOCKFILES = frozenset({
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "bun.lock",
    "uv.lock",
    "poetry.lock",
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "go.sum",
})
_IGNORED_PATH_PREFIXES = ("dist/", "build/", "node_modules/", ".next/", "coverage/")


def _is_noisy_churn_path(rel_path: str) -> bool:
    """Filter out lockfiles and generated build artifacts from hotspot ranking."""
    norm = rel_path.replace("\\", "/").lstrip("./").lower()
    if not norm:
        return True
    basename = norm.rsplit("/", 1)[-1]
    if basename in _IGNORED_LOCKFILES:
        return True
    return any(norm.startswith(prefix) for prefix in _IGNORED_PATH_PREFIXES)


def _run_git(repo_dir: Path, args: list[str]) -> str:
    """Execute a read-only git command safely without invoking a shell."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git command timed out while inspecting repository.") from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ValueError(err or f"git {' '.join(args)} failed with exit code {proc.returncode}.")
    return proc.stdout


def _has_head_commit(repo_dir: Path) -> bool:
    """Check whether HEAD resolves without treating an unborn branch as an error."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", "--quiet", "HEAD"],
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git command timed out while inspecting repository.") from exc

    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    err = (proc.stderr or proc.stdout or "").strip()
    raise ValueError(err or f"git rev-parse --verify HEAD failed with exit code {proc.returncode}.")


def _compute_bus_factor(author_counts: list[tuple[str, int]], total_commits: int) -> int:
    """Minimum number of top contributors accounting for >= 50% of commits."""
    if total_commits <= 0 or not author_counts:
        return 0
    threshold = total_commits * 0.5
    acc = 0
    for idx, (_, count) in enumerate(author_counts, start=1):
        acc += count
        if acc >= threshold:
            return idx
    return len(author_counts)


def _build_agent_prompt(
    repo_name: str,
    days: int,
    total_commits: int,
    bus_factor: int,
    active_authors: int,
    hotspots: list[dict[str, Any]],
) -> str:
    """Synthesize a concise, concrete prompt that a coding agent can execute immediately."""
    lines = [
        f"Audit local Git repository `{repo_name}` (last {days} days: {total_commits} commits, {active_authors} contributor(s), bus factor {bus_factor}).",
    ]
    if hotspots:
        top_files = ", ".join(f"`{h['file']}` ({h['touches']} touches)" for h in hotspots[:3])
        lines.append(
            f"1. Inspect the highest-churn hotspot files ({top_files}) for tangled responsibilities, missing tests, or regression risks, and propose focused refactors."
        )
    if bus_factor <= 1 and total_commits >= 5:
        lines.append(
            "2. Document key architecture entrypoints and add automated smoke tests around critical modules to reduce single-maintainer bus-factor risk."
        )
    else:
        lines.append(
            "2. Summarize recent engineering velocity and flag any modules showing repeated bug-fix churn."
        )
    return "\n".join(lines)


def analyze_local_repo(
    repo_path: str | Path = ".",
    *,
    days: int = 90,
    max_hotspots: int = 10,
    allowed_root: Path | None = None,
) -> dict[str, Any]:
    """Analyze a local Git checkout offline and return structured engineering metrics."""
    raw = str(repo_path or ".").strip()
    if not raw or "\x00" in raw:
        raise ValueError("Invalid repository path.")
    if raw.startswith("-"):
        raise ValueError("Repository path must not start with '-'.")

    safe_days = max(1, min(int(days), 3650))
    safe_max_hotspots = max(1, min(int(max_hotspots), 50))

    if allowed_root is not None:
        root_resolved = allowed_root.expanduser().resolve()
        candidate = (root_resolved / raw).resolve() if not Path(raw).is_absolute() else Path(raw).expanduser().resolve()
        if candidate != root_resolved and not candidate.is_relative_to(root_resolved):
            raise ValueError("Requested path is outside the allowed local workspace directory.")
    else:
        candidate = Path(raw).expanduser().resolve()

    if not candidate.exists() or not candidate.is_dir():
        raise ValueError(f"Directory does not exist: {candidate}")

    # Confirm the directory is inside a valid Git working tree, then re-verify
    # containment on the resolved Git toplevel so a subdirectory inside a larger
    # parent repository cannot escape allowed_root.
    toplevel_raw = _run_git(candidate, ["rev-parse", "--show-toplevel"]).strip()
    toplevel = Path(toplevel_raw).resolve()
    if allowed_root is not None:
        if toplevel != root_resolved and not toplevel.is_relative_to(root_resolved):
            raise ValueError("Resolved Git repository root is outside the allowed local workspace directory.")
    branch = _run_git(toplevel, ["branch", "--show-current"]).strip() or "HEAD"
    try:
        is_shallow = _run_git(toplevel, ["rev-parse", "--is-shallow-repository"]).strip().lower() == "true"
    except (ValueError, RuntimeError):
        is_shallow = False

    log_output = ""
    if _has_head_commit(toplevel):
        log_output = _run_git(
            toplevel,
            [
                "-c",
                "core.quotepath=false",
                "log",
                f"--since={safe_days}.days.ago",
                f"--max-count={_MAX_COMMITS_SCANNED}",
                "--no-merges",
                f"--format={_COMMIT_MARKER}%n%H%x09%aN%x09%aI%x09%s",
                "--numstat",
            ],
        )

    author_counter: Counter[str] = Counter()
    history_commits: list[dict[str, Any]] = []
    week_counter: Counter[str] = Counter()
    total_commits = 0

    blocks = log_output.split(_COMMIT_MARKER)
    for block in blocks[1:]:
        lines = block.splitlines()
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        header_parts = lines[0].split("\t", 3)
        if len(header_parts) < 4:
            continue
        sha, author_name, iso_date, subject = header_parts
        sha = sha.strip()
        author_name = author_name.strip() or "Unknown"
        iso_date = iso_date.strip()
        subject = subject.strip()
        total_commits += 1
        author_counter[author_name] += 1

        try:
            dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
            dt = dt.astimezone(timezone.utc)
            iso = dt.isocalendar()
            week_counter[f"{iso.year}-W{iso.week:02d}"] += 1
        except ValueError:
            pass

        commit: dict[str, Any] = {
            "sha": sha,
            "short_sha": sha[:7],
            "author": author_name,
            "date": iso_date,
            "subject": subject,
        }
        parsed_files: list[dict[str, Any]] = []
        for raw_line in lines[1:]:
            if not raw_line.strip():
                continue
            parts = raw_line.split("\t", 2)
            if len(parts) == 3:
                added_raw, deleted_raw, rel_file = parts
                if _is_noisy_churn_path(rel_file):
                    continue
                if added_raw.isdigit() and deleted_raw.isdigit():
                    line_changes: int | None = int(added_raw) + int(deleted_raw)
                else:
                    line_changes = None
                parsed_files.append({"path": rel_file, "changes": line_changes})
            elif not _is_noisy_churn_path(raw_line):
                parsed_files.append({"path": raw_line, "changes": None})
        commit["files"] = parsed_files
        history_commits.append(commit)

    ranked_authors = author_counter.most_common()
    active_authors = len(ranked_authors)
    bus_factor = _compute_bus_factor(ranked_authors, total_commits)
    commits_per_week = round((total_commits / safe_days) * 7.0, 2) if safe_days > 0 else 0.0

    top_authors = [
        {
            "author": name,
            "commits": count,
            "share_pct": round((count / total_commits) * 100.0, 1) if total_commits > 0 else 0.0,
        }
        for name, count in ranked_authors[:10]
    ]
    ranked_findings = build_churn_findings(
        history_commits,
        days=safe_days,
        max_findings=max(5, safe_max_hotspots),
    )
    hotspots = [
        {"file": finding["file"], "touches": finding["touches"]}
        for finding in ranked_findings[:safe_max_hotspots]
    ]
    findings = ranked_findings[:5]
    weekly_commits = [
        {"week": wk, "commits": cnt}
        for wk, cnt in sorted(week_counter.items())
    ]

    repo_name = toplevel.name
    return {
        "path": str(toplevel),
        "repo_name": repo_name,
        "branch": branch,
        "days": safe_days,
        "total_commits": total_commits,
        "active_authors": active_authors,
        "bus_factor": bus_factor,
        "commits_per_week": commits_per_week,
        "top_authors": top_authors,
        "hotspots": hotspots,
        "findings": findings,
        "weekly_commits": weekly_commits,
        "is_shallow": is_shallow,
        "agent_prompt": _build_agent_prompt(
            repo_name=repo_name,
            days=safe_days,
            total_commits=total_commits,
            bus_factor=bus_factor,
            active_authors=active_authors,
            hotspots=hotspots,
        ),
    }
