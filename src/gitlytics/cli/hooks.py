# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Native coding-agent hook installer, remover, and bounded offline pre-edit risk check."""

from __future__ import annotations

import json
import posixpath
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gitlytics.cli.agent_adapters import (
    _atomic_write_text,
    _backup_once,
    _read_json_object,
)
from gitlytics.intelligence.risk_gate import (
    _normalize_rel_path,
    glob_matches_path,
    load_local_repo_config,
)

SUPPORTED_HOOK_AGENTS: tuple[str, ...] = ("claude", "codex", "cursor")
HOOK_MARKER = "gitlytics hook check"
_CANONICAL_HOOK_COMMANDS = frozenset({HOOK_MARKER, f"{HOOK_MARKER} --blocking"})

_VALID_SCOPES = frozenset({"project", "user"})
_MAX_STDIN_BYTES = 256 * 1024
_MAX_CHURN_COMMITS = 200
_HOT_FILE_THRESHOLD = 5
_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_TEST_FILE_PARTS = frozenset({"tests", "test", "__tests__", "spec", "specs"})

_AGENT_SPECS: dict[str, dict[str, str]] = {
    "claude": {
        "rel_path": ".claude/settings.json",
        "event": "PreToolUse",
        "matcher": "Edit|Write|MultiEdit",
    },
    "codex": {
        "rel_path": ".codex/hooks.json",
        "event": "PreToolUse",
        "matcher": "Edit|Write",
    },
    "cursor": {
        "rel_path": ".cursor/hooks.json",
        "event": "afterFileEdit",
        "matcher": "",
    },
}


def _resolve_agents(agent: str) -> list[str]:
    clean = str(agent or "").strip().lower()
    if clean == "all":
        return list(SUPPORTED_HOOK_AGENTS)
    if clean in SUPPORTED_HOOK_AGENTS:
        return [clean]
    valid = ", ".join((*SUPPORTED_HOOK_AGENTS, "all"))
    raise ValueError(f"Unsupported hook agent {agent!r}. Expected one of: {valid}.")


def _resolve_scope(scope: str) -> str:
    clean = str(scope or "project").strip().lower()
    if clean not in _VALID_SCOPES:
        raise ValueError(f"Invalid scope {scope!r}. Expected 'project' or 'user'.")
    return clean


def _config_base_and_path(
    agent: str,
    scope: str,
    *,
    cwd: Path | None = None,
    home: Path | None = None,
) -> tuple[Path, Path]:
    base_raw = Path(cwd) if (scope == "project" and cwd is not None) else (
        Path.cwd() if scope == "project" else (Path(home) if home is not None else Path.home())
    )
    base_resolved = base_raw.expanduser().resolve()
    rel = _AGENT_SPECS[agent]["rel_path"]
    return base_resolved, base_resolved / rel


def _is_safe_config_target(base_root: Path, target_path: Path) -> tuple[bool, str | None]:
    """Refuse symlinked config files, parent dirs, or backup files unconditionally."""
    base_resolved = base_root.resolve()
    parent = target_path.parent
    bak_path = target_path.with_name(f"{target_path.name}.gitlytics.bak")
    try:
        if parent.is_symlink():
            return False, f"Refusing symlink directory {parent}."
        if target_path.is_symlink():
            return False, f"Refusing symlink config file {target_path}."
        if bak_path.is_symlink():
            return False, f"Refusing symlink backup file {bak_path}."
        if not target_path.resolve().is_relative_to(base_resolved):
            return False, f"Refusing config path {target_path} outside {base_resolved}."
    except OSError as exc:
        return False, f"Could not verify config path safety for {target_path}: {exc}"
    return True, None


def _hook_command(blocking: bool) -> str:
    return f"{HOOK_MARKER} --blocking" if blocking else HOOK_MARKER


def _entry_contains_marker(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    direct_cmd = entry.get("command")
    if isinstance(direct_cmd, str) and direct_cmd.strip() in _CANONICAL_HOOK_COMMANDS:
        return True
    nested = entry.get("hooks")
    if isinstance(nested, list):
        return any(
            isinstance(sub, Mapping)
            and str(sub.get("command") or "").strip() in _CANONICAL_HOOK_COMMANDS
            for sub in nested
        )
    return False


def _install_single_agent(
    agent: str,
    *,
    scope: str,
    dry_run: bool,
    blocking: bool,
    cwd: Path | None,
    home: Path | None,
) -> dict[str, Any]:
    spec = _AGENT_SPECS[agent]
    base_root, config_path = _config_base_and_path(agent, scope, cwd=cwd, home=home)
    safe, reason = _is_safe_config_target(base_root, config_path)
    if not safe:
        return {"agent": agent, "status": "skipped", "path": str(config_path), "detail": reason or "Unsafe path."}

    data, err = _read_json_object(config_path)
    if data is None:
        return {"agent": agent, "status": "manual", "path": str(config_path), "detail": err or "Invalid JSON."}

    hooks_obj = data.get("hooks")
    if hooks_obj is None:
        hooks_obj = {}
        data["hooks"] = hooks_obj
    elif not isinstance(hooks_obj, dict):
        return {
            "agent": agent,
            "status": "manual",
            "path": str(config_path),
            "detail": f"Existing 'hooks' key in {config_path} is not a JSON object; leaving untouched.",
        }

    event_key = spec["event"]
    existing_list = hooks_obj.get(event_key)
    if existing_list is None:
        existing_list = []
        hooks_obj[event_key] = existing_list
    elif not isinstance(existing_list, list):
        return {
            "agent": agent,
            "status": "manual",
            "path": str(config_path),
            "detail": f"Existing 'hooks.{event_key}' key in {config_path} is not a JSON array; leaving untouched.",
        }

    cmd_str = _hook_command(blocking)
    if agent == "cursor":
        desired_entry: dict[str, Any] = {"command": cmd_str}
        version_changed = "version" not in data
        data.setdefault("version", 1)
    else:
        desired_entry = {
            "matcher": spec["matcher"],
            "hooks": [{"type": "command", "command": cmd_str}],
        }
        version_changed = False

    match_indices = [
        idx for idx, entry in enumerate(existing_list) if _entry_contains_marker(entry)
    ]

    if match_indices:
        first_idx = match_indices[0]
        has_duplicates = len(match_indices) > 1
        if not has_duplicates and existing_list[first_idx] == desired_entry and not version_changed:
            return {
                "agent": agent,
                "status": "unchanged",
                "path": str(config_path),
                "detail": f"Gitlytics hook already configured in {config_path}.",
            }
        existing_list[first_idx] = desired_entry
        if has_duplicates:
            dup_set = set(match_indices[1:])
            hooks_obj[event_key] = [
                entry for idx, entry in enumerate(existing_list) if idx not in dup_set
            ]
        status = "updated"
    else:
        existing_list.append(desired_entry)
        status = "added"

    if dry_run:
        verb = "add" if status == "added" else "update" if status == "updated" else status
        return {
            "agent": agent,
            "status": status,
            "path": str(config_path),
            "detail": f"[dry-run] Would {verb} Gitlytics hook in {config_path}.",
        }

    _backup_once(config_path)
    _atomic_write_text(config_path, json.dumps(data, indent=2) + "\n")
    return {
        "agent": agent,
        "status": status,
        "path": str(config_path),
        "detail": f"{status.capitalize()} Gitlytics hook in {config_path}.",
    }


def install_hooks(
    agent: str,
    *,
    scope: str = "project",
    dry_run: bool = False,
    blocking: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    """Install or update Gitlytics coding-agent hooks atomically and idempotently."""
    clean_scope = _resolve_scope(scope)
    agents = _resolve_agents(agent)
    return [
        _install_single_agent(
            name,
            scope=clean_scope,
            dry_run=dry_run,
            blocking=blocking,
            cwd=cwd,
            home=home,
        )
        for name in agents
    ]


def _remove_single_agent(
    agent: str,
    *,
    scope: str,
    dry_run: bool,
    cwd: Path | None,
    home: Path | None,
) -> dict[str, Any]:
    spec = _AGENT_SPECS[agent]
    base_root, config_path = _config_base_and_path(agent, scope, cwd=cwd, home=home)
    safe, reason = _is_safe_config_target(base_root, config_path)
    if not safe:
        return {"agent": agent, "status": "skipped", "path": str(config_path), "detail": reason or "Unsafe path."}

    if not config_path.exists():
        return {
            "agent": agent,
            "status": "unchanged",
            "path": str(config_path),
            "detail": f"{config_path} does not exist.",
        }

    data, err = _read_json_object(config_path)
    if data is None:
        return {"agent": agent, "status": "manual", "path": str(config_path), "detail": err or "Invalid JSON."}

    hooks_obj = data.get("hooks")
    event_key = spec["event"]
    if not isinstance(hooks_obj, dict) or not isinstance(hooks_obj.get(event_key), list):
        return {
            "agent": agent,
            "status": "unchanged",
            "path": str(config_path),
            "detail": f"No Gitlytics hook found in {config_path}.",
        }

    original_list = hooks_obj[event_key]
    filtered = [entry for entry in original_list if not _entry_contains_marker(entry)]
    if len(filtered) == len(original_list):
        return {
            "agent": agent,
            "status": "unchanged",
            "path": str(config_path),
            "detail": f"No Gitlytics hook found in {config_path}.",
        }

    if dry_run:
        return {
            "agent": agent,
            "status": "removed",
            "path": str(config_path),
            "detail": f"[dry-run] Would remove Gitlytics hook from {config_path}.",
        }

    hooks_obj[event_key] = filtered
    _backup_once(config_path)
    _atomic_write_text(config_path, json.dumps(data, indent=2) + "\n")
    return {
        "agent": agent,
        "status": "removed",
        "path": str(config_path),
        "detail": f"Removed Gitlytics hook from {config_path}.",
    }


def remove_hooks(
    agent: str,
    *,
    scope: str = "project",
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    """Remove only Gitlytics hook entries, preserving all user-configured hooks."""
    clean_scope = _resolve_scope(scope)
    agents = _resolve_agents(agent)
    return [
        _remove_single_agent(name, scope=clean_scope, dry_run=dry_run, cwd=cwd, home=home)
        for name in agents
    ]


def _run_git(cwd: Path, args: list[str], *, timeout_s: float) -> str | None:
    if timeout_s <= 0.0:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _extract_files_from_stdin(stdin_text: str | None) -> list[str]:
    if not stdin_text or not stdin_text.strip():
        return []
    encoded_len = len(stdin_text.encode("utf-8", errors="replace"))
    if encoded_len > _MAX_STDIN_BYTES:
        print("gitlytics hook check: ignoring oversized stdin payload (>256 KB).", file=sys.stderr)
        return []
    try:
        parsed = json.loads(stdin_text)
    except (ValueError, json.JSONDecodeError, RecursionError):
        return []
    if not isinstance(parsed, Mapping):
        return []

    found: list[str] = []
    tool_input = parsed.get("tool_input")
    if isinstance(tool_input, Mapping):
        for key in ("file_path", "path"):
            val = tool_input.get(key)
            if isinstance(val, str) and val.strip():
                found.append(val)
    direct = parsed.get("file_path")
    if isinstance(direct, str) and direct.strip():
        found.append(direct)
    raw_files = parsed.get("files")
    if isinstance(raw_files, Sequence) and not isinstance(raw_files, (str, bytes)):
        for item in raw_files:
            if isinstance(item, str) and item.strip():
                found.append(item)
            elif isinstance(item, Mapping):
                fpath = item.get("file_path") or item.get("path") or item.get("filename")
                if isinstance(fpath, str) and fpath.strip():
                    found.append(fpath)
    return found


def _sanitize_repo_file(raw_path: str, repo_root: Path) -> str | None:
    if not isinstance(raw_path, str):
        return None
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned or cleaned.startswith("-"):
        return None
    as_posix = cleaned.replace("\\", "/")
    if any(segment == ".." for segment in as_posix.split("/")):
        return None

    try:
        resolved = (repo_root / cleaned).resolve(strict=False)
        if not resolved.is_relative_to(repo_root):
            return None
        rel = resolved.relative_to(repo_root).as_posix()
    except OSError:
        return None

    norm = _normalize_rel_path(rel)
    if not norm or norm == "." or norm.startswith("../"):
        return None
    return norm


def _is_test_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lower()
    parts = norm.split("/")
    if any(part in _TEST_FILE_PARTS for part in parts[:-1]):
        return True
    name = parts[-1]
    return (
        name.startswith("test_")
        or "_test." in name
        or ".test." in name
        or ".spec." in name
    )


def _remaining_timeout(deadline: float) -> float:
    return max(0.0, min(2.0, deadline - time.monotonic()))


def run_hook_check(
    *,
    path: str = ".",
    files: Sequence[str] | None = None,
    stdin_text: str | None = None,
    blocking: bool = False,
    budget_ms: float = 250.0,
    skip_reason: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Evaluate bounded offline pre-edit risk warnings and return (exit_code, json_payload)."""
    start = time.monotonic()
    deadline = start + (max(10.0, float(budget_ms)) / 1000.0)
    clean_skip_reason = (skip_reason or "").strip() or None

    def _finish(
        status: str,
        *,
        risk_level: str = "low",
        checked_files: list[str] | None = None,
        warnings: list[dict[str, Any]] | None = None,
        should_block: bool = False,
        summary: str = "",
        skip_denied: bool = False,
        incomplete: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        exit_code = 2 if (blocking and should_block) else 0
        payload: dict[str, Any] = {
            "status": status,
            "advisory": not blocking,
            "blocking": bool(blocking),
            "exit_code": exit_code,
            "elapsed_ms": elapsed_ms,
            "files": checked_files or [],
            "warnings": warnings or [],
            "risk_level": risk_level,
            "summary": summary,
            "incomplete": bool(incomplete or status == "incomplete"),
            "skip_reason": clean_skip_reason,
            "skip_denied": bool(skip_denied),
        }
        return exit_code, payload

    try:
        target_dir = Path(path).expanduser().resolve()
    except OSError:
        return _finish("skipped_invalid_path", summary="Could not resolve repository directory.")

    if not target_dir.is_dir():
        return _finish("skipped_not_git_repo", summary="Target path is not a directory.")

    toplevel_raw = _run_git(
        target_dir,
        ["rev-parse", "--show-toplevel"],
        timeout_s=_remaining_timeout(deadline),
    )
    if not toplevel_raw or not toplevel_raw.strip():
        return _finish("skipped_not_git_repo", summary="Not inside a Git repository.")

    try:
        repo_root = Path(toplevel_raw.strip()).resolve()
    except OSError:
        return _finish("skipped_not_git_repo", summary="Could not resolve Git worktree root.")

    raw_candidates: list[str] = []
    if files:
        raw_candidates.extend(str(f) for f in files if isinstance(f, str))
    raw_candidates.extend(_extract_files_from_stdin(stdin_text))

    checked_files: list[str] = []
    seen_files: set[str] = set()
    for raw in raw_candidates:
        sanitized = _sanitize_repo_file(raw, repo_root)
        if sanitized and sanitized not in seen_files:
            seen_files.add(sanitized)
            checked_files.append(sanitized)

    had_explicit_inputs = bool(raw_candidates)

    # Single staged diff call serves both implicit target-file discovery and test-deletion checks.
    staged_diff_out: str | None = None
    if _remaining_timeout(deadline) > 0.0:
        staged_diff_out = _run_git(
            repo_root,
            ["-c", "core.quotepath=false", "diff", "--cached", "--name-status", "-z", "--"],
            timeout_s=_remaining_timeout(deadline),
        )

    deletion_check_completed = staged_diff_out is not None
    staged_changed: list[str] = []
    deleted_tests: list[str] = []
    if staged_diff_out:
        tokens = staged_diff_out.split("\x00")
        idx = 0
        total_tokens = len(tokens)
        while idx < total_tokens:
            status = tokens[idx]
            if not status:
                idx += 1
                continue
            code = status[0]
            if code in ("R", "C"):
                if idx + 2 < total_tokens:
                    norm = _sanitize_repo_file(tokens[idx + 2], repo_root)
                    if norm:
                        staged_changed.append(norm)
                idx += 3
            else:
                if idx + 1 < total_tokens:
                    norm = _sanitize_repo_file(tokens[idx + 1], repo_root)
                    if norm:
                        if code == "D" and _is_test_path(norm):
                            deleted_tests.append(norm)
                        if code in ("A", "C", "D", "M", "R"):
                            staged_changed.append(norm)
                idx += 2

    if not checked_files and not had_explicit_inputs:
        for norm in staged_changed:
            if norm not in seen_files:
                seen_files.add(norm)
                checked_files.append(norm)

    warnings: list[dict[str, Any]] = []
    highest_rank = _SEVERITY_RANK["low"]
    should_block = False
    mandatory_triggered = False
    result_status = "ok"

    # 1. Local .gitlytics.yml / .gitlytics.yaml rule evaluation.
    cfg = load_local_repo_config(repo_root)
    repo_rules = cfg.get("repo_rules") or ()
    for rule in repo_rules:
        matched = [fp for fp in checked_files if glob_matches_path(rule.pattern, fp)]
        if not matched:
            continue
        sev = str(rule.severity or "medium").lower()
        is_mandatory = bool(getattr(rule, "mandatory", False)) or sev == "critical"
        highest_rank = max(highest_rank, _SEVERITY_RANK.get(sev, 2))
        if sev in ("high", "critical") or is_mandatory:
            should_block = True
        if is_mandatory:
            mandatory_triggered = True
        warnings.append(
            {
                "kind": "policy_rule",
                "rule_id": rule.id,
                "severity": sev,
                "mandatory": is_mandatory,
                "files": matched[:10],
                "message": rule.message or f"Matched policy rule '{rule.id}' ({rule.pattern}).",
            }
        )

    # 2. Staged test-file deletions always raise a high-severity warning.
    if deleted_tests:
        highest_rank = max(highest_rank, _SEVERITY_RANK["high"])
        should_block = True
        warnings.append(
            {
                "kind": "deleted_tests",
                "rule_id": "staged-test-deletion",
                "severity": "high",
                "files": deleted_tests[:10],
                "message": f"Staged deletion removes {len(deleted_tests)} test file(s).",
            }
        )

    incomplete = False
    if not deletion_check_completed:
        incomplete = True
        result_status = "incomplete"
        if blocking:
            highest_rank = max(highest_rank, _SEVERITY_RANK["high"])
            should_block = True
            msg = "Staged test-deletion check did not complete within the budget; failing closed in blocking mode."
            sev = "high"
        else:
            msg = "Staged test-deletion check did not complete within the budget (advisory)."
            sev = "medium"
        warnings.append(
            {
                "kind": "incomplete_check",
                "rule_id": "staged-test-deletion-unavailable",
                "severity": sev,
                "files": [],
                "message": msg,
            }
        )

    # 3. Fast bounded churn check on target files (respects budget_ms).
    if checked_files and _remaining_timeout(deadline) > 0.01:
        log_out = _run_git(
            repo_root,
            ["-c", "core.quotepath=false", "log", f"-n{_MAX_CHURN_COMMITS}", "--name-only", "-z", "--pretty=format:"],
            timeout_s=_remaining_timeout(deadline),
        )
        if log_out:
            counts: Counter[str] = Counter()
            for chunk in log_out.split("\x00"):
                norm = _normalize_rel_path(chunk.strip())
                if norm:
                    counts[norm] += 1
            hot_matches = [
                (fp, counts[fp])
                for fp in checked_files
                if counts.get(fp, 0) >= _HOT_FILE_THRESHOLD
            ]
            if hot_matches:
                highest_rank = max(highest_rank, _SEVERITY_RANK["medium"])
                warnings.append(
                    {
                        "kind": "hotspot",
                        "rule_id": "recent-churn-hotspot",
                        "severity": "medium",
                        "files": [fp for fp, _ in hot_matches[:10]],
                        "message": "Editing frequently changed hotspot file(s): "
                        + ", ".join(f"{fp} ({cnt} touches)" for fp, cnt in hot_matches[:5]),
                    }
                )

    rank_to_level = {0: "low", 1: "low", 2: "medium", 3: "high", 4: "critical"}
    risk_level = rank_to_level.get(highest_rank, "low")
    skip_denied = False
    if clean_skip_reason:
        if mandatory_triggered or (blocking and result_status == "incomplete"):
            skip_denied = True
        else:
            should_block = False
            result_status = "skipped_with_reason"

    summary = (
        f"Flagged {len(warnings)} warning(s) across {len(checked_files)} file(s) (risk={risk_level})."
        if warnings
        else f"No risk warnings for {len(checked_files)} file(s)."
    )
    return _finish(
        result_status,
        risk_level=risk_level,
        checked_files=checked_files,
        warnings=warnings,
        should_block=should_block,
        summary=summary,
        skip_denied=skip_denied,
        incomplete=incomplete,
    )


__all__ = [
    "HOOK_MARKER",
    "SUPPORTED_HOOK_AGENTS",
    "install_hooks",
    "remove_hooks",
    "run_hook_check",
]
