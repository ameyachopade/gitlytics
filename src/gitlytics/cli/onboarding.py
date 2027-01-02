# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Reversible, digest-guarded coding-agent onboarding (`gitlytics init`)."""

from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from gitlytics.cli.agent_adapters import (
    ADAPTERS,
    ServerEntry,
    _atomic_write_text,
    _backup_once,
    _ensure_nested_dict,
    _get_nested_dict,
    _has_jsonc_comments,
    _read_json_object,
    build_server_entry,
    get_host_capability,
)
from gitlytics.integrations import read_opencode_plugin_template

_OPENCODE_PLUGIN_REL = Path(".opencode") / "plugins" / "gitlytics.ts"
_OPENCODE_PLUGIN_MARKER = "gitlytics-opencode-v2-plugin"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _normalize_scope(scope: str) -> str:
    clean = str(scope or "project").strip().lower()
    if clean in ("user", "global"):
        return "user"
    if clean == "project":
        return "project"
    raise ValueError(f"Invalid scope {scope!r}. Expected 'project' or 'user'.")


def _unified_diff(path_label: str, before: str, after: str) -> str:
    if before == after:
        return ""
    lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path_label}",
            tofile=f"b/{path_label}",
        )
    )
    return "".join(lines)


def _is_safe_path(path: Path, *, root: Path | None = None) -> tuple[bool, str | None]:
    bak_path = path.with_name(f"{path.name}.gitlytics.bak")
    try:
        if path.is_symlink():
            return False, f"Refusing symlink target file: {path}"
        if bak_path.is_symlink():
            return False, f"Refusing symlink backup file: {bak_path}"
        if root is not None:
            resolved_root = root.expanduser().resolve()
            # Walk every intermediate segment between root and target to reject symlink ancestors.
            if path.is_absolute():
                root_anchor = root.expanduser()
                try:
                    rel_parts = path.relative_to(root_anchor).parts
                    cur = root_anchor
                except ValueError:
                    rel_parts = path.relative_to(resolved_root).parts
                    cur = resolved_root
                for part in rel_parts:
                    cur = cur / part
                    if cur.is_symlink():
                        return False, f"Refusing symlink path segment: {cur}"
            else:
                cur = resolved_root
                for part in path.parts:
                    cur = cur / part
                    if cur.is_symlink():
                        return False, f"Refusing symlink path segment: {cur}"
            if not path.resolve().is_relative_to(resolved_root):
                return False, f"Refusing path outside root {resolved_root}: {path}"
        elif path.parent.is_symlink():
            return False, f"Refusing symlink parent directory: {path.parent}"
    except (OSError, ValueError) as exc:
        return False, f"Could not verify path safety for {path}: {exc}"
    return True, None


def compute_plan_digest(plan: list[dict[str, Any]]) -> str:
    """Compute a deterministic SHA-256 digest over a setup plan."""
    canonical_items = [
        {
            "agent": step.get("agent"),
            "scope": step.get("scope"),
            "mode": step.get("mode"),
            "path": step.get("path"),
            "action": step.get("action"),
            "before_digest": step.get("before_digest"),
            "digest": step.get("digest"),
        }
        for step in plan
    ]
    raw = json.dumps(canonical_items, sort_keys=True, separators=(",", ":"))
    return _sha256_text(raw)


def _plan_single_agent(
    *,
    root: Path,
    agent_name: str,
    scope: str,
    mode: str,
    entry: ServerEntry,
    home: Path | None,
    uninstall: bool,
) -> dict[str, Any]:
    cap = get_host_capability(agent_name)
    capability_status = cap["capability_status"]
    adapter = ADAPTERS.get(agent_name)
    if adapter is None or capability_status == "unsupported":
        return {
            "agent": agent_name,
            "scope": scope,
            "mode": mode,
            "path": None,
            "action": "unsupported",
            "digest": _sha256_text(f"unsupported:{agent_name}"),
            "before_digest": None,
            "before_preview": "",
            "after_preview": "",
            "diff_preview": "",
            "manual_instructions": f"Agent {agent_name!r} is not supported for automated setup.",
            "capability_status": "unsupported",
            "uninstall": uninstall,
        }

    # Project scope strictly avoids reading or writing under home.
    resolved_home = None if scope == "project" else (home if home is not None else Path.home())
    base_root = root.expanduser().resolve() if scope == "project" else (resolved_home or Path.home()).expanduser().resolve()
    adapter_scope = "project" if scope == "project" else "global"
    target_path = adapter.config_path(adapter_scope, home=resolved_home, cwd=root)
    snippet = adapter.render_snippet(entry, adapter_scope)

    # Hosts without direct JSON file write for the requested scope return manual instructions.
    servers_path: tuple[str, ...] | None = getattr(adapter, "_servers_path", None)
    entry_builder = getattr(adapter, "_entry_builder", None)
    if agent_name == "claude" and scope == "project":
        servers_path = ("mcpServers",)
        entry_builder = adapter._json_value  # type: ignore[attr-defined]

    if target_path is None or servers_path is None or entry_builder is None:
        return {
            "agent": agent_name,
            "scope": scope,
            "mode": mode,
            "root": str(base_root),
            "path": str(target_path) if target_path is not None else None,
            "action": "manual",
            "digest": _sha256_text(f"manual:{agent_name}:{scope}:{snippet}"),
            "before_digest": None,
            "before_preview": "",
            "after_preview": "",
            "diff_preview": "",
            "manual_instructions": snippet,
            "capability_status": "manual" if capability_status == "manual" else "supported",
            "uninstall": uninstall,
        }

    # Respect JSONC sibling files (e.g., opencode.jsonc) without rewriting or following symlinks.
    jsonc_sibling = target_path.with_suffix(".jsonc")
    if getattr(adapter, "_check_jsonc_sibling", False):
        safe_jsonc, reason_jsonc = _is_safe_path(jsonc_sibling, root=base_root)
        if not safe_jsonc:
            return {
                "agent": agent_name,
                "scope": scope,
                "mode": mode,
                "root": str(base_root),
                "path": str(jsonc_sibling),
                "action": "manual",
                "digest": _sha256_text(f"unsafe:{jsonc_sibling}:{reason_jsonc}"),
                "before_digest": None,
                "before_preview": "",
                "after_preview": "",
                "diff_preview": "",
                "manual_instructions": f"{reason_jsonc}\nApply manually:\n{snippet}",
                "capability_status": capability_status,
                "uninstall": uninstall,
            }
        if jsonc_sibling.exists():
            raw_bytes = jsonc_sibling.read_bytes()
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            return {
                "agent": agent_name,
                "scope": scope,
                "mode": mode,
                "root": str(base_root),
                "path": str(jsonc_sibling),
                "action": "manual",
                "digest": _sha256_bytes(raw_bytes),
                "before_digest": _sha256_bytes(raw_bytes),
                "before_preview": raw_text,
                "after_preview": raw_text,
                "diff_preview": "",
                "manual_instructions": (
                    f"Found JSONC file {jsonc_sibling}; leaving untouched to preserve comments.\n"
                    f"Apply manually:\n{snippet}"
                ),
                "capability_status": capability_status,
                "uninstall": uninstall,
            }

    safe_target, reason_target = _is_safe_path(target_path, root=base_root)
    if not safe_target:
        return {
            "agent": agent_name,
            "scope": scope,
            "mode": mode,
            "root": str(base_root),
            "path": str(target_path),
            "action": "manual",
            "digest": _sha256_text(f"unsafe:{target_path}:{reason_target}"),
            "before_digest": None,
            "before_preview": "",
            "after_preview": "",
            "diff_preview": "",
            "manual_instructions": f"{reason_target}\nApply manually:\n{snippet}",
            "capability_status": capability_status,
            "uninstall": uninstall,
        }

    before_bytes = target_path.read_bytes() if target_path.exists() else None
    before_digest = _sha256_bytes(before_bytes) if before_bytes is not None else None
    before_text = before_bytes.decode("utf-8", errors="replace") if before_bytes is not None else ""

    if before_bytes is not None and _has_jsonc_comments(before_text):
        return {
            "agent": agent_name,
            "scope": scope,
            "mode": mode,
            "path": str(target_path),
            "action": "manual",
            "digest": before_digest or _sha256_text(""),
            "before_digest": before_digest,
            "before_preview": before_text,
            "after_preview": before_text,
            "diff_preview": "",
            "manual_instructions": (
                f"Existing file {target_path} contains JSONC comments; leaving untouched.\n"
                f"Apply manually:\n{snippet}"
            ),
            "capability_status": capability_status,
            "uninstall": uninstall,
        }

    data, err = _read_json_object(target_path)
    if data is None:
        return {
            "agent": agent_name,
            "scope": scope,
            "mode": mode,
            "path": str(target_path),
            "action": "manual",
            "digest": before_digest or _sha256_text(""),
            "before_digest": before_digest,
            "before_preview": before_text,
            "after_preview": before_text,
            "diff_preview": "",
            "manual_instructions": f"{err}\nApply manually:\n{snippet}",
            "capability_status": capability_status,
            "uninstall": uninstall,
        }

    desired_val = entry_builder(entry)

    if uninstall:
        container = _get_nested_dict(data, servers_path)
        if container is None or entry.key not in container:
            action = "unchanged"
            after_text = before_text
        elif container[entry.key] != desired_val:
            action = "skip"
            after_text = before_text
        else:
            del container[entry.key]
            after_text = json.dumps(data, indent=2) + "\n"
            action = "remove"
    else:
        container, nested_err = _ensure_nested_dict(data, servers_path)
        if container is None:
            return {
                "agent": agent_name,
                "scope": scope,
                "mode": mode,
                "path": str(target_path),
                "action": "manual",
                "digest": before_digest or _sha256_text(""),
                "before_digest": before_digest,
                "before_preview": before_text,
                "after_preview": before_text,
                "diff_preview": "",
                "manual_instructions": f"{nested_err}\nApply manually:\n{snippet}",
                "capability_status": capability_status,
                "uninstall": uninstall,
            }
        if container.get(entry.key) == desired_val:
            action = "unchanged"
            after_text = before_text
        else:
            action = "update" if entry.key in container else "add"
            container[entry.key] = desired_val
            after_text = json.dumps(data, indent=2) + "\n"

    after_digest = _sha256_text(after_text)
    return {
        "agent": agent_name,
        "scope": scope,
        "mode": mode,
        "root": str(base_root),
        "path": str(target_path),
        "action": action,
        "digest": after_digest,
        "before_digest": before_digest,
        "before_preview": before_text,
        "after_preview": after_text,
        "diff_preview": _unified_diff(target_path.name, before_text, after_text),
        "manual_instructions": "" if action in ("add", "update", "remove", "unchanged") else snippet,
        "capability_status": capability_status,
        "uninstall": uninstall,
    }


def plan_setup(
    *,
    root: Path,
    agent: str,
    scope: str = "project",
    mode: str = "local",
    data_dir: str | None = None,
    toolset: str | None = None,
    home: Path | None = None,
    uninstall: bool = False,
) -> list[dict[str, Any]]:
    """Build a read-only, digest-verifiable setup plan for one or more coding agents."""
    norm_scope = _normalize_scope(scope)
    resolved_root = Path(root).expanduser().resolve()
    entry = build_server_entry(mode=mode, toolset=toolset, data_dir=data_dir)

    raw_agents = [part.strip().lower() for part in str(agent or "").split(",") if part.strip()]
    if not raw_agents:
        raise ValueError("At least one agent name must be specified.")
    if "all" in raw_agents:
        targets = list(ADAPTERS.keys())
    else:
        targets = list(dict.fromkeys(raw_agents))

    return [
        _plan_single_agent(
            root=resolved_root,
            agent_name=name,
            scope=norm_scope,
            mode=mode,
            entry=entry,
            home=home,
            uninstall=uninstall,
        )
        for name in targets
    ]


def apply_setup(
    plan: list[dict[str, Any]],
    *,
    expected_digest: str,
    apply: bool = True,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    """Apply a verified setup plan atomically with stale-digest and symlink protection."""
    del home
    actual_digest = compute_plan_digest(plan)
    if expected_digest != actual_digest:
        raise ValueError(
            "Stale plan digest: setup plan does not match expected_digest; refusing to write."
        )

    results: list[dict[str, Any]] = []
    # Pre-verify every target file digest and path safety BEFORE mutating anything.
    for step in plan:
        action = str(step.get("action") or "")
        path_raw = step.get("path")
        if action not in ("add", "update", "remove") or not path_raw:
            continue
        target = Path(path_raw)
        step_root = Path(step["root"]) if step.get("root") else None
        safe, reason = _is_safe_path(target, root=step_root)
        if not safe:
            raise ValueError(reason or f"Unsafe target path: {target}")
        current_digest = _sha256_bytes(target.read_bytes()) if target.exists() else None
        if current_digest != step.get("before_digest"):
            raise ValueError(
                f"Target file {target} changed since plan was created; re-run plan before applying."
            )

    rollback_stack: list[tuple[Path, Path | None, bool, str | None]] = []
    try:
        for step in plan:
            agent_name = str(step.get("agent") or "")
            scope = str(step.get("scope") or "")
            action = str(step.get("action") or "")
            path_raw = step.get("path")
            step_root = Path(step["root"]) if step.get("root") else None
            uninstall_step = bool(step.get("uninstall", False))

            if action in ("manual", "unsupported", "unchanged", "skip") or not path_raw:
                if apply and agent_name == "opencode" and uninstall_step and scope == "project" and step_root is not None:
                    uninstall_opencode_plugin(step_root, apply=True)
                results.append(
                    {
                        "agent": agent_name,
                        "scope": scope,
                        "path": path_raw,
                        "status": action,
                        "changed": False,
                        "detail": step.get("manual_instructions") or f"{agent_name}: {action}",
                        "manual_instructions": step.get("manual_instructions", ""),
                    }
                )
                continue

            if not apply:
                results.append(
                    {
                        "agent": agent_name,
                        "scope": scope,
                        "path": path_raw,
                        "status": "preview",
                        "changed": False,
                        "detail": f"[preview] Would {action} {path_raw}",
                        "manual_instructions": "",
                    }
                )
                continue

            target = Path(path_raw)
            existed_before = target.exists()
            original_text = target.read_text(encoding="utf-8", errors="replace") if existed_before else None
            _backup_once(target)
            _atomic_write_text(target, str(step.get("after_preview") or ""))
            rollback_stack.append((target, step_root, existed_before, original_text))
            if agent_name == "opencode" and uninstall_step and scope == "project" and step_root is not None:
                uninstall_opencode_plugin(step_root, apply=True)
            status_map = {"add": "added", "update": "updated", "remove": "removed"}
            results.append(
                {
                    "agent": agent_name,
                    "scope": scope,
                    "path": path_raw,
                    "status": status_map.get(action, action),
                    "changed": True,
                    "detail": f"{status_map.get(action, action).capitalize()} {path_raw}",
                    "manual_instructions": "",
                }
            )
    except Exception:
        for rb_target, rb_root, existed_before, original_text in reversed(rollback_stack):
            try:
                safe, _ = _is_safe_path(rb_target, root=rb_root)
                if not safe:
                    continue
                if existed_before and original_text is not None:
                    _atomic_write_text(rb_target, original_text)
                else:
                    rb_target.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
        raise

    return results


def install_opencode_plugin(root: Path, *, apply: bool = False) -> dict[str, Any]:
    """Opt-in installer for the reviewed local OpenCode V2 plugin template."""
    resolved_root = Path(root).expanduser().resolve()
    target = resolved_root / _OPENCODE_PLUGIN_REL
    safe, reason = _is_safe_path(target, root=resolved_root)
    if not safe:
        return {"status": "skipped", "path": str(target), "detail": reason or "Unsafe path."}

    template_text = read_opencode_plugin_template()
    if target.exists():
        existing_text = target.read_text(encoding="utf-8", errors="replace")
        if existing_text == template_text:
            return {"status": "unchanged", "path": str(target), "detail": "OpenCode plugin already up to date."}
        if _OPENCODE_PLUGIN_MARKER not in existing_text:
            return {
                "status": "skipped",
                "path": str(target),
                "detail": "Leaving customized OpenCode plugin untouched (managed marker missing).",
            }
    if not apply:
        return {
            "status": "preview",
            "path": str(target),
            "detail": f"[preview] Would write OpenCode V2 plugin template to {target}.",
        }

    _backup_once(target)
    _atomic_write_text(target, template_text)
    return {"status": "installed", "path": str(target), "detail": f"Installed OpenCode V2 plugin at {target}."}


def uninstall_opencode_plugin(root: Path, *, apply: bool = False) -> dict[str, Any]:
    """Cleanly remove the managed OpenCode V2 plugin template without touching customized files."""
    resolved_root = Path(root).expanduser().resolve()
    target = resolved_root / _OPENCODE_PLUGIN_REL
    safe, reason = _is_safe_path(target, root=resolved_root)
    if not safe:
        return {"status": "skipped", "path": str(target), "detail": reason or "Unsafe path."}
    if not target.exists():
        return {"status": "unchanged", "path": str(target), "detail": "OpenCode plugin is not installed."}

    content = target.read_text(encoding="utf-8", errors="replace")
    if _OPENCODE_PLUGIN_MARKER not in content:
        return {
            "status": "skipped",
            "path": str(target),
            "detail": "Leaving customized OpenCode plugin untouched (managed marker missing).",
        }
    if not apply:
        return {
            "status": "preview",
            "path": str(target),
            "detail": f"[preview] Would remove managed OpenCode V2 plugin at {target}.",
        }

    target.unlink()
    return {"status": "removed", "path": str(target), "detail": f"Removed managed OpenCode V2 plugin at {target}."}


def handle_init_command(
    args: Any,
    *,
    stdin_is_tty: bool | None = None,
    stdin: TextIO | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    """CLI handler for `gitlytics init` with diff preview and explicit `--apply` confirmation."""
    del which, runner
    stdin = sys.stdin if stdin is None else stdin
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    is_tty = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    resolved_root = Path(cwd) if cwd is not None else Path.cwd()
    agent = str(getattr(args, "agent", None) or "cursor")
    scope = str(getattr(args, "scope", None) or "project")
    mode = str(getattr(args, "mode", None) or "local")
    data_dir = getattr(args, "data_dir", None)
    toolset = getattr(args, "toolset", None)
    dry_run = bool(getattr(args, "dry_run", False))
    non_interactive = bool(getattr(args, "non_interactive", False))
    apply_flag = bool(getattr(args, "apply", False))
    uninstall = bool(getattr(args, "uninstall", False))
    as_json = bool(getattr(args, "as_json", False))

    try:
        plan = plan_setup(
            root=resolved_root,
            agent=agent,
            scope=scope,
            mode=mode,
            data_dir=data_dir,
            toolset=toolset,
            home=home,
            uninstall=uninstall,
        )
    except (ValueError, OSError) as exc:
        err.write(f"Error: {exc}\n")
        return 1

    digest = compute_plan_digest(plan)
    should_apply = apply_flag and not dry_run

    if not should_apply:
        if not dry_run and not non_interactive and is_tty:
            out.write(f"Apply setup plan ({digest[:12]})? [y/N]: ")
            out.flush()
            if stdin.readline().strip().lower() in ("y", "yes"):
                should_apply = True

    if not should_apply:
        payload = {
            "applied": False,
            "plan_digest": digest,
            "steps": plan,
        }
        if as_json:
            out.write(json.dumps(payload, indent=2) + "\n")
        else:
            for step in plan:
                out.write(f"[{step['agent']}] ({step['scope']}) {step['action']}: {step.get('path') or 'manual'}\n")
                if step.get("diff_preview"):
                    out.write(step["diff_preview"] + "\n")
                elif step.get("manual_instructions"):
                    out.write(step["manual_instructions"] + "\n")
        return 0 if dry_run else 2

    try:
        results = apply_setup(plan, expected_digest=digest, apply=True, home=home)
    except (ValueError, OSError) as exc:
        err.write(f"Error: {exc}\n")
        return 1

    needs_manual = any(r["status"] in ("manual", "unsupported") for r in results)
    summary_report = None if (uninstall or needs_manual) else _first_run_summary(resolved_root)
    payload = {
        "applied": True,
        "plan_digest": digest,
        "results": results,
    }
    if summary_report is not None:
        payload["summary"] = summary_report
    if as_json:
        out.write(json.dumps(payload, indent=2) + "\n")
    else:
        for res in results:
            out.write(f"[{res['agent']}] {res['status']}: {res['detail']}\n")
        if summary_report is not None:
            from gitlytics.cli.local_views import render_local_view

            out.write(render_local_view(summary_report, output="text"))
    return 2 if needs_manual else 0


def _first_run_summary(root: Path) -> dict[str, Any] | None:
    """Return a local summary after init apply, or None when the directory is not a Git repo."""
    try:
        from gitlytics.intelligence.local_git import analyze_local_repo

        data = analyze_local_repo(
            root,
            days=90,
            include_diff_maintainability=False,
        )
    except (ValueError, RuntimeError, OSError):
        return None
    return {
        "view": "summary",
        "repo_name": data["repo_name"],
        "branch": data["branch"],
        "days": data["days"],
        "total_commits": data.get("total_commits", 0),
        "active_authors": data.get("active_authors", 0),
        "bus_factor": data.get("bus_factor"),
        "health_score_breakdown": data.get("health_score_breakdown"),
        "hotspots_count": len(data.get("hotspots") or []),
        "hotspots": data.get("hotspots") or [],
    }


__all__ = [
    "apply_setup",
    "compute_plan_digest",
    "handle_init_command",
    "install_opencode_plugin",
    "plan_setup",
    "uninstall_opencode_plugin",
]
