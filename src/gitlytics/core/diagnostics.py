# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Diagnostics (`gitlytics doctor`) and maintainer digests (`gitlytics report`).

Uses pure-Python CSV vault reading (`gitlytics.io.rows`) so both commands start
instantly without importing pandas and work identically offline or in CI.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import certifi
import requests

from gitlytics._version import __version__
from gitlytics.core.client import _http_get
from gitlytics.core.git_config import detect_repo_from_git_config
from gitlytics.io.rows import read_csv_rows, safe_int

_SYNC_CSV_RE = re.compile(r"^traffic_\d{4}(?:-\d{2})?\.csv$")
_RATE_LIMIT_URL = "https://api.github.com/rate_limit"


def _parse_iso_day(raw: Any) -> Optional[date]:
    text = str(raw or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _scan_csv_vault(data_dir: str | Path) -> dict[str, Any]:
    """Read all `traffic_*.csv` archives in `data_dir` and summarize retention health."""
    root = Path(data_dir)
    if not root.exists() or not root.is_dir():
        return {
            "exists": False,
            "data_dir": str(root),
            "files": [],
            "total_rows": 0,
            "repositories": {},
            "earliest_date": None,
            "latest_date": None,
            "stale_repositories": [],
            "gap_warnings": [],
        }

    csv_files = sorted(
        p for p in root.iterdir() if p.is_file() and _SYNC_CSV_RE.match(p.name)
    )
    by_repo: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    total_rows = 0
    all_days: set[date] = set()

    for csv_path in csv_files:
        try:
            _, rows = read_csv_rows(csv_path)
        except (OSError, ValueError):
            continue
        for row in rows:
            repo_name = str(row.get("repository") or "").strip()
            day = _parse_iso_day(row.get("date") or row.get("timestamp"))
            if not repo_name or day is None:
                continue
            total_rows += 1
            all_days.add(day)
            day_str = day.isoformat()
            prev = by_repo[repo_name].get(day_str)
            entry = {
                "views": max(safe_int(row.get("views")), prev["views"] if prev else 0),
                "unique_visitors": max(
                    safe_int(row.get("unique_visitors")),
                    prev["unique_visitors"] if prev else 0,
                ),
                "clones": max(safe_int(row.get("clones")), prev["clones"] if prev else 0),
                "unique_cloners": max(
                    safe_int(row.get("unique_cloners")),
                    prev["unique_cloners"] if prev else 0,
                ),
                "stars": max(safe_int(row.get("stars")), prev["stars"] if prev else 0),
                "forks": max(safe_int(row.get("forks")), prev["forks"] if prev else 0),
            }
            by_repo[repo_name][day_str] = entry

    today = datetime.now(timezone.utc).date()
    stale_repos: list[dict[str, Any]] = []
    gap_warnings: list[dict[str, Any]] = []
    repo_summaries: dict[str, dict[str, Any]] = {}

    for repo_name, day_map in sorted(by_repo.items()):
        sorted_days = sorted(date.fromisoformat(d) for d in day_map.keys())
        earliest = sorted_days[0]
        latest = sorted_days[-1]
        days_since_latest = (today - latest).days
        if days_since_latest > 14:
            stale_repos.append(
                {
                    "repository": repo_name,
                    "latest_date": latest.isoformat(),
                    "days_since_sync": days_since_latest,
                }
            )
        # Detect gaps longer than 14 days where GitHub's rolling window could drop traffic.
        max_gap = 0
        for prev_d, next_d in zip(sorted_days, sorted_days[1:]):
            gap = (next_d - prev_d).days
            if gap > max_gap:
                max_gap = gap
        if max_gap > 14:
            gap_warnings.append(
                {
                    "repository": repo_name,
                    "max_gap_days": max_gap,
                }
            )
        repo_summaries[repo_name] = {
            "days_archived": len(sorted_days),
            "earliest_date": earliest.isoformat(),
            "latest_date": latest.isoformat(),
            "days_since_sync": days_since_latest,
            "max_gap_days": max_gap,
            "daily": day_map,
        }

    return {
        "exists": True,
        "data_dir": str(root),
        "files": [p.name for p in csv_files],
        "total_rows": total_rows,
        "repositories": repo_summaries,
        "earliest_date": min(all_days).isoformat() if all_days else None,
        "latest_date": max(all_days).isoformat() if all_days else None,
        "stale_repositories": stale_repos,
        "gap_warnings": gap_warnings,
    }


def check_github_token(
    token: Optional[str],
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Verify GitHub token validity, OAuth scopes, and REST/GraphQL rate-limit headroom."""
    if not token:
        return {
            "configured": False,
            "valid": False,
            "status": "missing",
            "scopes": [],
            "has_traffic_scope": False,
            "rest": None,
            "graphql": None,
            "message": "No token provided (pass --token or set GITLYTICS_TOKEN / GITHUB_TOKEN).",
        }

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": f"gitlytics/{__version__}",
    }
    try:
        resp = _http_get(
            _RATE_LIMIT_URL,
            headers=headers,
            timeout=timeout,
            verify=certifi.where(),
        )
    except requests.RequestException as exc:
        return {
            "configured": True,
            "valid": False,
            "status": "network_error",
            "scopes": [],
            "has_traffic_scope": False,
            "rest": None,
            "graphql": None,
            "message": f"Could not reach GitHub API: {exc}",
        }

    raw_scopes = resp.headers.get("X-OAuth-Scopes", "")
    scopes = [s.strip() for s in raw_scopes.split(",") if s.strip()]
    has_traffic_scope = any(s in ("repo", "public_repo") for s in scopes)

    if resp.status_code == 401:
        return {
            "configured": True,
            "valid": False,
            "status": "unauthorized",
            "scopes": scopes,
            "has_traffic_scope": False,
            "rest": None,
            "graphql": None,
            "message": "GitHub rejected the token (HTTP 401 Unauthorized).",
        }
    if resp.status_code != 200:
        return {
            "configured": True,
            "valid": False,
            "status": f"http_{resp.status_code}",
            "scopes": scopes,
            "has_traffic_scope": has_traffic_scope,
            "rest": None,
            "graphql": None,
            "message": f"Unexpected GitHub API response: HTTP {resp.status_code}.",
        }

    payload = resp.json() if resp.content else {}
    resources = payload.get("resources") if isinstance(payload, dict) else {}
    core = resources.get("core") if isinstance(resources, dict) else None
    graphql = resources.get("graphql") if isinstance(resources, dict) else None

    return {
        "configured": True,
        "valid": True,
        "status": "ok",
        "scopes": scopes,
        "has_traffic_scope": has_traffic_scope,
        "rest": core,
        "graphql": graphql,
        "message": (
            "Token is valid and includes traffic-capable scopes."
            if has_traffic_scope or not scopes
            else "Token is valid, but lacks 'repo' or 'public_repo' scope for traffic endpoints."
        ),
    }


def run_doctor(
    token: Optional[str] = None,
    data_dir: str | Path = "./data",
    cwd: str | Path | None = None,
    *,
    agents: bool = False,
    mcp: bool = False,
    hooks: bool = False,
    offline: bool = False,
    home: str | Path | None = None,
    which: Any = None,
) -> dict[str, Any]:
    """Run environment, token, rate-limit, CSV vault, and optional agent/MCP/hook diagnostics."""
    detected_repo = detect_repo_from_git_config(cwd)
    if offline:
        token_check: dict[str, Any] = {
            "configured": bool(token),
            "valid": False,
            "status": "skipped_offline",
            "scopes": [],
            "has_traffic_scope": False,
            "rest": None,
            "graphql": None,
            "message": "Offline mode enabled; skipped remote GitHub API check.",
        }
    else:
        token_check = check_github_token(token)
    vault = _scan_csv_vault(data_dir)

    warnings: list[str] = []
    errors: list[str] = []

    if not offline:
        if token_check["configured"] and not token_check["valid"]:
            errors.append(token_check["message"])
        elif not token_check["configured"]:
            warnings.append(token_check["message"])
        elif token_check["scopes"] and not token_check["has_traffic_scope"]:
            warnings.append(token_check["message"])

    if not vault["exists"]:
        warnings.append(
            f"Vault directory {vault['data_dir']!r} does not exist yet. Run `gitlytics sync` to initialize."
        )
    elif not vault["files"]:
        warnings.append(
            f"No traffic_*.csv files found in {vault['data_dir']!r}. Run `gitlytics sync` to archive traffic."
        )

    for stale in vault["stale_repositories"]:
        warnings.append(
            f"{stale['repository']} last synced {stale['days_since_sync']}d ago "
            f"({stale['latest_date']}) - exceeds GitHub's 14-day traffic retention window."
        )
    for gap in vault["gap_warnings"]:
        warnings.append(
            f"{gap['repository']} has a {gap['max_gap_days']}-day gap in archived history."
        )

    extra_sections: dict[str, Any] = {}
    if agents or mcp or hooks:
        import shutil as _shutil

        from gitlytics.cli.agent_checks import diagnose_agents

        root_path = Path(cwd) if cwd is not None else Path.cwd()
        home_path = Path(home) if home is not None else None
        which_fn = which if which is not None else _shutil.which
        agent_rows = diagnose_agents(
            root=root_path,
            offline=offline,
            home=home_path,
            which=which_fn,
            include_mcp=mcp or agents,
            include_hooks=hooks or agents,
        )
        if agents:
            extra_sections["agents"] = agent_rows
        if mcp:
            first_hs = next(
                (row["local_mcp_handshake"] for row in agent_rows if row.get("local_mcp_handshake")),
                {"ok": False, "tool_count": 0, "error": "Handshake not executed"},
            )
            extra_sections["mcp"] = {
                "handshake_ok": bool(first_hs.get("ok")),
                "tool_count": int(first_hs.get("tool_count") or 0),
                "error": first_hs.get("error"),
                "offline": bool(offline),
            }
            if not first_hs.get("ok"):
                errors.append(f"Local MCP handshake failed: {first_hs.get('error')}")
        if hooks:
            extra_sections["hooks"] = [
                {
                    "agent": row["agent"],
                    "hook_status": row["hook_status"],
                    "hook_capabilities": row["hook_capabilities"],
                }
                for row in agent_rows
            ]

    overall = "error" if errors else ("warn" if warnings else "ok")

    result: dict[str, Any] = {
        "version": __version__,
        "status": overall,
        "offline": bool(offline),
        "detected_repo": detected_repo,
        "token": token_check,
        "vault": {
            "exists": vault["exists"],
            "data_dir": vault["data_dir"],
            "file_count": len(vault["files"]),
            "repository_count": len(vault["repositories"]),
            "total_rows": vault["total_rows"],
            "earliest_date": vault["earliest_date"],
            "latest_date": vault["latest_date"],
            "stale_repositories": vault["stale_repositories"],
            "gap_warnings": vault["gap_warnings"],
        },
        "warnings": warnings,
        "errors": errors,
    }
    result.update(extra_sections)
    return result


def build_maintainer_report(
    data_dir: str | Path = "./data",
    repo: Optional[str] = None,
    days: int = 14,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Aggregate local CSV vault telemetry into a structured maintainer report."""
    vault = _scan_csv_vault(data_dir)
    all_repos: dict[str, dict[str, Any]] = vault["repositories"]

    target_repo = repo
    auto_detected = False
    if not target_repo:
        candidate = detect_repo_from_git_config(cwd)
        if candidate and candidate in all_repos:
            target_repo = candidate
            auto_detected = True

    if target_repo:
        selected = {
            k: v for k, v in all_repos.items() if k.lower() == target_repo.lower()
        }
    else:
        selected = all_repos

    # Determine rolling window end date from latest archived date (or today if empty).
    latest_dates = [
        date.fromisoformat(info["latest_date"])
        for info in selected.values()
        if info.get("latest_date")
    ]
    anchor_day = max(latest_dates) if latest_dates else datetime.now(timezone.utc).date()
    cutoff_day = anchor_day - timedelta(days=max(days, 1) - 1)

    rows_out: list[dict[str, Any]] = []
    totals_window = {"views": 0, "unique_visitors": 0, "clones": 0, "unique_cloners": 0}
    totals_all = {"views": 0, "unique_visitors": 0, "clones": 0, "unique_cloners": 0}
    total_stars = 0

    for repo_name, info in sorted(selected.items()):
        daily: dict[str, dict[str, int]] = info["daily"]
        win_views = win_uv = win_clones = win_uc = 0
        all_views = all_uv = all_clones = all_uc = 0
        latest_stars = 0
        latest_forks = 0
        peak_day = None
        peak_views = -1

        for d_str in sorted(daily.keys()):
            d_obj = date.fromisoformat(d_str)
            metrics = daily[d_str]
            v = metrics["views"]
            uv = metrics["unique_visitors"]
            c = metrics["clones"]
            uc = metrics["unique_cloners"]
            all_views += v
            all_uv += uv
            all_clones += c
            all_uc += uc
            if metrics["stars"] > 0:
                latest_stars = metrics["stars"]
            if metrics["forks"] > 0:
                latest_forks = metrics["forks"]
            if d_obj >= cutoff_day:
                win_views += v
                win_uv += uv
                win_clones += c
                win_uc += uc
                if v > peak_views:
                    peak_views = v
                    peak_day = d_str

        clone_ratio = round((win_clones / win_uv) * 100, 1) if win_uv > 0 else 0.0
        rows_out.append(
            {
                "repository": repo_name,
                "window_views": win_views,
                "window_unique_visitors": win_uv,
                "window_clones": win_clones,
                "window_unique_cloners": win_uc,
                "clone_to_visitor_pct": clone_ratio,
                "all_time_views": all_views,
                "all_time_clones": all_clones,
                "stars": latest_stars,
                "forks": latest_forks,
                "days_archived": info["days_archived"],
                "earliest_date": info["earliest_date"],
                "latest_date": info["latest_date"],
                "peak_day": peak_day,
                "peak_views": max(peak_views, 0),
            }
        )
        totals_window["views"] += win_views
        totals_window["unique_visitors"] += win_uv
        totals_window["clones"] += win_clones
        totals_window["unique_cloners"] += win_uc
        totals_all["views"] += all_views
        totals_all["unique_visitors"] += all_uv
        totals_all["clones"] += all_clones
        totals_all["unique_cloners"] += all_uc
        total_stars += latest_stars

    rows_out.sort(key=lambda r: (r["window_views"], r["all_time_views"]), reverse=True)
    overall_clone_ratio = (
        round((totals_window["clones"] / totals_window["unique_visitors"]) * 100, 1)
        if totals_window["unique_visitors"] > 0
        else 0.0
    )

    return {
        "version": __version__,
        "data_dir": vault["data_dir"],
        "scope": target_repo or "all",
        "auto_detected": auto_detected,
        "window_days": days,
        "window_start": cutoff_day.isoformat(),
        "window_end": anchor_day.isoformat(),
        "repository_count": len(rows_out),
        "totals_window": {
            **totals_window,
            "clone_to_visitor_pct": overall_clone_ratio,
        },
        "totals_all_time": {
            **totals_all,
            "stars": total_stars,
        },
        "repositories": rows_out,
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render a maintainer report dictionary as clean GitHub-Flavored Markdown."""
    scope = report["scope"]
    win_days = report["window_days"]
    win = report["totals_window"]
    all_t = report["totals_all_time"]
    repos = report["repositories"]

    lines = [
        f"## Gitlytics Maintainer Report ({scope})",
        "",
        f"- **Window:** {report['window_start']} to {report['window_end']} ({win_days}d)",
        f"- **Repositories:** {report['repository_count']}",
        f"- **{win_days}d Views:** {win['views']:,} ({win['unique_visitors']:,} unique visitors)",
        f"- **{win_days}d Clones:** {win['clones']:,} ({win['unique_cloners']:,} unique cloners, {win['clone_to_visitor_pct']}% clone/visitor)",
        f"- **All-Time Archived:** {all_t['views']:,} views, {all_t['clones']:,} clones, {all_t['stars']:,} stars",
        "",
    ]

    if not repos:
        lines.append("_No archived traffic records matched this filter._")
        return "\n".join(lines)

    lines.extend(
        [
            f"| Repository | {win_days}d Views | Unique | {win_days}d Clones | Clone/Visitor | All-Time Views | Stars | Archive |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
        ]
    )
    for row in repos:
        archive_span = f"{row['days_archived']}d ({row['earliest_date']} .. {row['latest_date']})"
        lines.append(
            f"| `{row['repository']}` | {row['window_views']:,} | {row['window_unique_visitors']:,} | "
            f"{row['window_clones']:,} | {row['clone_to_visitor_pct']}% | "
            f"{row['all_time_views']:,} | {row['stars']:,} | {archive_span} |"
        )
    lines.append("")
    return "\n".join(lines)
