# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline local Git context builder with strict path containment and token budget caps."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Sequence

from gitlytics.intelligence._git_runner import (
    normalize_repo_path,
    run_git_bytes,
    validate_git_ref,
)
from gitlytics.intelligence.local_git import (
    _has_head_commit,
    analyze_local_repo,
    get_staged_files,
)
from gitlytics.intelligence.risk_gate import evaluate_change_risk, load_local_repo_rules
from gitlytics.intelligence.scoring import calibrate_confidence


def _is_contained_repo_file(root: Path, raw_path: str) -> str | None:
    """Validate and normalize a file path strictly contained inside root."""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text or text.startswith("-"):
        return None
    root_resolved = root.resolve()
    raw_p = Path(text)
    if raw_p.is_absolute():
        try:
            resolved = raw_p.expanduser().resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(root_resolved):
            return None
        rel = resolved.relative_to(root_resolved).as_posix()
        return normalize_repo_path(rel) or None

    norm = normalize_repo_path(text)
    if not norm or norm.startswith("..") or "/../" in f"/{norm}/":
        return None
    try:
        candidate = (root_resolved / norm).resolve()
    except OSError:
        return None
    if candidate != root_resolved and not candidate.is_relative_to(root_resolved):
        return None
    return norm


def _changed_files_from_base_ref(root: Path, base_ref: str) -> list[str]:
    clean_ref = validate_git_ref(base_ref)
    proc = run_git_bytes(
        root,
        ["-c", "core.quotepath=false", "diff", "--name-only", "-z", clean_ref, "HEAD", "--"],
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk:
            continue
        cleaned = _is_contained_repo_file(root, chunk.decode("utf-8", errors="replace"))
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _estimate_tokens(payload: Any) -> int:
    chars = len(json.dumps(payload, separators=(",", ":"), default=str))
    return max(1, math.ceil(chars / 4.0))


def build_local_context(
    root: str | Path = ".",
    *,
    files: tuple[str, ...] | Sequence[str] = (),
    staged: bool = False,
    base_ref: str | None = None,
    budget: int = 4000,
) -> dict[str, Any]:
    """Assemble a bounded offline repository context packet without executing tests or network calls."""
    repo_root = Path(root).expanduser().resolve()
    safe_budget = max(20, int(budget))
    char_cap = 4 * safe_budget

    warnings: list[str] = []
    omissions: list[str] = []
    sources: list[str] = []

    target_files: list[str] = []
    seen_files: set[str] = set()

    for raw in files or ():
        contained = _is_contained_repo_file(repo_root, str(raw))
        if contained is None:
            omissions.append(f"excluded_outside_root:{raw}")
            warnings.append(f"Excluded path outside repository root: {raw}")
            continue
        if contained not in seen_files:
            seen_files.add(contained)
            target_files.append(contained)

    has_head = _has_head_commit(repo_root)
    if not has_head:
        warnings.append("Repository has no commits yet; history and ownership signals are empty.")

    if staged and has_head:
        for staged_path in get_staged_files(repo_root, allowed_root=repo_root):
            contained = _is_contained_repo_file(repo_root, staged_path)
            if contained and contained not in seen_files:
                seen_files.add(contained)
                target_files.append(contained)

    if base_ref and has_head:
        try:
            for diff_path in _changed_files_from_base_ref(repo_root, base_ref):
                if diff_path not in seen_files:
                    seen_files.add(diff_path)
                    target_files.append(diff_path)
        except ValueError as exc:
            warnings.append(f"Could not resolve base_ref {base_ref!r}: {exc}")

    report = analyze_local_repo(
        repo_root,
        days=90,
        allowed_root=repo_root,
        include_diff_maintainability=False,
    )
    sources.append("git_history")
    coverage = dict(report.get("coverage") or {})
    if coverage.get("truncated"):
        warnings.append("Commit history was truncated by local scan bounds.")

    rules = load_local_repo_rules(repo_root)
    if rules:
        sources.append("repo_policy")

    confidence = calibrate_confidence(
        sampled_items=int(coverage.get("sampled_items") or report.get("total_commits") or 0),
        enriched_ratio=float(coverage.get("enriched_ratio", 1.0)),
        truncated=bool(coverage.get("truncated", False)),
    )

    risk = evaluate_change_risk(
        target_files,
        hotspots=report.get("hotspots") or [],
        coupling_pairs=report.get("temporal_coupling") or [],
        ownership=report.get("ownership") or {},
        repo_rules=rules,
        confidence=confidence,
        coverage=coverage,
    ).to_dict()
    sources.append("risk_gate")

    suggested_test_commands: list[str] = []
    impacted_tests: list[dict[str, Any]] = []
    if has_head and (target_files or staged):
        from gitlytics.intelligence.test_impact import compute_test_impact

        ti = compute_test_impact(
            repo_root,
            files=target_files if target_files else None,
            staged=bool(staged),
            days=90,
            max_tests=20,
        )
        sources.append("test_impact")
        impacted_tests = list(ti.get("impacted_tests") or [])
        suggested_test_commands = list(ti.get("suggested_commands") or [])
        tdg = ti.get("test_deletion_guard") or {}
        if tdg.get("triggered"):
            warnings.append(str(tdg.get("warning") or "Deleted or shrunk test files detected."))

    blockers: list[str] = []
    for mr in risk.get("matched_rules") or []:
        if isinstance(mr, dict) and mr.get("severity") in ("high", "critical", "error"):
            blockers.append(str(mr.get("reason") or mr.get("id") or "policy_rule"))
    for cyc in risk.get("new_cycles") or []:
        blockers.append(f"new_import_cycle:{cyc}")
    if risk.get("risk_level") == "high" and not blockers:
        blockers.append("high_change_risk")

    reasons: list[str] = [
        str(chk) for chk in (risk.get("guardrail_checks") or []) if str(chk).strip()
    ]
    if not reasons:
        reasons.append(f"Evaluated {len(target_files)} target file(s) with risk_level={risk.get('risk_level', 'low')}.")

    payload: dict[str, Any] = {
        "repo_name": report["repo_name"],
        "branch": report["branch"],
        "path": str(repo_root),
        "target_files": target_files,
        "risk_level": risk.get("risk_level", "low"),
        "blockers": blockers,
        "reasons": reasons,
        "sources": sources,
        "warnings": warnings,
        "omissions": omissions,
        "suggested_test_commands": suggested_test_commands,
        "impacted_tests": impacted_tests,
        "hotspots": list(report.get("hotspots") or [])[:10],
        "temporal_coupling": list(report.get("temporal_coupling") or [])[:10],
        "ownership": report.get("ownership") or {},
        "coverage": coverage,
        "token_budget": safe_budget,
        "char_cap": char_cap,
        "truncated": False,
        "budget_exceeded": False,
        "estimated_tokens": 0,
        "token_estimate_label": "estimated_tokens_conservative_4_chars_per_token",
    }

    # Include token metadata before measuring so trimming and budget_exceeded reflect the final
    # serialized payload size rather than undercounting added fields.
    def _sync_estimated_tokens() -> int:
        serialized = ""
        for _ in range(3):
            serialized = json.dumps(payload, separators=(",", ":"), default=str)
            est = max(1, math.ceil(len(serialized) / 4.0))
            if payload.get("estimated_tokens") == est:
                break
            payload["estimated_tokens"] = est
        return len(serialized)

    # Trim and drop optional fields first while keeping budget_exceeded=False. Only set
    # budget_exceeded=True and trim mandatory fields if the packet still exceeds char_cap.
    optional_collection_keys = (
        "ownership",
        "temporal_coupling",
        "hotspots",
        "impacted_tests",
        "target_files",
        "suggested_test_commands",
        "coverage",
    )
    optional_pop_order = (
        "ownership",
        "temporal_coupling",
        "hotspots",
        "impacted_tests",
        "target_files",
        "suggested_test_commands",
        "coverage",
        "token_estimate_label",
        "path",
        "branch",
        "omissions",
    )
    serialized_len = _sync_estimated_tokens()
    if serialized_len > char_cap:
        payload["truncated"] = True
        serialized_len = _sync_estimated_tokens()
        for key in optional_collection_keys:
            if serialized_len <= char_cap:
                break
            val = payload.get(key)
            if isinstance(val, list) and val:
                payload[key] = []
                payload["omissions"].append(f"trimmed:{key}")
                serialized_len = _sync_estimated_tokens()
            elif isinstance(val, dict) and val:
                payload[key] = {}
                payload["omissions"].append(f"trimmed:{key}")
                serialized_len = _sync_estimated_tokens()
        for key in optional_pop_order:
            if serialized_len <= char_cap:
                break
            if key in payload:
                payload.pop(key, None)
                serialized_len = _sync_estimated_tokens()

        if serialized_len > char_cap:
            payload["budget_exceeded"] = True
            serialized_len = _sync_estimated_tokens()
            for key in ("warnings", "reasons", "sources", "blockers"):
                while serialized_len > char_cap and isinstance(payload.get(key), list) and payload[key]:
                    payload[key] = payload[key][:-1]
                    serialized_len = _sync_estimated_tokens()
            for key in ("risk_level", "repo_name"):
                if serialized_len <= char_cap:
                    break
                if key in payload and payload[key]:
                    payload[key] = ""
                    serialized_len = _sync_estimated_tokens()
            mandatory_drop_order = (
                "token_budget",
                "char_cap",
                "risk_level",
                "repo_name",
                "warnings",
                "reasons",
                "sources",
                "blockers",
            )
            for key in mandatory_drop_order:
                if serialized_len <= char_cap:
                    break
                payload.pop(key, None)
                serialized_len = _sync_estimated_tokens()

    return payload


__all__ = ["build_local_context"]
