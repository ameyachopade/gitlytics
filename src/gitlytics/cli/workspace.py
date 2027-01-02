# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Explicit multi-repository workspace registry and deterministic offline analysis."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from gitlytics.intelligence.local_git import analyze_local_repo


def _canonicalize_roots(roots: Sequence[str | Path]) -> list[Path]:
    canonical: list[Path] = []
    seen: set[str] = set()
    for raw in roots:
        p = Path(raw).expanduser().resolve()
        key = str(p)
        if key not in seen:
            seen.add(key)
            canonical.append(p)
    canonical.sort(key=lambda item: (item.name.lower(), str(item).lower()))
    return canonical


def analyze_workspace(
    roots: tuple[Path, ...] | Sequence[Path],
    days: int = 30,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Analyze ONLY explicitly registered canonical repository roots with error isolation."""
    safe_days = max(1, min(int(days), 3650))
    canonical_roots = _canonicalize_roots(roots)

    repositories: list[dict[str, Any]] = []
    ok_count = 0
    error_count = 0

    for repo_root in canonical_roots:
        try:
            report = analyze_local_repo(
                repo_root,
                days=safe_days,
                allowed_root=repo_root,
                include_diff_maintainability=False,
            )
            ok_count += 1
            repositories.append(
                {
                    "repo_name": report["repo_name"],
                    "path": str(repo_root),
                    "status": "ok",
                    "branch": report.get("branch"),
                    "total_commits": report.get("total_commits", 0),
                    "active_authors": report.get("active_authors", 0),
                    "bus_factor": report.get("bus_factor"),
                    "hotspots_count": len(report.get("hotspots") or []),
                }
            )
        except Exception as exc:
            error_count += 1
            repositories.append(
                {
                    "repo_name": repo_root.name,
                    "path": str(repo_root),
                    "status": "error",
                    "error": str(exc),
                }
            )

    repositories.sort(key=lambda r: (str(r.get("repo_name") or "").lower(), str(r.get("path") or "").lower()))

    csv_comparison: dict[str, Any] | None = None
    if data_dir is not None:
        from gitlytics.mcp.vault_tools import query_csv_vault

        csv_comparison = query_csv_vault(Path(data_dir), days=safe_days, granularity="summary")

    return {
        "days": safe_days,
        "repositories": repositories,
        "summary": {
            "total_registered": len(canonical_roots),
            "ok_count": ok_count,
            "error_count": error_count,
        },
        "csv_comparison": csv_comparison,
    }


def load_workspace_config(config_path: Path) -> list[Path]:
    """Load explicitly registered repository roots from a JSON workspace config file."""
    if not config_path.exists():
        return []
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Malformed workspace config at {config_path}: {exc}") from exc
    raw_roots = data.get("roots") if isinstance(data, dict) else []
    if not isinstance(raw_roots, list):
        return []
    return _canonicalize_roots([str(r) for r in raw_roots if str(r).strip()])


def _atomic_write_workspace_config(raw_cfg: Path, cfg_path: Path, text: str) -> None:
    if raw_cfg.is_symlink() or cfg_path.is_symlink():
        raise ValueError(f"Refusing symlink workspace config path: {raw_cfg}")
    if cfg_path.parent.is_symlink():
        raise ValueError(f"Refusing symlink workspace config directory: {cfg_path.parent}")
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".gitlytics-workspace-",
        suffix=".tmp",
        dir=str(cfg_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if raw_cfg.is_symlink() or cfg_path.is_symlink():
            raise ValueError(f"Refusing symlink workspace config path: {raw_cfg}")
        os.replace(tmp_path, cfg_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def handle_workspace_command(args: Any) -> int:
    """CLI handler for `gitlytics workspace init|list|analyze|report`."""
    action = str(getattr(args, "workspace_action", "list") or "list").strip().lower()
    raw_cfg = Path(getattr(args, "config", ".gitlytics-workspace.json") or ".gitlytics-workspace.json").expanduser()
    cfg_path = raw_cfg.resolve()
    want_json = bool(getattr(args, "as_json", False))

    if action == "init":
        raw_repos = getattr(args, "repos", None) or ()
        roots = [str(p) for p in _canonicalize_roots(raw_repos)]
        apply_flag = bool(getattr(args, "apply", False))
        dry_run_flag = bool(getattr(args, "dry_run", False))
        apply_changes = apply_flag and not dry_run_flag
        payload = {
            "config_path": str(cfg_path),
            "dry_run": not apply_changes,
            "roots": roots,
        }
        if apply_changes:
            try:
                _atomic_write_workspace_config(
                    raw_cfg,
                    cfg_path,
                    json.dumps({"roots": roots}, indent=2) + "\n",
                )
            except (ValueError, OSError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
        if want_json:
            print(json.dumps(payload, indent=2))
        else:
            mode_label = "Applied" if apply_changes else "Preview (pass --apply to write)"
            print(f"Workspace init [{mode_label}]: {cfg_path} ({len(roots)} repo(s))")
        return 0

    if action == "list":
        try:
            roots = [str(p) for p in load_workspace_config(cfg_path)]
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        payload = {"config_path": str(cfg_path), "roots": roots}
        if want_json:
            print(json.dumps(payload, indent=2))
        else:
            for r in roots:
                print(r)
        return 0

    if action in ("analyze", "report"):
        days = int(getattr(args, "days", 30) or 30)
        raw_repos = getattr(args, "repos", None)
        try:
            root_paths: list[Path] = _canonicalize_roots(raw_repos) if raw_repos else load_workspace_config(cfg_path)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        data_dir_raw = getattr(args, "data_dir", None)
        data_dir = Path(data_dir_raw).expanduser().resolve() if data_dir_raw else None
        result = analyze_workspace(tuple(root_paths), days=days, data_dir=data_dir)
        if want_json:
            print(json.dumps(result, indent=2))
        else:
            print(
                f"Workspace ({result['summary']['ok_count']}/{result['summary']['total_registered']} ok, "
                f"{result['summary']['error_count']} error)"
            )
            for item in result["repositories"]:
                print(f"- {item['repo_name']}: {item['status']}")
        return 0

    raise ValueError(f"Unsupported workspace action: {action!r}")


__all__ = [
    "analyze_workspace",
    "handle_workspace_command",
    "load_workspace_config",
]
