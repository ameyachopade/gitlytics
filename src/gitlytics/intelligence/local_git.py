# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pure-Git local repository intelligence analyzer (100% offline, zero external APIs).

Runs read-only `git log` / `git rev-parse` subprocesses without a shell to compute
5-bucket file classification, behavioral hotspots, temporal coupling, 14-day rework,
local diff maintainability, contributor ownership, unified 4-pillar health scoring,
working agreements, deterministic recommendations, and coding-agent fix prompts.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .classifier import classify_author, classify_file_bucket, detect_profile_mode
from .diff_metrics import analyze_local_diff_maintainability
from .hotspots import (
    build_churn_findings,
    compute_14d_rework_rate,
    compute_temporal_coupling,
)
from .models import (
    CoverageEnvelope,
    EngineeringFinding,
    EvidenceReference,
    NormalizedCommit,
    NormalizedFileChange,
    ProfileMode,
)
from .ownership import compute_ownership_metrics
from .scoring import (
    build_deterministic_recommendations,
    calibrate_confidence,
    compute_unified_health_score,
    evaluate_working_agreements,
)

_COMMIT_MARKER = "---GITLYTICS-COMMIT---"
_BODY_MARKER = "---GITLYTICS-BODY---"
_FILES_MARKER = "---GITLYTICS-FILES---"
_GIT_TIMEOUT_SECONDS = 20
_MAX_COMMITS_SCANNED = 5000
_BRACE_RENAME_RE = re.compile(r"^(?P<prefix>.*)\{(?P<old>[^{}]*) => (?P<new>[^{}]*)\}(?P<suffix>.*)$")


def _normalize_numstat_path(raw_path: str) -> str:
    """Resolve git --numstat rename syntax (e.g. src/{old.py => new.py}) to destination path."""
    cleaned = raw_path.strip()
    match = _BRACE_RENAME_RE.match(cleaned)
    if match:
        combined = f"{match.group('prefix')}{match.group('new')}{match.group('suffix')}"
        return combined.replace("//", "/")
    if " => " in cleaned:
        return cleaned.split(" => ", 1)[1].strip()
    return cleaned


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


def _resolve_repo_root(repo_path: str | Path, allowed_root: Path | None) -> Path:
    """Validate path safety, enforce allowed_root containment, and resolve Git toplevel."""
    raw = str(repo_path or ".").strip()
    if not raw or "\x00" in raw:
        raise ValueError("Invalid repository path.")
    if raw.startswith("-"):
        raise ValueError("Repository path must not start with '-'.")

    root_resolved: Path | None = None
    if allowed_root is not None:
        root_resolved = allowed_root.expanduser().resolve()
        candidate_raw = (
            (root_resolved / raw).resolve()
            if not Path(raw).is_absolute()
            else Path(raw).expanduser().resolve()
        )
        # Normalize and verify prefix containment explicitly so path traversal
        # cannot escape allowed_root on any platform.
        root_norm = os.path.normpath(str(root_resolved))
        cand_norm = os.path.normpath(str(candidate_raw))
        if cand_norm != root_norm and not cand_norm.startswith(root_norm + os.sep):
            raise ValueError("Requested path is outside the allowed local workspace directory.")
        candidate = Path(cand_norm)
    else:
        candidate = Path(raw).expanduser().resolve()

    if not candidate.exists() or not candidate.is_dir():
        raise ValueError(f"Directory does not exist: {candidate}")

    # Re-verify containment on the resolved Git toplevel, git-dir, and git-common-dir
    # so a subdirectory or .git pointer file cannot escape allowed_root.
    toplevel_raw = _run_git(candidate, ["rev-parse", "--show-toplevel"]).strip()
    toplevel = Path(toplevel_raw).resolve()
    if root_resolved is not None:
        if toplevel != root_resolved and not toplevel.is_relative_to(root_resolved):
            raise ValueError(
                "Resolved Git repository root is outside the allowed local workspace directory."
            )
        for git_flag in ("--git-dir", "--git-common-dir"):
            raw_dir = _run_git(candidate, ["rev-parse", "--path-format=absolute", git_flag]).strip()
            resolved_dir = Path(raw_dir).resolve()
            if resolved_dir != root_resolved and not resolved_dir.is_relative_to(root_resolved):
                raise ValueError(
                    "Resolved Git metadata directory is outside the allowed local workspace directory."
                )
    return toplevel


def get_staged_files(
    repo_path: str | Path = ".",
    *,
    allowed_root: Path | None = None,
) -> list[str]:
    """Return repository-relative staged file paths via `git diff --cached --name-only`."""
    toplevel = _resolve_repo_root(repo_path, allowed_root)
    output = _run_git(
        toplevel,
        ["-c", "core.quotepath=false", "diff", "--cached", "--name-only"],
    )
    return [line.strip().replace("\\", "/") for line in output.splitlines() if line.strip()]


def _inspect_local_oss_readiness(toplevel: Path) -> dict[str, Any]:
    """Evaluate offline OSS readiness signals directly from working-tree files."""
    has_readme = any(
        (toplevel / name).is_file()
        for name in ("README.md", "README.rst", "README.txt", "README")
    )
    has_license = any(
        (toplevel / name).is_file()
        for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")
    )
    has_security = any(
        (toplevel / name).is_file()
        for name in ("SECURITY.md", ".github/SECURITY.md")
    )
    has_contributing = any(
        (toplevel / name).is_file()
        for name in ("CONTRIBUTING.md", ".github/CONTRIBUTING.md")
    )
    workflows_dir = toplevel / ".github" / "workflows"
    has_ci = (
        (workflows_dir.is_dir() and any(workflows_dir.glob("*.y*ml")))
        or (toplevel / ".gitlab-ci.yml").is_file()
    )
    has_tests = any(
        (toplevel / name).is_dir()
        for name in ("tests", "test", "__tests__", "spec")
    )
    checks = {
        "readme": has_readme,
        "license": has_license,
        "security_policy": has_security,
        "contributing_guide": has_contributing,
        "ci_workflows": has_ci,
        "test_suite": has_tests,
    }
    passed = sum(1 for ok in checks.values() if ok)
    total = len(checks)
    return {
        "checks": checks,
        "passed_checks": passed,
        "total_checks": total,
        "readiness_pct": round(passed / total * 100.0, 1) if total else 0.0,
    }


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
    coupling_count: int = 0,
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
    if coupling_count > 0:
        lines.append(
            f"2. Review {coupling_count} temporally coupled file pair(s) so future edits do not miss co-changing modules."
        )
    elif bus_factor <= 1 and total_commits >= 5:
        lines.append(
            "2. Document key architecture entrypoints and add automated smoke tests around critical modules to reduce single-maintainer bus-factor risk."
        )
    else:
        lines.append(
            "2. Summarize recent engineering velocity and flag any modules showing repeated bug-fix churn."
        )
    return "\n".join(lines)


def analyze_local_repo(
    path: str | Path = ".",
    *,
    days: int = 90,
    max_hotspots: int = 10,
    allowed_root: Path | None = None,
    bucket_filter: str = "source_code",
    profile_override: ProfileMode | None = None,
    include_diff_maintainability: bool = True,
    repo_path: str | Path | None = None,
) -> dict[str, Any]:
    """Analyze a local Git checkout offline and return upgraded engineering intelligence."""
    target_path = repo_path if repo_path is not None else path
    safe_days = max(1, min(int(days), 3650))
    safe_max_hotspots = max(1, min(int(max_hotspots), 50))
    toplevel = _resolve_repo_root(target_path, allowed_root)

    branch = _run_git(toplevel, ["branch", "--show-current"]).strip() or "HEAD"
    try:
        is_shallow = (
            _run_git(toplevel, ["rev-parse", "--is-shallow-repository"]).strip().lower() == "true"
        )
    except (ValueError, RuntimeError):
        is_shallow = False

    import secrets

    nonce = secrets.token_hex(16)
    commit_marker = f"{_COMMIT_MARKER}{nonce}---"
    body_marker = f"{_BODY_MARKER}{nonce}---"
    files_marker = f"{_FILES_MARKER}{nonce}---"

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
                f"--format={commit_marker}%n%H%x09%aN%x09%aE%x09%aI%x09%s%n{body_marker}%n%b%n{files_marker}",
                "--numstat",
            ],
        )

    author_counter: Counter[str] = Counter()
    week_counter: Counter[str] = Counter()
    normalized_commits: list[NormalizedCommit] = []
    bucket_distinct_files: dict[str, set[str]] = {
        "source_code": set(),
        "tests": set(),
        "docs": set(),
        "config_manifest": set(),
        "generated_vendor": set(),
    }
    latest_commit_dt: datetime | None = None

    blocks = log_output.split(commit_marker)
    for block in blocks[1:]:
        body_split = block.split(body_marker, 1)
        if len(body_split) != 2:
            continue
        header_section, rest = body_split
        files_split = rest.split(files_marker, 1)
        body_text = files_split[0].strip() if len(files_split) == 2 else ""
        files_section = files_split[1] if len(files_split) == 2 else ""

        header_lines = [ln for ln in header_section.splitlines() if ln.strip()]
        if not header_lines:
            continue
        header_parts = header_lines[0].split("\t", 4)
        if len(header_parts) < 5:
            continue
        sha, author_name, author_email, iso_date, subject = header_parts
        sha = sha.strip()
        author_name = author_name.strip() or "Unknown"
        author_email = author_email.strip()
        iso_date = iso_date.strip()
        subject = subject.strip()
        full_message = f"{subject}\n\n{body_text}".strip() if body_text else subject

        author_counter[author_name] += 1
        try:
            dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
            dt = dt.astimezone(timezone.utc)
            iso = dt.isocalendar()
            week_counter[f"{iso.year}-W{iso.week:02d}"] += 1
            if latest_commit_dt is None or dt > latest_commit_dt:
                latest_commit_dt = dt
        except ValueError:
            pass

        parsed_file_changes: list[NormalizedFileChange] = []
        for raw_line in files_section.splitlines():
            if not raw_line.strip():
                continue
            parts = raw_line.split("\t", 2)
            if len(parts) == 3:
                added_raw, deleted_raw, rel_raw = parts
                rel_file = _normalize_numstat_path(rel_raw)
                if not rel_file:
                    continue
                if added_raw.isdigit() and deleted_raw.isdigit():
                    additions: int | None = int(added_raw)
                    deletions: int | None = int(deleted_raw)
                    line_changes: int | None = additions + deletions
                else:
                    additions = None
                    deletions = None
                    line_changes = None
            else:
                rel_file = _normalize_numstat_path(raw_line)
                if not rel_file:
                    continue
                additions = None
                deletions = None
                line_changes = None

            bucket = classify_file_bucket(rel_file)
            bucket_distinct_files[bucket].add(rel_file)
            parsed_file_changes.append(
                NormalizedFileChange(
                    path=rel_file,
                    additions=additions,
                    deletions=deletions,
                    changes=line_changes,
                    bucket=bucket,
                )
            )

        norm_author = classify_author(author_name, email=author_email, message=full_message)
        normalized_commits.append(
            NormalizedCommit(
                sha=sha,
                author=norm_author,
                committed_at=iso_date,
                subject=subject,
                message=full_message,
                files=tuple(parsed_file_changes),
            )
        )

    total_commits = len(normalized_commits)
    truncated = total_commits >= _MAX_COMMITS_SCANNED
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

    profile_mode = detect_profile_mode(normalized_commits, override=profile_override)
    ranked_findings = build_churn_findings(
        normalized_commits,
        days=safe_days,
        max_findings=max(5, safe_max_hotspots),
        bucket_filter=bucket_filter,
    )
    hotspots = [
        {
            "file": finding["file"],
            "file_bucket": finding["file_bucket"],
            "touches": finding["touches"],
            "line_changes": finding["line_changes"],
            "rework_14d_pct": finding["rework_14d_pct"],
        }
        for finding in ranked_findings[:safe_max_hotspots]
    ]
    findings = ranked_findings[:5]

    coupling_pairs = compute_temporal_coupling(
        normalized_commits,
        bucket_filter=bucket_filter,
    )
    rework_14d = compute_14d_rework_rate(
        normalized_commits,
        window_days=14,
        bucket_filter=bucket_filter,
    )
    diff_maintainability = (
        analyze_local_diff_maintainability(toplevel, days=safe_days)
        if include_diff_maintainability
        else None
    )

    now_utc = datetime.now(timezone.utc)
    ownership_raw = compute_ownership_metrics(
        normalized_commits,
        now_utc=now_utc,
        hotspot_paths=[h["file"] for h in hotspots],
        profile_mode=profile_mode,
        bucket_filter=bucket_filter,
    )
    ownership_findings: list[EngineeringFinding] = list(ownership_raw["findings"])
    ownership_dict = {
        **ownership_raw,
        "findings": [f.to_dict() for f in ownership_findings],
    }

    oss_readiness = _inspect_local_oss_readiness(toplevel)
    days_since_last_commit = (
        max(0, int((now_utc - latest_commit_dt).total_seconds() // 86400))
        if latest_commit_dt is not None
        else None
    )

    stability_stats: dict[str, Any] = {
        "total_commits": total_commits,
        "rework_14d_pct": rework_14d["rework_14d_pct"] if total_commits > 0 else None,
        "revert_rate_pct": rework_14d["revert_rate_pct"] if total_commits > 0 else None,
        "copy_pasted_block_pct": (
            diff_maintainability["copy_pasted_block_pct"]
            if diff_maintainability and diff_maintainability["lines_added"] > 0
            else None
        ),
    }
    activity_stats: dict[str, Any] = {
        "commits_in_window": total_commits if total_commits > 0 else None,
        "commits_per_week": commits_per_week if total_commits > 0 else None,
        "days_since_last_commit": days_since_last_commit,
    }
    health_breakdown = compute_unified_health_score(
        profile_mode=profile_mode,
        ci_stats={},
        pr_stats={},
        ownership_stats=ownership_raw,
        stability_stats=stability_stats,
        oss_readiness=oss_readiness,
        activity_stats=activity_stats,
    )

    agreement_metrics: dict[str, Any] = {
        "rework_14d_pct": rework_14d["rework_14d_pct"] if total_commits > 0 else None,
        "oss_readiness_pct": oss_readiness["readiness_pct"],
        "bus_factor": ownership_raw["bus_factor"] if total_commits > 0 else None,
        "days_since_last_commit": days_since_last_commit,
    }
    working_agreements = evaluate_working_agreements(agreement_metrics, profile_mode)

    confidence = calibrate_confidence(
        sampled_items=total_commits,
        enriched_ratio=1.0,
        truncated=truncated or is_shallow,
    )

    engineering_findings: list[EngineeringFinding] = []
    for churn in findings[:5]:
        top_evidence = tuple(
            EvidenceReference(
                kind="commit",
                label=c["short_sha"] or c["sha"][:7],
                ref=c["sha"],
                detail=c["subject"],
            )
            for c in (churn.get("commits") or [])[:3]
        )
        severity = (
            "high"
            if churn["touches"] >= 8 and churn["rework_14d_pct"] >= 40.0
            else ("medium" if churn["touches"] >= 4 else "low")
        )
        engineering_findings.append(
            EngineeringFinding(
                id=churn["id"],
                kind="churn_hotspot",
                severity=severity,
                title=f"Churn hotspot in {churn['file']}",
                summary=(
                    f"{churn['file']} changed in {churn['touches']} commits "
                    f"(14d rework {churn['rework_14d_pct']:.1f}%)."
                ),
                confidence=confidence,
                why_it_matters=churn["why_it_matters"],
                file=churn["file"],
                file_bucket=churn["file_bucket"],
                evidence=top_evidence,
                metrics={
                    "touches": churn["touches"],
                    "line_changes": churn["line_changes"],
                    "rework_14d_pct": churn["rework_14d_pct"],
                },
            )
        )

    for pair in coupling_pairs[:5]:
        engineering_findings.append(
            EngineeringFinding(
                id=f"temporal_coupling:{pair.file_a}<>{pair.file_b}",
                kind="temporal_coupling",
                severity="high" if pair.coupling_ratio >= 0.70 else "medium",
                title=f"Temporal coupling: {pair.file_a} and {pair.file_b}",
                summary=(
                    f"{pair.file_a} and {pair.file_b} changed together in {pair.shared_commits} "
                    f"commits ({round(pair.coupling_ratio * 100.0, 1)}% coupling)."
                ),
                confidence=confidence,
                file=pair.file_a,
                file_bucket=pair.bucket_a,
                evidence=(
                    EvidenceReference(kind="file", label=pair.file_a, ref=pair.file_a),
                    EvidenceReference(kind="file", label=pair.file_b, ref=pair.file_b),
                ),
                metrics=pair.to_dict(),
            )
        )

    engineering_findings.extend(ownership_findings)

    if diff_maintainability and diff_maintainability["copy_pasted_block_pct"] >= 15.0:
        engineering_findings.append(
            EngineeringFinding(
                id="maintainability:copy-paste",
                kind="copy_paste_duplication",
                severity="medium",
                title="Elevated duplicated code blocks in recent diffs",
                summary=(
                    f"{diff_maintainability['copy_pasted_block_pct']:.1f}% of added lines matched "
                    "repeated 5-line blocks across analyzed commits."
                ),
                confidence=confidence,
                why_it_matters=(
                    "Copy-pasted logic multiplies bug-fix effort because fixes must be applied in "
                    "multiple places."
                ),
                how_to_fix="Extract repeated helper logic into a shared module with unit tests.",
                metrics=diff_maintainability,
            )
        )

    repo_name = toplevel.name
    recommendations = build_deterministic_recommendations(
        engineering_findings,
        repo_name=repo_name,
    )

    caveats: list[str] = []
    if is_shallow:
        caveats.append("Shallow Git clone detected; commit velocity and bus factor reflect available history only.")
    if truncated:
        caveats.append(f"Commit scan capped at {_MAX_COMMITS_SCANNED} non-merge commits.")

    coverage = CoverageEnvelope(
        window_days=safe_days,
        sampled_items=total_commits,
        enriched_ratio=1.0,
        truncated=truncated or is_shallow,
        bots_excluded=int(ownership_raw["bots_excluded"]),
        source_limits=(f"max_commits={_MAX_COMMITS_SCANNED}", "offline_local_git"),
        caveats=tuple(caveats),
    )

    weekly_commits = [
        {"week": wk, "commits": cnt} for wk, cnt in sorted(week_counter.items())
    ]
    file_bucket_counts = {
        bucket: len(paths) for bucket, paths in bucket_distinct_files.items()
    }

    return {
        "path": str(toplevel),
        "repo_name": repo_name,
        "branch": branch,
        "days": safe_days,
        "profile_mode": profile_mode,
        "bucket_filter": bucket_filter,
        "total_commits": total_commits,
        "active_authors": active_authors,
        "bus_factor": bus_factor,
        "commits_per_week": commits_per_week,
        "top_authors": top_authors,
        "hotspots": hotspots,
        "findings": findings,
        "file_bucket_counts": file_bucket_counts,
        "health_score_breakdown": health_breakdown.to_dict(),
        "temporal_coupling": [pair.to_dict() for pair in coupling_pairs],
        "rework_14d": rework_14d,
        "diff_maintainability": diff_maintainability,
        "ownership": ownership_dict,
        "working_agreements": [wa.to_dict() for wa in working_agreements],
        "engineering_findings": [ef.to_dict() for ef in engineering_findings],
        "recommendations": recommendations,
        "coverage": coverage.to_dict(),
        "weekly_commits": weekly_commits,
        "is_shallow": is_shallow,
        "agent_prompt": _build_agent_prompt(
            repo_name=repo_name,
            days=safe_days,
            total_commits=total_commits,
            bus_factor=bus_factor,
            active_authors=active_authors,
            hotspots=hotspots,
            coupling_count=len(coupling_pairs),
        ),
    }


__all__ = [
    "analyze_local_repo",
    "get_staged_files",
]
