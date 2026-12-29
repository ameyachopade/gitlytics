# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Local offline repository audit combining pure-Git intelligence modules."""

from __future__ import annotations

import ast
import json
import math
import posixpath
import secrets
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gitlytics.cli.gate import _extract_import_edges, _is_analyzable_source
from gitlytics.intelligence._git_runner import (
    DEFAULT_MAX_BLOB_BYTES,
    DEFAULT_MAX_FILES,
    normalize_repo_path,
    read_blobs_size_bounded,
    run_git_bytes,
    run_git_text,
    validate_repo_relative_path,
)
from gitlytics.intelligence.agent_readiness import evaluate_agent_readiness
from gitlytics.intelligence.ai_durability import compute_ai_durability_scorecard
from gitlytics.intelligence.architecture import (
    build_monorepo_package_graph,
    detect_god_modules,
    detect_import_cycles,
    render_architecture_mermaid,
)
from gitlytics.intelligence.classifier import classify_author, classify_file_bucket
from gitlytics.intelligence.codeowners import detect_codeowners_drift, parse_codeowners
from gitlytics.intelligence.local_git import (
    _MAX_COMMITS_SCANNED,
    _has_head_commit,
    _normalize_numstat_path,
    _resolve_repo_root,
    analyze_local_repo,
)
from gitlytics.intelligence.models import NormalizedCommit, NormalizedFileChange

_MAX_META_BYTES = 128 * 1024
_MAX_MANIFEST_FILES = 250
_WORKSPACE_MANIFEST_NAMES = frozenset(
    {
        "package.json",
        "pnpm-workspace.yaml",
        "Cargo.toml",
        "pyproject.toml",
        "go.work",
    }
)
_AGENT_FIXED_PATHS: tuple[str, ...] = (
    "AGENTS.md",
    ".github/copilot-instructions.md",
    "CLAUDE.md",
    ".claude/CLAUDE.md",
    ".github/workflows/copilot-setup-steps.yml",
    ".github/workflows/copilot-setup-steps.yaml",
    ".gitlytics.yml",
    ".gitlytics.yaml",
    "llms.txt",
    "docs/llms.txt",
    "public/llms.txt",
)
_CODEOWNERS_PATHS: tuple[str, ...] = (
    ".github/CODEOWNERS",
    "CODEOWNERS",
    "docs/CODEOWNERS",
)


def _list_tracked_paths(repo_root: Path) -> list[str]:
    proc = run_git_bytes(
        repo_root,
        ["ls-tree", "-r", "-z", "--name-only", "HEAD"],
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    paths: list[str] = []
    seen: set[str] = set()
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk:
            continue
        norm = normalize_repo_path(chunk.decode("utf-8", errors="replace"))
        if norm and norm not in seen:
            seen.add(norm)
            paths.append(norm)
    return paths


def _is_safe_tracked_path(path: str) -> bool:
    """Return True when a tracked path passes repo-relative and control-char validation."""
    try:
        validate_repo_relative_path(path)
        return True
    except ValueError:
        return False


def _read_safe_worktree_file(repo_root: Path, rel_path: str, max_bytes: int = _MAX_META_BYTES) -> str | None:
    """Read a worktree file only if it is a regular non-symlink contained in repo_root."""
    root_resolved = repo_root.resolve()
    target = root_resolved / rel_path
    if not target.exists() or target.is_symlink() or not target.is_file():
        return None
    try:
        resolved = target.resolve()
        if not resolved.is_relative_to(root_resolved):
            return None
        if resolved.stat().st_size > max_bytes:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _python_cyclomatic_complexity(source: str, rel_path: str) -> int:
    """Compute a fast static cyclomatic complexity estimate for Python source."""
    if not rel_path.endswith(".py") or not source:
        return 0
    try:
        tree = ast.parse(source, filename=rel_path)
    except (SyntaxError, ValueError, RecursionError):
        return 0

    branch_nodes = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.ExceptHandler,
        ast.With,
        ast.AsyncWith,
        ast.IfExp,
        ast.comprehension,
    )
    score = 1
    for node in ast.walk(tree):
        if isinstance(node, branch_nodes):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += max(1, len(node.values) - 1)
    return score


def _build_file_graph_metrics(
    source_files: Mapping[str, str],
    import_edges: Sequence[Mapping[str, str]],
) -> dict[str, dict[str, int]]:
    """Build per-file fan-in, fan-out, and complexity metrics for god-module detection."""
    incoming: Counter[str] = Counter()
    outgoing: Counter[str] = Counter()
    for edge in import_edges:
        src = str(edge.get("source") or "")
        dst = str(edge.get("target") or "")
        if src and dst and src != dst:
            outgoing[src] += 1
            incoming[dst] += 1

    by_file: dict[str, dict[str, int]] = {}
    for rel_path, content in source_files.items():
        by_file[rel_path] = {
            "incoming_importers": incoming.get(rel_path, 0),
            "outgoing_imports": outgoing.get(rel_path, 0),
            "cyclomatic_complexity": _python_cyclomatic_complexity(content, rel_path),
        }
    return by_file


def _collect_local_commits(repo_root: Path, *, days: int) -> list[NormalizedCommit]:
    """Collect recent non-merge local commits with random-nonce framing."""
    if not _has_head_commit(repo_root):
        return []

    nonce = secrets.token_hex(16)
    commit_marker = f"---GITLYTICS-AUDIT-COMMIT-{nonce}---"
    body_marker = f"---GITLYTICS-AUDIT-BODY-{nonce}---"
    files_marker = f"---GITLYTICS-AUDIT-FILES-{nonce}---"

    log_output = run_git_text(
        repo_root,
        [
            "-c",
            "core.quotepath=false",
            "log",
            f"--since={days}.days.ago",
            f"--max-count={_MAX_COMMITS_SCANNED}",
            "--no-merges",
            f"--format={commit_marker}%n%H%x09%aN%x09%aE%x09%aI%x09%s%n{body_marker}%n%b%n{files_marker}",
            "--numstat",
        ],
    )

    commits: list[NormalizedCommit] = []
    for block in log_output.split(commit_marker)[1:]:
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
        parts = header_lines[0].split("\t", 4)
        if len(parts) < 5:
            continue
        sha, author_name, author_email, iso_date, subject = (p.strip() for p in parts)
        author_name = author_name or "Unknown"
        full_message = f"{subject}\n\n{body_text}".strip() if body_text else subject

        parsed_files: list[NormalizedFileChange] = []
        for raw_line in files_section.splitlines():
            if not raw_line.strip():
                continue
            cols = raw_line.split("\t", 2)
            rel_raw = cols[2] if len(cols) == 3 else raw_line
            rel_path = _normalize_numstat_path(rel_raw)
            if not rel_path:
                continue
            additions: int | None = None
            deletions: int | None = None
            changes: int | None = None
            if len(cols) == 3 and cols[0].isdigit() and cols[1].isdigit():
                additions = int(cols[0])
                deletions = int(cols[1])
                changes = additions + deletions
            parsed_files.append(
                NormalizedFileChange(
                    path=rel_path,
                    additions=additions,
                    deletions=deletions,
                    changes=changes,
                    bucket=classify_file_bucket(rel_path),
                )
            )

        norm_author = classify_author(author_name, email=author_email, message=full_message)
        commits.append(
            NormalizedCommit(
                sha=sha,
                author=norm_author,
                committed_at=iso_date,
                subject=subject,
                message=full_message,
                files=tuple(parsed_files),
            )
        )
    return commits


def _build_mermaid_fallback_graph(
    import_edges: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    """Build a compact module-level graph when the repo has no monorepo workspaces."""
    if not import_edges:
        return {"nodes": [], "edges": [], "cycles": []}
    nodes: set[str] = set()
    counts: Counter[tuple[str, str]] = Counter()
    for edge in import_edges:
        src = str(edge.get("source") or "")
        dst = str(edge.get("target") or "")
        if not src or not dst or src == dst:
            continue
        src_mod = src.split("/", 1)[0] if "/" in src else src
        dst_mod = dst.split("/", 1)[0] if "/" in dst else dst
        if src_mod == dst_mod:
            src_mod, dst_mod = src, dst
        nodes.add(src_mod)
        nodes.add(dst_mod)
        counts[(src_mod, dst_mod)] += 1
    links = [{"source": a, "target": b, "count": n} for (a, b), n in sorted(counts.items())]
    return {
        "nodes": sorted(nodes),
        "edges": links,
        "cycles": detect_import_cycles(links),
    }


def run_repo_audit(
    repo_path: str | Path = ".",
    *,
    days: int = 90,
    include_mermaid: bool = False,
    allowed_root: Path | None = None,
) -> dict[str, Any]:
    """Run a comprehensive offline pure-Git intelligence audit on a local repository.

    Combines agent readiness, CODEOWNERS drift, god-module detection, monorepo
    package dependency graph, and AI durability scorecard with zero network calls.
    """
    safe_days = max(1, min(int(days), 3650))
    toplevel = _resolve_repo_root(repo_path, allowed_root)
    local_report = analyze_local_repo(
        toplevel,
        days=safe_days,
        include_diff_maintainability=False,
        allowed_root=allowed_root,
    )

    has_head = _has_head_commit(toplevel)
    tracked_paths = _list_tracked_paths(toplevel) if has_head else []

    source_files: dict[str, str] = (
        read_blobs_size_bounded(
            toplevel,
            "HEAD",
            None,
            max_blob_bytes=DEFAULT_MAX_BLOB_BYTES,
            max_files=DEFAULT_MAX_FILES,
            path_filter=_is_analyzable_source,
        )
        if has_head
        else {}
    )
    import_edges = _extract_import_edges(source_files)
    import_cycles = detect_import_cycles(import_edges)
    by_file = _build_file_graph_metrics(source_files, import_edges)

    # Read agent-readiness instruction files from HEAD plus any uncommitted worktree files.
    tracked_agent_paths = [
        p
        for p in tracked_paths
        if _is_safe_tracked_path(p)
        and (
            p.casefold() in {cand.casefold() for cand in _AGENT_FIXED_PATHS}
            or (
                p.casefold().startswith(".github/instructions/")
                and p.casefold().endswith(".instructions.md")
            )
        )
    ]
    agent_files: dict[str, str] = (
        read_blobs_size_bounded(
            toplevel,
            "HEAD",
            tracked_agent_paths,
            max_blob_bytes=_MAX_META_BYTES,
            max_files=100,
        )
        if has_head and tracked_agent_paths
        else {}
    )
    for cand in _AGENT_FIXED_PATHS:
        if cand not in agent_files:
            wt_text = _read_safe_worktree_file(toplevel, cand)
            if wt_text is not None:
                agent_files[cand] = wt_text

    agent_readiness = evaluate_agent_readiness(
        agent_files,
        cycle_count=len(import_cycles),
    )

    # Parse CODEOWNERS from HEAD (or safe worktree fallback) and evaluate ownership drift.
    codeowners_blobs = (
        read_blobs_size_bounded(
            toplevel,
            "HEAD",
            _CODEOWNERS_PATHS,
            max_blob_bytes=_MAX_META_BYTES,
            max_files=len(_CODEOWNERS_PATHS),
        )
        if has_head
        else {}
    )
    codeowners_text = ""
    for cand in _CODEOWNERS_PATHS:
        if cand in codeowners_blobs:
            codeowners_text = codeowners_blobs[cand]
            break
    if not codeowners_text:
        for cand in _CODEOWNERS_PATHS:
            wt_text = _read_safe_worktree_file(toplevel, cand)
            if wt_text:
                codeowners_text = wt_text
                break

    codeowners_rules, _ = parse_codeowners(codeowners_text)
    hotspots = list(local_report.get("hotspots") or ())
    ownership_section = local_report.get("ownership") or {}
    ownership_by_file: dict[str, Mapping[str, Any]] = {
        str(entry["file"]): entry
        for entry in (ownership_section.get("file_ownership") or ())
        if isinstance(entry, Mapping) and entry.get("file")
    }
    codeowners_drift = detect_codeowners_drift(
        codeowners_rules,
        hotspots,
        ownership_by_file,
    )

    normalized_hotspots = [
        {**h, "changes": h.get("changes", h.get("line_changes", 0))}
        if isinstance(h, Mapping)
        else h
        for h in hotspots
    ]
    god_modules = detect_god_modules(by_file, normalized_hotspots, limit=10)

    # Read workspace manifests to build the monorepo package dependency graph.
    manifest_paths = [
        p
        for p in tracked_paths
        if _is_safe_tracked_path(p) and posixpath.basename(p) in _WORKSPACE_MANIFEST_NAMES
    ][:_MAX_MANIFEST_FILES]
    workspace_manifests = (
        read_blobs_size_bounded(
            toplevel,
            "HEAD",
            manifest_paths,
            max_blob_bytes=_MAX_META_BYTES,
            max_files=_MAX_MANIFEST_FILES,
        )
        if has_head and manifest_paths
        else {}
    )
    monorepo_package_graph = build_monorepo_package_graph(
        tracked_paths,
        import_edges,
        workspace_manifests,
    )

    # Compute AI vs. human durability scorecard from local commit history.
    normalized_commits = _collect_local_commits(toplevel, days=safe_days)
    commit_changes = [
        {
            "sha": c.sha,
            "author": c.author,
            "merged": True,
            "merged_at": c.committed_at,
            "title": c.subject,
            "message": c.message,
            "files": [f.path for f in c.files],
        }
        for c in normalized_commits
    ]
    ai_durability = compute_ai_durability_scorecard(
        commit_changes,
        normalized_commits,
        ast_by_file=by_file,
    )

    result: dict[str, Any] = {
        "repo_name": local_report["repo_name"],
        "path": local_report["path"],
        "branch": local_report["branch"],
        "days": safe_days,
        "summary": {
            "total_commits": local_report["total_commits"],
            "active_authors": local_report["active_authors"],
            "bus_factor": local_report["bus_factor"],
            "agent_readiness_score": agent_readiness.get("score", 0),
            "agent_readiness_grade": agent_readiness.get("grade", "D"),
            "import_cycles_count": len(import_cycles),
            "god_modules_count": len(god_modules),
            "unowned_hotspots_count": len(codeowners_drift.get("unowned_hotspots") or ()),
            "monorepo_packages_count": len(monorepo_package_graph.get("nodes") or ()),
            "ai_durability_status": ai_durability.get("status", "insufficient_sample"),
        },
        "agent_readiness": agent_readiness,
        "codeowners_drift": codeowners_drift,
        "god_modules": god_modules,
        "monorepo_package_graph": monorepo_package_graph,
        "ai_durability": ai_durability,
        "import_cycles": import_cycles,
    }

    if include_mermaid:
        if monorepo_package_graph.get("nodes"):
            result["mermaid"] = render_architecture_mermaid(
                monorepo_package_graph,
                monorepo_package_graph.get("cycles") or [],
            )
        else:
            fallback_graph = _build_mermaid_fallback_graph(import_edges)
            result["mermaid"] = render_architecture_mermaid(
                fallback_graph,
                fallback_graph.get("cycles") or [],
            )

    return result


def render_audit_markdown(audit_result: Mapping[str, Any]) -> str:
    """Render a concise, human-readable Markdown summary for `gitlytics audit`."""
    repo_name = audit_result.get("repo_name") or "repository"
    branch = audit_result.get("branch") or "HEAD"
    days = audit_result.get("days") or 90
    summary = audit_result.get("summary") or {}
    readiness = audit_result.get("agent_readiness") or {}
    drift = audit_result.get("codeowners_drift") or {}
    god_modules = list(audit_result.get("god_modules") or ())
    pkg_graph = audit_result.get("monorepo_package_graph") or {}
    durability = audit_result.get("ai_durability") or {}

    lines = [
        f"## Gitlytics Repository Audit - {repo_name}",
        "",
        f"- **Branch:** `{branch}` | **Window:** {days} days | **Commits:** {summary.get('total_commits', 0)} | **Bus Factor:** {summary.get('bus_factor', 0)}",
        "",
        "### Agent Readiness",
        f"- **Score:** {readiness.get('score', 0)}/100 (Grade {readiness.get('grade', 'D')} - {readiness.get('label', 'Not Ready')})",
    ]
    failed_checks = [
        chk for chk in (readiness.get("checklist") or ()) if chk.get("status") != "pass"
    ]
    if failed_checks:
        for chk in failed_checks[:5]:
            lines.append(f"- Missing/Warn: {chk.get('label', chk.get('id', 'check'))}")

    lines.extend(
        [
            "",
            "### CODEOWNERS Drift",
            f"- **Unowned Hotspots:** {len(drift.get('unowned_hotspots') or ())}",
            f"- **Stale Owner Entries:** {len(drift.get('stale_owners') or ())}",
        ]
    )
    for item in (drift.get("unowned_hotspots") or ())[:5]:
        lines.append(f"- Unowned hotspot: `{item.get('file', '')}`")

    lines.extend(["", "### God Modules"])
    if god_modules:
        for mod in god_modules[:5]:
            lines.append(
                f"- `{mod['file']}` (fan-in {mod['incoming_importers']}, "
                f"fan-out {mod['outgoing_imports']}, touches {mod['touches']})"
            )
    else:
        lines.append("- None detected.")

    nodes = list(pkg_graph.get("nodes") or ())
    edges = list(pkg_graph.get("edges") or ())
    pkg_cycles = list(pkg_graph.get("cycles") or ())
    lines.extend(
        [
            "",
            "### Monorepo Package Graph",
            f"- **Workspace Packages:** {len(nodes)} | **Cross-Package Edges:** {len(edges)} | **Package Cycles:** {len(pkg_cycles)}",
        ]
    )

    ai_cohort = durability.get("ai_assisted") or {}
    human_cohort = durability.get("human_only") or {}
    lines.extend(
        [
            "",
            "### AI Durability Scorecard",
            f"- **Status:** `{durability.get('status', 'insufficient_sample')}`",
            f"- **AI-Assisted Changes:** {ai_cohort.get('pr_count', 0)} | **Human-Only Changes:** {human_cohort.get('pr_count', 0)}",
        ]
    )
    if durability.get("repo_rework_14d_pct") is not None:
        lines.append(f"- **Repo 14-Day Rework Rate:** {durability['repo_rework_14d_pct']}%")

    return "\n".join(lines) + "\n"


_MAX_BASELINE_BYTES = 5 * 1024 * 1024
_WORKSPACE_SKIP_DIRS = frozenset({"node_modules", ".venv", ".git", "__pycache__"})


def _readiness_score(audit: Mapping[str, Any]) -> int:
    for container, key in (
        (audit.get("agent_readiness"), "score"),
        (audit.get("summary"), "agent_readiness_score"),
    ):
        if isinstance(container, Mapping):
            val = container.get(key)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            if not math.isfinite(val):
                raise ValueError(f"Non-finite readiness score: {val!r}.")
            return int(val)
    return 0


def _unowned_hotspot_set(audit: Mapping[str, Any]) -> set[str]:
    drift = audit.get("codeowners_drift") or {}
    out: set[str] = set()
    for item in drift.get("unowned_hotspots") or ():
        if isinstance(item, Mapping) and item.get("file"):
            out.add(str(item["file"]))
        elif isinstance(item, str) and item:
            out.add(item)
    return out


def _god_module_set(audit: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for item in audit.get("god_modules") or ():
        if isinstance(item, Mapping) and item.get("file"):
            out.add(str(item["file"]))
        elif isinstance(item, str) and item:
            out.add(item)
    return out


def _package_cycle_set(audit: Mapping[str, Any]) -> set[str]:
    pkg_graph = audit.get("monorepo_package_graph") or {}
    out: set[str] = set()
    for cycle in pkg_graph.get("cycles") or ():
        if isinstance(cycle, (list, tuple)) and cycle:
            out.add(" -> ".join(str(node) for node in cycle))
        elif isinstance(cycle, str) and cycle:
            out.add(cycle)
    return out


def compare_audit_baseline(
    current_audit: Mapping[str, Any],
    baseline_path: str | Path,
) -> dict[str, Any]:
    """Compare a current audit result against a saved baseline JSON file."""
    raw = str(baseline_path)
    if not raw or "\x00" in raw:
        raise ValueError(f"Invalid baseline path: {baseline_path!r}.")
    bpath = Path(raw)
    if bpath.is_symlink():
        raise ValueError(f"Baseline path must not be a symlink: {baseline_path!r}.")
    if not bpath.exists() or not bpath.is_file():
        raise ValueError(f"Baseline file does not exist or is not a regular file: {baseline_path!r}.")
    try:
        size = bpath.stat().st_size
        if size > _MAX_BASELINE_BYTES:
            raise ValueError(f"Baseline file exceeds maximum size of 5 MB: {baseline_path!r}.")
        baseline_obj = json.loads(bpath.read_text(encoding="utf-8"))
    except (ValueError, OverflowError, RecursionError) as exc:
        raise ValueError(f"Invalid baseline JSON: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"Unable to read baseline file: {exc}") from exc

    if not isinstance(baseline_obj, Mapping):
        raise ValueError("Baseline JSON must contain an object.")

    cur_score = _readiness_score(current_audit)
    base_score = _readiness_score(baseline_obj)
    cur_unowned = _unowned_hotspot_set(current_audit)
    base_unowned = _unowned_hotspot_set(baseline_obj)
    cur_gods = _god_module_set(current_audit)
    base_gods = _god_module_set(baseline_obj)
    cur_cycles = _package_cycle_set(current_audit)
    base_cycles = _package_cycle_set(baseline_obj)

    new_unowned = sorted(cur_unowned - base_unowned)
    resolved_unowned = sorted(base_unowned - cur_unowned)
    new_gods = sorted(cur_gods - base_gods)
    resolved_gods = sorted(base_gods - cur_gods)
    new_cycles = sorted(cur_cycles - base_cycles)
    resolved_cycles = sorted(base_cycles - cur_cycles)
    score_delta = cur_score - base_score

    return {
        "baseline_path": str(bpath),
        "readiness_score_delta": score_delta,
        "new_unowned_hotspots": new_unowned,
        "resolved_unowned_hotspots": resolved_unowned,
        "new_god_modules": new_gods,
        "resolved_god_modules": resolved_gods,
        "new_package_cycles": new_cycles,
        "resolved_package_cycles": resolved_cycles,
        "regressed": bool(score_delta < 0 or new_unowned or new_gods or new_cycles),
    }


def run_workspace_audit(
    workspace_dir: str | Path,
    *,
    days: int = 90,
    max_repos: int = 20,
) -> dict[str, Any]:
    """Discover and audit direct child Git repositories inside a workspace directory."""
    raw = str(workspace_dir)
    if not raw or "\x00" in raw or raw.strip().startswith("-"):
        raise ValueError(f"Invalid workspace directory: {workspace_dir!r}.")
    ws_path = Path(raw)
    if not ws_path.exists() or not ws_path.is_dir():
        raise ValueError(f"Workspace directory does not exist: {workspace_dir!r}.")

    ws_resolved = ws_path.resolve()
    safe_days = max(1, min(int(days), 3650))
    cap = max(1, min(int(max_repos), 50))

    candidates: list[Path] = []
    for entry in sorted(ws_resolved.iterdir(), key=lambda p: p.name.lower()):
        if entry.name in _WORKSPACE_SKIP_DIRS:
            continue
        if entry.is_symlink():
            try:
                if not entry.resolve().is_relative_to(ws_resolved):
                    continue
            except OSError:
                continue
        if not entry.is_dir():
            continue
        git_marker = entry / ".git"
        if git_marker.is_dir() or git_marker.is_file():
            candidates.append(entry)
        if len(candidates) >= cap:
            break

    repos: list[dict[str, Any]] = []
    scores: list[int] = []
    total_unowned = 0
    total_gods = 0
    for repo_dir in candidates:
        try:
            audit_res = run_repo_audit(repo_dir, days=safe_days, allowed_root=ws_resolved)
            scores.append(_readiness_score(audit_res))
            summary = audit_res.get("summary") or {}
            total_unowned += int(summary.get("unowned_hotspots_count", 0))
            total_gods += int(summary.get("god_modules_count", 0))
            repos.append(audit_res)
        except Exception as exc:
            repos.append(
                {
                    "repo_name": repo_dir.name,
                    "repo": str(repo_dir),
                    "status": "error",
                    "error": str(exc),
                }
            )

    audited_count = len(scores)
    return {
        "workspace_dir": str(ws_resolved),
        "days": safe_days,
        "repos_audited": audited_count,
        "avg_readiness_score": round(sum(scores) / audited_count, 1) if scores else None,
        "total_unowned_hotspots": total_unowned,
        "total_god_modules": total_gods,
        "repos": repos,
    }


def run_audit(args) -> int:
    """CLI handler for `gitlytics audit`."""
    import sys

    want_json = bool(getattr(args, "as_json", False))
    want_mermaid = bool(getattr(args, "mermaid", False))
    raw_days = getattr(args, "days", 90)
    days = 90 if raw_days is None else int(raw_days)
    workspace_arg = getattr(args, "workspace", None)
    baseline_arg = getattr(args, "baseline", None)

    try:
        if workspace_arg:
            ws_result = run_workspace_audit(workspace_arg, days=days)
            if want_json:
                print(json.dumps(ws_result, indent=2))
            else:
                avg_label = (
                    "Insufficient data"
                    if ws_result["avg_readiness_score"] is None
                    else str(ws_result["avg_readiness_score"])
                )
                print(
                    f"## Gitlytics Workspace Audit\n\n"
                    f"- **Repos Audited:** {ws_result['repos_audited']} | "
                    f"**Avg Readiness:** {avg_label} | "
                    f"**Unowned Hotspots:** {ws_result['total_unowned_hotspots']} | "
                    f"**God Modules:** {ws_result['total_god_modules']}\n"
                )
            return 0

        result = run_repo_audit(
            repo_path=getattr(args, "path", ".") or ".",
            days=days,
            include_mermaid=want_mermaid,
        )
        if baseline_arg:
            result["baseline_delta"] = compare_audit_baseline(result, baseline_arg)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if want_json:
        print(json.dumps(result, indent=2))
    elif want_mermaid:
        print(result.get("mermaid", "flowchart LR"))
    else:
        print(render_audit_markdown(result), end="")
        if baseline_arg and "baseline_delta" in result:
            delta = result["baseline_delta"]
            print(
                f"\n### Baseline Delta\n"
                f"- **Readiness Delta:** {delta['readiness_score_delta']:+d}\n"
                f"- **New Unowned Hotspots:** {len(delta['new_unowned_hotspots'])}\n"
                f"- **New God Modules:** {len(delta['new_god_modules'])}\n"
                f"- **New Package Cycles:** {len(delta['new_package_cycles'])}\n"
                f"- **Regressed:** {delta['regressed']}\n",
                end="",
            )
    return 0


__all__ = [
    "compare_audit_baseline",
    "render_audit_markdown",
    "run_audit",
    "run_repo_audit",
    "run_workspace_audit",
]
