# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pure-Python CSV vault query and summary helpers for the local MCP server (zero pandas)."""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from gitlytics.io.rows import is_nullish, read_csv_rows, safe_int

from .schemas import VALID_GRANULARITIES

logger = logging.getLogger(__name__)

_CSV_FILE_RE = re.compile(r"^traffic_(\d{4})(?:-(\d{2}))?\.csv$")
_VAULT_CSV_CACHE_MAX = 128
_VAULT_CSV_CACHE: "OrderedDict[str, tuple[int, int, list[str], list[dict[str, Any]]]]" = (
    OrderedDict()
)
_VAULT_CSV_CACHE_LOCK = threading.Lock()


def read_vault_csv_cached(entry: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """Read a CSV vault archive via pure-Python rows, caching by (path, mtime_ns, size)."""
    try:
        st = entry.stat()
    except OSError:
        return read_csv_rows(entry)

    key = str(entry.resolve())
    with _VAULT_CSV_CACHE_LOCK:
        cached = _VAULT_CSV_CACHE.get(key)
        if cached is not None:
            c_ns, c_size, c_cols, c_rows = cached
            if c_ns == st.st_mtime_ns and c_size == st.st_size:
                _VAULT_CSV_CACHE.move_to_end(key)
                return c_cols, c_rows

    cols, rows = read_csv_rows(entry)
    with _VAULT_CSV_CACHE_LOCK:
        _VAULT_CSV_CACHE[key] = (st.st_mtime_ns, st.st_size, cols, rows)
        _VAULT_CSV_CACHE.move_to_end(key)
        while len(_VAULT_CSV_CACHE) > _VAULT_CSV_CACHE_MAX:
            _VAULT_CSV_CACHE.popitem(last=False)
    return cols, rows


def csv_archive_may_overlap_cutoff(filename: str, cutoff_date: str) -> bool:
    """Skip reading older monthly/yearly CSV archives whose entire period precedes cutoff."""
    m = _CSV_FILE_RE.match(filename)
    if not m:
        return False
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else None
    cutoff_year = int(cutoff_date[:4])
    if year < cutoff_year:
        return False
    if month is not None and year == cutoff_year:
        cutoff_month = int(cutoff_date[5:7])
        if month < cutoff_month:
            return False
    return True


def aggregate_weekly_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Roll daily vault rows into ISO-week buckets to keep long windows compact."""
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        raw_date = str(row.get("date") or "")[:10]
        try:
            iso = datetime.strptime(raw_date, "%Y-%m-%d").isocalendar()
            week_key = f"{iso.year}-W{iso.week:02d}"
        except ValueError:
            week_key = raw_date or "unknown"
        bucket = buckets.get(week_key)
        if bucket is None:
            bucket = {
                "week": week_key,
                "start_date": raw_date,
                "end_date": raw_date,
                "days": 0,
                "views": 0,
                "unique_visitors": 0,
                "clones": 0,
                "unique_cloners": 0,
            }
            buckets[week_key] = bucket
        bucket["end_date"] = raw_date
        bucket["days"] += 1
        bucket["views"] += safe_int(row.get("views"))
        bucket["unique_visitors"] += safe_int(row.get("unique_visitors"))
        bucket["clones"] += safe_int(row.get("clones"))
        bucket["unique_cloners"] += safe_int(row.get("unique_cloners"))
    return list(buckets.values())


def list_vault_files(data_dir: Path) -> list[dict[str, Any]]:
    """List valid traffic_*.csv archive files inside data_dir with byte sizes."""
    if not data_dir.exists() or not data_dir.is_dir():
        return []
    resolved_dir = data_dir.resolve()
    files: list[dict[str, Any]] = []
    # Sort by (len(stem), name) so yearly archives (traffic_2026.csv) are read
    # before monthly archives (traffic_2026-11.csv) and fresher monthly rows win.
    for entry in sorted(data_dir.iterdir(), key=lambda f: (len(f.stem), f.name)):
        if entry.is_symlink() or not entry.is_file() or not _CSV_FILE_RE.match(entry.name):
            continue
        try:
            if not entry.resolve().is_relative_to(resolved_dir):
                continue
            size = entry.stat().st_size
        except OSError:
            continue
        files.append({"name": entry.name, "size_bytes": size})
    return files


def query_csv_vault(
    data_dir: Path,
    *,
    repo_name: Optional[str] = None,
    days: int = 90,
    granularity: str = "daily",
    validate_owner_repo_fn: Optional[Callable[[str, str], tuple[str, str]]] = None,
) -> dict[str, Any]:
    """Query historical GitHub traffic metrics from local traffic_*.csv archives offline."""
    safe_days = max(1, min(int(days), 3650))
    clean_granularity = (granularity or "daily").strip().lower()
    if clean_granularity not in VALID_GRANULARITIES:
        raise ValueError(f"granularity must be one of {list(VALID_GRANULARITIES)}.")

    if repo_name:
        if validate_owner_repo_fn is None:
            from gitlytics.core.validation import validate_owner_repo as validate_owner_repo_fn
        owner, _, repo = repo_name.partition("/")
        clean_owner, clean_repo = validate_owner_repo_fn(owner, repo)
        repo_filter = f"{clean_owner}/{clean_repo}".lower()
    else:
        repo_filter = None

    if not data_dir.exists() or not data_dir.is_dir():
        empty: dict[str, Any] = {
            "data_dir": str(data_dir),
            "files_read": 0,
            "files_skipped": 0,
            "row_count": 0,
            "granularity": clean_granularity,
            "repositories": [],
            "by_repo": [],
            "meta": {
                "source": "local_csv_vault",
                "window_days": safe_days,
                "files_read": 0,
                "files_skipped": 0,
                "row_count": 0,
                "truncated": False,
            },
        }
        if clean_granularity == "daily":
            empty["rows"] = []
        elif clean_granularity == "weekly":
            empty["weekly"] = []
        return empty

    cutoff = (datetime.now(timezone.utc) - timedelta(days=safe_days)).strftime("%Y-%m-%d")
    all_rows: list[dict[str, Any]] = []
    all_cols: set[str] = set()
    files_read = 0
    files_skipped = 0

    resolved_dir = data_dir.resolve()
    for entry in sorted(data_dir.iterdir(), key=lambda f: (len(f.stem), f.name)):
        if entry.is_symlink() or not entry.is_file() or not _CSV_FILE_RE.match(entry.name):
            continue
        try:
            if not entry.resolve().is_relative_to(resolved_dir):
                continue
        except OSError:
            continue
        if not csv_archive_may_overlap_cutoff(entry.name, cutoff):
            files_skipped += 1
            continue
        try:
            cols, rows = read_vault_csv_cached(entry)
            col_set = {str(c).strip().lower() for c in cols}
            if "date" not in col_set or not ({"repository", "repo"} & col_set):
                continue
            if rows:
                all_cols.update(cols)
                all_rows.extend(rows)
                files_read += 1
        except Exception as exc:
            logger.warning("Skipping unreadable CSV %s: %s", entry.name, exc)

    if not all_rows:
        empty_res: dict[str, Any] = {
            "data_dir": str(data_dir),
            "files_read": files_read,
            "files_skipped": files_skipped,
            "row_count": 0,
            "granularity": clean_granularity,
            "repositories": [],
            "by_repo": [],
            "meta": {
                "source": "local_csv_vault",
                "window_days": safe_days,
                "files_read": files_read,
                "files_skipped": files_skipped,
                "row_count": 0,
                "truncated": False,
            },
        }
        if clean_granularity == "daily":
            empty_res["rows"] = []
        elif clean_granularity == "weekly":
            empty_res["weekly"] = []
        return empty_res

    repo_col = "repo" if "repo" in all_cols else ("repository" if "repository" in all_cols else None)
    has_date = "date" in all_cols

    filtered: list[dict[str, Any]] = []
    for row in all_rows:
        if repo_filter and repo_col:
            if str(row.get(repo_col, "")).lower() != repo_filter:
                continue
        if has_date and str(row.get("date", "")) < cutoff:
            continue
        filtered.append(row)

    if has_date and len(filtered) > 1:
        filtered.sort(key=lambda r: str(r.get("date", "")))

    if repo_col and has_date:
        deduped_map: dict[tuple[str, str], dict[str, Any]] = {}
        for row in filtered:
            key = (str(row.get(repo_col, "")), str(row.get("date", "")))
            deduped_map[key] = row
        deduped = list(deduped_map.values())
    else:
        deduped = filtered

    per_repo_totals: dict[str, dict[str, Any]] = {}
    total_views = 0
    total_uv = 0
    total_clones = 0
    total_uc = 0
    for row in deduped:
        rv = str(row.get(repo_col)) if (repo_col and not is_nullish(row.get(repo_col))) else None
        views = safe_int(row.get("views"))
        uv = safe_int(row.get("unique_visitors"))
        clones = safe_int(row.get("clones"))
        uc = safe_int(row.get("unique_cloners"))
        total_views += views
        total_uv += uv
        total_clones += clones
        total_uc += uc
        if rv:
            bucket = per_repo_totals.get(rv)
            if bucket is None:
                bucket = {
                    "repo": rv,
                    "days_with_data": 0,
                    "views": 0,
                    "unique_visitors": 0,
                    "clones": 0,
                    "unique_cloners": 0,
                }
                per_repo_totals[rv] = bucket
            bucket["days_with_data"] += 1
            bucket["views"] += views
            bucket["unique_visitors"] += uv
            bucket["clones"] += clones
            bucket["unique_cloners"] += uc

    repos_found = sorted(per_repo_totals.keys())
    by_repo = sorted(per_repo_totals.values(), key=lambda x: (x["views"], x["repo"]), reverse=True)
    clone_ratio = round(total_uc / total_uv, 4) if total_uv > 0 else 0.0
    summary = {
        "total_views": total_views,
        "total_unique_visitors": total_uv,
        "total_clones": total_clones,
        "total_unique_cloners": total_uc,
        "clone_to_visitor_ratio": clone_ratio,
        "earliest_date": str(deduped[0].get("date", "")) if (deduped and has_date) else None,
        "latest_date": str(deduped[-1].get("date", "")) if (deduped and has_date) else None,
    }
    truncated_rows = clean_granularity == "daily" and len(deduped) > 365
    out: dict[str, Any] = {
        "data_dir": str(data_dir),
        "files_read": files_read,
        "files_skipped": files_skipped,
        "row_count": len(deduped),
        "granularity": clean_granularity,
        "repositories": repos_found,
        "summary": summary,
        "by_repo": by_repo,
        "meta": {
            "source": "local_csv_vault",
            "window_days": safe_days,
            "files_read": files_read,
            "files_skipped": files_skipped,
            "row_count": len(deduped),
            "truncated": truncated_rows,
        },
    }
    if clean_granularity == "daily":
        out["rows"] = [
            {k: ("" if is_nullish(v) else v) for k, v in row.items()}
            for row in deduped[-365:]
        ]
    elif clean_granularity == "weekly":
        out["weekly"] = aggregate_weekly_rows(deduped)
    return out


__all__ = [
    "aggregate_weekly_rows",
    "csv_archive_may_overlap_cutoff",
    "list_vault_files",
    "query_csv_vault",
    "read_vault_csv_cached",
]
