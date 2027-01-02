# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline local view renderers and CLI command handlers for pure-Git intelligence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gitlytics.intelligence.context import build_local_context
from gitlytics.intelligence.local_git import analyze_local_repo


def render_local_view(report: dict[str, Any], output: str = "text") -> str:
    """Render a local intelligence report as deterministic text, markdown, or JSON."""
    fmt = str(output or "text").strip().lower()
    if fmt == "json":
        return json.dumps(report, indent=2, default=str)

    repo_name = str(report.get("repo_name") or report.get("view") or "repository")
    branch = str(report.get("branch") or "")
    risk_level = report.get("risk_level")
    blockers = report.get("blockers") or []
    warnings = report.get("warnings") or []
    reasons = report.get("reasons") or []
    commands = report.get("suggested_test_commands") or []

    if fmt == "markdown":
        lines = [f"## Gitlytics Local View: {repo_name}"]
        if branch:
            lines.append(f"- **Branch:** `{branch}`")
        if risk_level is not None:
            lines.append(f"- **Risk:** `{risk_level}`")
        if blockers:
            lines.append(f"- **Blockers:** {', '.join(str(b) for b in blockers)}")
        if reasons:
            lines.append("\n### Reasons")
            for r in reasons[:10]:
                lines.append(f"- {r}")
        if warnings:
            lines.append("\n### Warnings")
            for w in warnings[:10]:
                lines.append(f"- {w}")
        if commands:
            lines.append("\n### Suggested Test Commands")
            for c in commands[:10]:
                lines.append(f"- `{c}`")
        return "\n".join(lines) + "\n"

    lines = [f"Repository: {repo_name}"]
    if branch:
        lines.append(f"Branch: {branch}")
    if risk_level is not None:
        lines.append(f"Risk: {risk_level}")
    if blockers:
        lines.append("Blockers: " + ", ".join(str(b) for b in blockers))
    for r in reasons[:10]:
        lines.append(f"  - {r}")
    for w in warnings[:10]:
        lines.append(f"  ! {w}")
    for c in commands[:10]:
        lines.append(f"  test: {c}")
    return "\n".join(lines) + "\n"


def _emit_view(report: dict[str, Any], args: Any) -> int:
    want_json = bool(getattr(args, "as_json", False)) or str(getattr(args, "output", "")).lower() == "json"
    fmt = "json" if want_json else str(getattr(args, "output", "text") or "text")
    print(render_local_view(report, output=fmt), end="" if fmt != "json" else "\n")
    return 0


def _arg_files(args: Any) -> tuple[str, ...]:
    raw = getattr(args, "files", None) or getattr(args, "file", None) or ()
    if isinstance(raw, str):
        return (raw,)
    return tuple(str(f) for f in raw if str(f).strip())


def handle_context_command(args: Any) -> int:
    """CLI handler for `gitlytics context`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    report = build_local_context(
        root,
        files=_arg_files(args),
        staged=bool(getattr(args, "staged", False)),
        base_ref=getattr(args, "base_ref", None),
        budget=int(getattr(args, "budget", 4000) or 4000),
    )
    return _emit_view(report, args)


def handle_explain_risk_command(args: Any) -> int:
    """CLI handler for `gitlytics explain-risk`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    ctx = build_local_context(
        root,
        files=_arg_files(args),
        staged=bool(getattr(args, "staged", False)),
        base_ref=getattr(args, "base_ref", None),
        budget=int(getattr(args, "budget", 4000) or 4000),
    )
    report = {
        "view": "explain-risk",
        "repo_name": ctx.get("repo_name") or root.name,
        "branch": ctx.get("branch") or "",
        "risk_level": ctx.get("risk_level") or "unknown",
        "target_files": list(ctx.get("target_files") or []),
        "blockers": list(ctx.get("blockers") or []),
        "reasons": list(ctx.get("reasons") or []),
        "warnings": list(ctx.get("warnings") or []),
        "suggested_test_commands": list(ctx.get("suggested_test_commands") or []),
        "truncated": bool(ctx.get("truncated", False)),
        "budget_exceeded": bool(ctx.get("budget_exceeded", False)),
    }
    return _emit_view(report, args)


def handle_changes_command(args: Any) -> int:
    """CLI handler for `gitlytics changes`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    ctx = build_local_context(
        root,
        files=_arg_files(args),
        staged=bool(getattr(args, "staged", False)),
        base_ref=getattr(args, "base_ref", None),
        budget=int(getattr(args, "budget", 4000) or 4000),
    )
    report = {
        "view": "changes",
        "repo_name": ctx.get("repo_name") or root.name,
        "branch": ctx.get("branch") or "",
        "target_files": list(ctx.get("target_files") or []),
        "impacted_tests": list(ctx.get("impacted_tests") or []),
        "suggested_test_commands": list(ctx.get("suggested_test_commands") or []),
        "warnings": list(ctx.get("warnings") or []),
        "truncated": bool(ctx.get("truncated", False)),
        "budget_exceeded": bool(ctx.get("budget_exceeded", False)),
    }
    return _emit_view(report, args)


def handle_hotspots_command(args: Any) -> int:
    """CLI handler for `gitlytics hotspots`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    days = int(getattr(args, "days", 90) or 90)
    data = analyze_local_repo(root, days=days, allowed_root=root, include_diff_maintainability=False)
    report = {
        "view": "hotspots",
        "repo_name": data["repo_name"],
        "branch": data["branch"],
        "days": data["days"],
        "hotspots": data.get("hotspots") or [],
    }
    return _emit_view(report, args)


def handle_ownership_command(args: Any) -> int:
    """CLI handler for `gitlytics ownership`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    days = int(getattr(args, "days", 90) or 90)
    data = analyze_local_repo(root, days=days, allowed_root=root, include_diff_maintainability=False)
    report = {
        "view": "ownership",
        "repo_name": data["repo_name"],
        "branch": data["branch"],
        "days": data["days"],
        "bus_factor": data.get("bus_factor"),
        "ownership": data.get("ownership") or {},
    }
    return _emit_view(report, args)


def handle_coupling_command(args: Any) -> int:
    """CLI handler for `gitlytics coupling`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    days = int(getattr(args, "days", 90) or 90)
    data = analyze_local_repo(root, days=days, allowed_root=root, include_diff_maintainability=False)
    report = {
        "view": "coupling",
        "repo_name": data["repo_name"],
        "branch": data["branch"],
        "days": data["days"],
        "temporal_coupling": data.get("temporal_coupling") or [],
    }
    return _emit_view(report, args)


def handle_compare_command(args: Any) -> int:
    """CLI handler for `gitlytics compare`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    base_ref = getattr(args, "base_ref", None)
    head_ref = getattr(args, "head_ref", "HEAD") or "HEAD"
    from gitlytics.intelligence.release_readiness import run_local_release_check

    result = run_local_release_check(root, base=base_ref, head=head_ref)
    report = {
        "view": "compare",
        "repo_name": root.name,
        "base_ref": result.get("base_ref"),
        "head_ref": result.get("head_ref"),
        "verdict": result.get("verdict"),
        "breaking_symbol_count": result.get("breaking_symbol_count", 0),
        "changed_files_count": result.get("changed_files_count", 0),
        "summary": result.get("summary", ""),
    }
    return _emit_view(report, args)


def handle_summary_command(args: Any) -> int:
    """CLI handler for `gitlytics summary`."""
    root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    days = int(getattr(args, "days", 90) or 90)
    data = analyze_local_repo(root, days=days, allowed_root=root, include_diff_maintainability=False)
    report = {
        "view": "summary",
        "repo_name": data["repo_name"],
        "branch": data["branch"],
        "days": data["days"],
        "total_commits": data.get("total_commits", 0),
        "active_authors": data.get("active_authors", 0),
        "bus_factor": data.get("bus_factor"),
        "health_score_breakdown": data.get("health_score_breakdown"),
        "hotspots_count": len(data.get("hotspots") or []),
    }
    return _emit_view(report, args)


__all__ = [
    "handle_changes_command",
    "handle_compare_command",
    "handle_context_command",
    "handle_coupling_command",
    "handle_explain_risk_command",
    "handle_hotspots_command",
    "handle_ownership_command",
    "handle_summary_command",
    "render_local_view",
]
