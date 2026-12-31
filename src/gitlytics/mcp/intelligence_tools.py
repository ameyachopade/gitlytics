# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Local Git intelligence and pre-edit risk gate tool handlers for the local MCP server."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Sequence

from gitlytics.intelligence.local_git import (
    _resolve_repo_root,
    analyze_local_repo,
    get_staged_files,
)
from gitlytics.intelligence.risk_gate import evaluate_change_risk, load_local_repo_rules
from gitlytics.intelligence.scoring import calibrate_confidence

from .schemas import (
    VALID_BUCKET_FILTERS,
    VALID_LOCAL_ANALYZE_ACTIONS,
    VALID_PROFILE_MODES,
    VALID_RESPONSE_FORMATS,
    LocalMcpToolError,
    format_result,
)

_MAX_RESOURCE_BYTES = 64 * 1024
_POLICY_CANDIDATES: tuple[str, ...] = (".gitlytics.yml", ".gitlytics.yaml")
_CODEOWNERS_CANDIDATES: tuple[str, ...] = (
    ".github/CODEOWNERS",
    "CODEOWNERS",
    "docs/CODEOWNERS",
)
_AGENT_READINESS_CANDIDATES: tuple[str, ...] = (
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


def _resolve_allowed_root(allowed_root: Optional[Path]) -> Path:
    if allowed_root is not None:
        return Path(allowed_root).expanduser().resolve()
    analyze_root_raw = (os.environ.get("GITLYTICS_ANALYZE_ROOT") or "").strip()
    if analyze_root_raw:
        return Path(analyze_root_raw).expanduser().resolve()
    return Path(os.getcwd()).resolve()


def _resolve_contained_dir(path: str, allowed_root: Optional[Path]) -> tuple[Path, Path]:
    """Validate and resolve a directory strictly contained within allowed_root."""
    raw = str(path or ".").strip()
    if not raw or "\x00" in raw:
        raise LocalMcpToolError("Invalid repository path.", code="invalid_arguments")
    if raw.startswith("-"):
        raise LocalMcpToolError(
            "Repository path must not start with '-'.",
            code="invalid_arguments",
        )
    root_resolved = _resolve_allowed_root(allowed_root)
    candidate = (
        (root_resolved / raw).resolve()
        if not Path(raw).is_absolute()
        else Path(raw).expanduser().resolve()
    )
    if candidate != root_resolved and not candidate.is_relative_to(root_resolved):
        raise LocalMcpToolError(
            "Requested path is outside the allowed local workspace directory.",
            code="path_outside_workspace",
            suggestion="Pass a relative path inside the configured workspace root.",
        )
    if not candidate.exists() or not candidate.is_dir():
        raise LocalMcpToolError(
            f"Directory does not exist: {raw}",
            code="not_found",
        )
    return candidate, root_resolved


def _read_contained_file(base_dir: Path, rel_path: str, root_resolved: Path) -> Optional[str]:
    """Read a regular non-symlink file bounded by size and contained inside root_resolved."""
    target = base_dir / rel_path
    if not target.exists() or target.is_symlink() or not target.is_file():
        return None
    try:
        resolved = target.resolve()
        if not resolved.is_relative_to(root_resolved) or not resolved.is_relative_to(base_dir):
            return None
        if resolved.stat().st_size > _MAX_RESOURCE_BYTES:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def local_analyze_repo(
    *,
    path: str = ".",
    days: int = 90,
    files: Optional[Sequence[str]] = None,
    staged: bool = False,
    bucket_filter: str = "source_code",
    profile_mode: str = "auto",
    response_format: str = "concise",
    action: str = "analyze",
    base_ref: Optional[str] = None,
    head_ref: str = "HEAD",
    budget: Optional[int] = None,
    fields: Optional[Sequence[str]] = None,
    roots: Optional[Sequence[str]] = None,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Run offline Git intelligence or pre-edit behavioral risk gate with compact meta envelope."""
    if isinstance(days, bool) or not isinstance(days, int):
        raise LocalMcpToolError(
            "days must be an integer between 1 and 3650.",
            code="invalid_arguments",
        )
    if files is not None and (
        isinstance(files, (str, bytes))
        or not isinstance(files, Sequence)
        or any(not isinstance(f, str) for f in files)
    ):
        raise LocalMcpToolError(
            "files must be a list of repository-relative file path strings.",
            code="invalid_arguments",
        )
    if not isinstance(staged, bool):
        raise LocalMcpToolError(
            "staged must be a boolean.",
            code="invalid_arguments",
        )

    clean_action = (action or "analyze").strip().lower()
    if clean_action not in VALID_LOCAL_ANALYZE_ACTIONS:
        raise LocalMcpToolError(
            f"action must be one of {list(VALID_LOCAL_ANALYZE_ACTIONS)}.",
            code="invalid_arguments",
        )

    clean_bucket = (bucket_filter or "source_code").strip().lower()
    if clean_bucket not in VALID_BUCKET_FILTERS:
        raise ValueError(f"bucket_filter must be one of {list(VALID_BUCKET_FILTERS)}.")

    clean_profile = (profile_mode or "auto").strip().lower()
    if clean_profile not in VALID_PROFILE_MODES:
        raise ValueError(f"profile_mode must be one of {list(VALID_PROFILE_MODES)}.")
    profile_override = None if clean_profile == "auto" else clean_profile

    clean_format = (response_format or "concise").strip().lower()
    if clean_format not in VALID_RESPONSE_FORMATS:
        raise ValueError(f"response_format must be one of {list(VALID_RESPONSE_FORMATS)}.")

    resolved_root = _resolve_allowed_root(allowed_root)
    budget_chars: Optional[int] = None
    if budget is not None:
        if isinstance(budget, bool) or not isinstance(budget, int):
            raise LocalMcpToolError(
                "budget must be a positive integer token count.",
                code="invalid_arguments",
            )
        if budget <= 0:
            raise LocalMcpToolError(
                "Response budget must be a positive integer.",
                code="response_budget_exceeded",
            )
        budget_chars = 4 * budget

    if clean_action == "context":
        repo_dir, _ = _resolve_contained_dir(path or ".", resolved_root)
        from gitlytics.intelligence.context import build_local_context

        ctx = build_local_context(
            repo_dir,
            files=tuple(files or ()),
            staged=bool(staged),
            base_ref=base_ref,
            budget=int(budget or 4000),
        )
        ctx["meta"] = {
            "source": "local_git",
            "window_days": 90,
            "response_format": clean_format,
            "truncated": bool(ctx.get("truncated", False)),
        }
        return format_result(
            ctx,
            profile=clean_format,
            budget=budget_chars,
            fields=tuple(fields or ()),
        )

    if clean_action == "ownership":
        repo_dir, _ = _resolve_contained_dir(path or ".", resolved_root)
        report = analyze_local_repo(
            repo_dir,
            days=int(days),
            allowed_root=resolved_root,
            bucket_filter=clean_bucket,
            profile_override=profile_override,
            include_diff_maintainability=False,
        )
        payload = {
            "repo_name": report["repo_name"],
            "branch": report["branch"],
            "days": report["days"],
            "bus_factor": report.get("bus_factor"),
            "ownership": report.get("ownership") or {},
            "meta": {
                "source": "local_git",
                "window_days": int(days),
                "response_format": clean_format,
                "truncated": bool((report.get("coverage") or {}).get("truncated", False)),
            },
        }
        return format_result(payload, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))

    if clean_action == "compare":
        repo_dir, _ = _resolve_contained_dir(path or ".", resolved_root)
        from gitlytics.intelligence.release_readiness import run_local_release_check

        rel = run_local_release_check(repo_dir, base=base_ref, head=head_ref or "HEAD")
        payload = {
            "repo_name": repo_dir.name,
            "base_ref": rel.get("base_ref"),
            "head_ref": rel.get("head_ref"),
            "verdict": rel.get("verdict"),
            "breaking_symbol_count": rel.get("breaking_symbol_count", 0),
            "changed_files_count": rel.get("changed_files_count", 0),
            "summary": rel.get("summary", ""),
            "meta": {
                "source": "local_git",
                "response_format": clean_format,
                "truncated": bool((rel.get("coverage") or {}).get("truncated", False)),
            },
        }
        return format_result(payload, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))

    if clean_action == "workspace_summary":
        candidate_paths = list(roots) if roots else [path or "."]
        contained_roots: list[Path] = []
        for raw_p in candidate_paths:
            cdir, _ = _resolve_contained_dir(raw_p, resolved_root)
            contained_roots.append(cdir)
        from gitlytics.cli.workspace import analyze_workspace

        ws = analyze_workspace(tuple(contained_roots), days=int(days))
        ws["meta"] = {
            "source": "local_git",
            "window_days": int(days),
            "response_format": clean_format,
            "truncated": False,
        }
        return format_result(ws, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))

    explicit_files = [str(f).strip() for f in (files or ()) if str(f).strip()]
    risk_mode = bool(explicit_files or staged)

    report = analyze_local_repo(
        path or ".",
        days=int(days),
        allowed_root=resolved_root,
        bucket_filter=clean_bucket,
        profile_override=profile_override,
        include_diff_maintainability=(not risk_mode and clean_format == "detailed"),
    )

    coverage = report.get("coverage") or {}
    meta_envelope: dict[str, Any] = {
        "source": "local_git",
        "window_days": int(coverage.get("window_days") or report["days"]),
        "sampled_commits": int(coverage.get("sampled_items") or report["total_commits"]),
        "bots_excluded": int(coverage.get("bots_excluded") or 0),
        "truncated": bool(coverage.get("truncated", False)),
        "bucket_filter": clean_bucket,
        "profile_mode": report["profile_mode"],
        "response_format": clean_format,
    }

    if risk_mode:
        target_files = list(explicit_files)
        if staged:
            for staged_path in get_staged_files(report["path"], allowed_root=resolved_root):
                if staged_path not in target_files:
                    target_files.append(staged_path)

        rules = load_local_repo_rules(Path(report["path"]))
        findings_list = report.get("engineering_findings") or []
        confidence = (
            float(findings_list[0]["confidence"])
            if findings_list and findings_list[0].get("confidence") is not None
            else calibrate_confidence(
                sampled_items=int(coverage.get("sampled_items") or report.get("total_commits") or 0),
                enriched_ratio=float(coverage.get("enriched_ratio", 1.0)),
                truncated=bool(coverage.get("truncated", False)),
            )
        )
        risk_result = evaluate_change_risk(
            target_files,
            hotspots=report.get("hotspots") or [],
            coupling_pairs=report.get("temporal_coupling") or [],
            ownership=report.get("ownership") or {},
            repo_rules=rules,
            confidence=confidence,
            coverage=coverage,
        )
        if clean_format == "concise":
            payload = {
                "repo_name": report["repo_name"],
                "branch": report["branch"],
                **risk_result.to_concise_dict(),
                "meta": meta_envelope,
            }
        else:
            payload = {
                "repo_name": report["repo_name"],
                "branch": report["branch"],
                "profile_mode": report["profile_mode"],
                **risk_result.to_dict(),
                "meta": meta_envelope,
            }
        return format_result(payload, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))

    if clean_format == "detailed":
        payload = {
            **report,
            "meta": meta_envelope,
        }
        return format_result(payload, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))

    rework_full = report.get("rework_14d") or {}
    rework_summary = {
        "window_days": rework_full.get("window_days", 14),
        "rework_14d_pct": rework_full.get("rework_14d_pct", 0.0),
        "revert_rate_pct": rework_full.get("revert_rate_pct", 0.0),
        "rework_touches": rework_full.get("rework_touches", 0),
        "total_touches": rework_full.get("total_touches", 0),
    }
    payload = {
        "path": report["path"],
        "repo_name": report["repo_name"],
        "branch": report["branch"],
        "days": report["days"],
        "profile_mode": report["profile_mode"],
        "total_commits": report["total_commits"],
        "active_authors": report["active_authors"],
        "bus_factor": report["bus_factor"],
        "commits_per_week": report["commits_per_week"],
        "health_score_breakdown": report["health_score_breakdown"],
        "file_bucket_counts": report["file_bucket_counts"],
        "hotspots": (report.get("hotspots") or [])[:5],
        "findings": (report.get("findings") or [])[:5],
        "temporal_coupling": (report.get("temporal_coupling") or [])[:5],
        "rework_14d": rework_summary,
        "recommendations": (report.get("recommendations") or [])[:5],
        "agent_prompt": report["agent_prompt"],
        "meta": meta_envelope,
    }
    return format_result(payload, profile=clean_format, budget=budget_chars, fields=tuple(fields or ()))


def local_gate_check(
    *,
    path: str = ".",
    base_ref: Optional[str] = None,
    head_ref: Optional[str] = None,
    files: Optional[Sequence[str]] = None,
    staged: bool = False,
    mode: Optional[str] = None,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Run read-only pure-Git change-risk gate evaluation within allowed_root."""
    resolved_root = _resolve_allowed_root(allowed_root)
    repo_root = _resolve_repo_root(path or ".", resolved_root)

    from gitlytics.cli.gate import execute_gate

    exit_code, risk_payload, _markdown = execute_gate(
        repo_dir=repo_root,
        base_ref=base_ref,
        head_ref=head_ref,
        files=files,
        staged=bool(staged),
        mode=mode,
        sarif_out=None,
        step_summary=None,
        allow_env_step_summary=False,
    )
    return {
        **risk_payload,
        "exit_code": int(exit_code),
        "would_block": bool(exit_code != 0),
        "meta": {
            "source": "local_gate",
            "truncated": False,
        },
    }


def local_release_check(
    *,
    path: str = ".",
    since_tag: Optional[str] = None,
    base: Optional[str] = None,
    head: str = "HEAD",
    expected_base_sha: Optional[str] = None,
    expected_head_sha: Optional[str] = None,
    current_version: Optional[str] = None,
    suggest_version: bool = False,
    channel: Optional[str] = None,
    changelog_template: Optional[str] = None,
    exclusions: Optional[Sequence[str]] = None,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Run read-only pure-Git release readiness and breaking-symbol check within allowed_root."""
    resolved_root = _resolve_allowed_root(allowed_root)
    repo_root = _resolve_repo_root(path or ".", resolved_root)

    from gitlytics.intelligence.release_readiness import run_local_release_check

    result = run_local_release_check(
        repo_root,
        since_tag=since_tag,
        base=base,
        head=head,
        expected_base_sha=expected_base_sha,
        expected_head_sha=expected_head_sha,
    )
    if suggest_version or changelog_template:
        from gitlytics.intelligence.release_notes import (
            build_change_entries,
            build_release_notes,
            suggest_version as compute_version_suggestion,
        )

        changes = build_change_entries(result)
        suggested_ver: Optional[str] = None
        if suggest_version:
            version_info = compute_version_suggestion(
                current_version,
                changes,
                channel=channel,
            )
            result["version_suggestion"] = version_info
            suggested_ver = version_info.get("version")
        if changelog_template:
            result["changelog_template"] = changelog_template
            result["changelog"] = build_release_notes(
                changes,
                template=changelog_template,
                exclusions=exclusions,
                coverage=result.get("coverage"),
                version=suggested_ver,
            )
    return {
        **result,
        "meta": {
            "source": "local_release_check",
            "truncated": bool((result.get("coverage") or {}).get("truncated", False)),
        },
    }


def local_repo_audit(
    *,
    path: str = ".",
    days: int = 90,
    include_mermaid: bool = False,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Run read-only pure-Git repository intelligence audit within allowed_root."""
    resolved_root = _resolve_allowed_root(allowed_root)
    safe_days = max(1, min(int(days), 3650))

    from gitlytics.cli.audit import run_repo_audit

    result = run_repo_audit(
        repo_path=path or ".",
        days=safe_days,
        include_mermaid=bool(include_mermaid),
        allowed_root=resolved_root,
    )
    return {
        **result,
        "meta": {
            "source": "local_repo_audit",
            "window_days": safe_days,
            "truncated": False,
        },
    }


def local_test_impact(
    path: str = ".",
    *,
    files: Optional[Sequence[str]] = None,
    staged: bool = False,
    days: int = 90,
    max_tests: int = 50,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Map changed or staged files to impacted tests within allowed_root."""
    if isinstance(days, bool) or not isinstance(days, int) or not (1 <= days <= 3650):
        raise LocalMcpToolError(
            "days must be an integer between 1 and 3650.",
            code="invalid_arguments",
        )
    if isinstance(max_tests, bool) or not isinstance(max_tests, int) or not (1 <= max_tests <= 200):
        raise LocalMcpToolError(
            "max_tests must be an integer between 1 and 200.",
            code="invalid_arguments",
        )
    if not isinstance(staged, bool):
        raise LocalMcpToolError(
            "staged must be a boolean.",
            code="invalid_arguments",
        )
    if files is not None:
        if (
            isinstance(files, (str, bytes))
            or not isinstance(files, Sequence)
            or any(not isinstance(f, str) for f in files)
        ):
            raise LocalMcpToolError(
                "files must be a list of repository-relative file path strings.",
                code="invalid_arguments",
            )
        if len(files) > 200:
            raise LocalMcpToolError(
                "files may contain at most 200 paths.",
                code="invalid_arguments",
            )

    resolved_root = _resolve_allowed_root(allowed_root)
    try:
        repo_dir = _resolve_repo_root(path or ".", resolved_root)
    except ValueError as exc:
        msg = str(exc)
        code = (
            "path_outside_workspace"
            if "outside the allowed local workspace" in msg.lower()
            or "escapes" in msg.lower()
            or "not inside" in msg.lower()
            else "invalid_arguments"
        )
        raise LocalMcpToolError(msg, code=code) from exc

    from gitlytics.intelligence.test_impact import compute_test_impact

    result = compute_test_impact(
        repo_dir,
        files=list(files) if files is not None else None,
        staged=staged,
        days=days,
        max_tests=max_tests,
    )
    return {
        **result,
        "meta": {
            "source": "local_git",
            "window_days": days,
            "response_format": "detailed",
            "truncated": bool(result.get("truncated", False)),
        },
    }


def read_local_policy_resource(
    path: str = ".",
    *,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Read and parse .gitlytics.yml/.gitlytics.yaml safely inside allowed_root."""
    base_dir, root_resolved = _resolve_contained_dir(path, allowed_root)

    from gitlytics.intelligence.risk_gate import parse_repo_config

    found_file: Optional[str] = None
    raw_text = ""
    for candidate in _POLICY_CANDIDATES:
        content = _read_contained_file(base_dir, candidate, root_resolved)
        if content is not None:
            found_file = candidate
            raw_text = content
            break

    parsed = parse_repo_config(raw_text)
    serialized_rules = [
        rule.to_dict() if hasattr(rule, "to_dict") else dict(rule)
        for rule in (parsed.get("repo_rules") or ())
    ]
    return {
        "path": str(base_dir),
        "found": found_file is not None,
        "policy_file": found_file,
        "repo_rules": serialized_rules,
        "deny_new_cycles": bool(parsed.get("deny_new_cycles", False)),
        "forbidden_imports": list(parsed.get("forbidden_imports") or ()),
        "code_guard": dict(parsed.get("code_guard") or {}),
        "meta": {
            "source": "local_policy",
            "truncated": False,
        },
    }


def read_local_agent_readiness_resource(
    path: str = ".",
    *,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Evaluate agent readiness safely inside allowed_root without exposing raw instruction text."""
    base_dir, root_resolved = _resolve_contained_dir(path, allowed_root)

    from gitlytics.intelligence.agent_readiness import evaluate_agent_readiness

    repo_files: dict[str, str] = {}
    for candidate in _AGENT_READINESS_CANDIDATES:
        content = _read_contained_file(base_dir, candidate, root_resolved)
        if content is not None:
            repo_files[candidate] = content

    scoped_dir = base_dir / ".github" / "instructions"
    if scoped_dir.exists() and not scoped_dir.is_symlink() and scoped_dir.is_dir():
        try:
            if scoped_dir.resolve().is_relative_to(root_resolved):
                for entry in sorted(scoped_dir.iterdir()):
                    if entry.name.casefold().endswith(".instructions.md"):
                        rel = f".github/instructions/{entry.name}"
                        content = _read_contained_file(base_dir, rel, root_resolved)
                        if content is not None:
                            repo_files[rel] = content
        except OSError:
            pass

    readiness = evaluate_agent_readiness(repo_files)
    return {
        "path": str(base_dir),
        "files_detected": sorted(repo_files.keys()),
        **readiness,
        "meta": {
            "source": "local_agent_readiness",
            "truncated": False,
        },
    }


def read_local_codeowners_resource(
    path: str = ".",
    *,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Read and parse CODEOWNERS safely inside allowed_root."""
    base_dir, root_resolved = _resolve_contained_dir(path, allowed_root)

    from gitlytics.intelligence.codeowners import parse_codeowners

    found_file: Optional[str] = None
    raw_text = ""
    for candidate in _CODEOWNERS_CANDIDATES:
        content = _read_contained_file(base_dir, candidate, root_resolved)
        if content is not None:
            found_file = candidate
            raw_text = content
            break

    rules, warnings = parse_codeowners(raw_text)
    serialized_rules = [
        rule.to_dict() if hasattr(rule, "to_dict") else dict(rule)
        for rule in rules
    ]
    return {
        "path": str(base_dir),
        "found": found_file is not None,
        "codeowners_file": found_file,
        "rule_count": len(serialized_rules),
        "rules": serialized_rules,
        "warnings": list(warnings),
        "meta": {
            "source": "local_codeowners",
            "truncated": False,
        },
    }


local_repo_analyze = local_analyze_repo


__all__ = [
    "local_analyze_repo",
    "local_gate_check",
    "local_release_check",
    "local_repo_analyze",
    "local_repo_audit",
    "local_test_impact",
    "read_local_agent_readiness_resource",
    "read_local_codeowners_resource",
    "read_local_policy_resource",
]
