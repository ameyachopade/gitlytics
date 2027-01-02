# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""GitHub CODEOWNERS parser, ownership drift detector, and PR review triage ranker."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import math
import re
from typing import Any, Mapping, Optional, Sequence

from .classifier import classify_author
from .models import _SerializableModel

_CHAR_RANGE_RE = re.compile(r"\[[^\]]+\]")
_AI_LABEL_MARKERS = (
    "ai-authored",
    "ai-assisted",
    "ai-generated",
    "copilot",
    "claude",
    "codex",
    "cursor",
    "devin",
    "antigravity",
)
_RISK_WEIGHTS: dict[str, float] = {
    "critical": 3.5,
    "high": 3.0,
    "medium": 1.75,
    "low": 1.0,
}


@dataclass(frozen=True)
class CodeownerRule(_SerializableModel):
    """Single parsed rule from a GitHub CODEOWNERS file."""

    pattern: str
    owners: tuple[str, ...]
    line_number: int


def _normalize_repo_path(path: str) -> str:
    """Normalize a repository-relative file path to POSIX format without leading slashes."""
    clean = (path or "").replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    clean = clean.lstrip("/").rstrip("/")
    return clean


def _parse_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _normalize_owner_key(owner: str) -> str:
    """Canonical lowercase key for comparing CODEOWNERS handles against contributor logins."""
    clean = (owner or "").strip()
    if clean.startswith("@"):
        clean = clean[1:]
    return clean.strip().lower()


def _is_team_owner(owner: str) -> bool:
    clean = (owner or "").strip()
    return clean.startswith("@") and "/" in clean


def _format_owner_handle(author: str) -> str:
    """Format a human contributor handle as a valid CODEOWNERS token."""
    clean = (author or "").strip()
    if not clean:
        return ""
    if clean.startswith("@") or "@" in clean:
        return clean
    return f"@{clean}"


def _tokenize_codeowners_line(stripped: str) -> tuple[str, str, list[str]]:
    """Split a non-comment CODEOWNERS line into (raw_pattern, unescaped_pattern, owners).

    Preserves backslash-escaped spaces inside the path pattern and strips inline
    ``#`` comments appearing after whitespace.
    """
    raw_chars: list[str] = []
    pattern_chars: list[str] = []
    idx = 0
    length = len(stripped)

    while idx < length:
        ch = stripped[idx]
        if ch == "\\" and idx + 1 < length:
            nxt = stripped[idx + 1]
            if nxt == " ":
                raw_chars.append("\\ ")
                pattern_chars.append(" ")
                idx += 2
                continue
            if nxt == "#":
                raw_chars.append("\\#")
                pattern_chars.append("\\#")
                idx += 2
                continue
        if ch in (" ", "\t"):
            break
        raw_chars.append(ch)
        pattern_chars.append(ch)
        idx += 1

    raw_pattern = "".join(raw_chars)
    unescaped_pattern = "".join(pattern_chars)
    remainder = stripped[idx:].strip()

    owners: list[str] = []
    if remainder:
        for token in remainder.split():
            if token.startswith("#"):
                break
            if token not in owners:
                owners.append(token)
    return raw_pattern, unescaped_pattern, owners


def parse_codeowners(content: str) -> tuple[list[CodeownerRule], list[dict[str, Any]]]:
    """Parse a GitHub CODEOWNERS file into ordered rules and syntax warnings.

    Ignores blank lines and ``#`` comments, supports inline comments and escaped
    spaces, and flags unsupported ``.gitignore`` constructs (``!`` negation,
    ``[a-z]`` character ranges, and ``\\#`` escaped hashes) with 1-based line numbers.
    """
    rules: list[CodeownerRule] = []
    warnings: list[dict[str, Any]] = []

    if not content:
        return rules, warnings

    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.rstrip("\r\n").lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            continue

        raw_pattern, pattern, owners = _tokenize_codeowners_line(stripped)
        if not raw_pattern:
            continue

        line_invalid = False
        if raw_pattern.startswith("!"):
            warnings.append(
                {
                    "line_number": line_number,
                    "pattern": raw_pattern,
                    "code": "negation_unsupported",
                    "message": "Negation patterns starting with '!' are not supported in GitHub CODEOWNERS.",
                }
            )
            line_invalid = True

        if r"\#" in raw_pattern:
            warnings.append(
                {
                    "line_number": line_number,
                    "pattern": raw_pattern,
                    "code": "escaped_hash_unsupported",
                    "message": "Escaped hashes ('\\#') are not supported in GitHub CODEOWNERS.",
                }
            )
            line_invalid = True

        if _CHAR_RANGE_RE.search(raw_pattern):
            warnings.append(
                {
                    "line_number": line_number,
                    "pattern": raw_pattern,
                    "code": "character_range_unsupported",
                    "message": "Character ranges such as '[a-z]' are not supported in GitHub CODEOWNERS.",
                }
            )
            line_invalid = True

        if line_invalid:
            continue

        rules.append(
            CodeownerRule(
                pattern=pattern,
                owners=tuple(owners),
                line_number=line_number,
            )
        )

    return rules, warnings


_MAX_CODEOWNER_PATTERN_LEN = 512


def _segment_matches(pattern_seg: str, path_seg: str) -> bool:
    """Linear-time two-pointer wildcard matcher supporting '*' and '?' without backtracking."""
    p_idx = 0
    s_idx = 0
    star_idx = -1
    match_idx = 0
    p_len = len(pattern_seg)
    s_len = len(path_seg)

    while s_idx < s_len:
        if p_idx < p_len and (pattern_seg[p_idx] == "?" or pattern_seg[p_idx] == path_seg[s_idx]):
            p_idx += 1
            s_idx += 1
        elif p_idx < p_len and pattern_seg[p_idx] == "*":
            while p_idx < p_len and pattern_seg[p_idx] == "*":
                p_idx += 1
            star_idx = p_idx - 1
            match_idx = s_idx
        elif star_idx != -1:
            p_idx = star_idx + 1
            match_idx += 1
            s_idx = match_idx
        else:
            return False

    while p_idx < p_len and pattern_seg[p_idx] == "*":
        p_idx += 1
    return p_idx == p_len


def _match_segments_dp(pat_segs: tuple[str, ...], path_segs: tuple[str, ...], *, exact_end: bool) -> bool:
    """Iterative DP glob matcher over POSIX path segments supporting '**' without regex backtracking."""
    m = len(pat_segs)
    n = len(path_segs)
    # dp[j] indicates whether pat_segs[:i] matches path_segs[:j].
    dp = [False] * (n + 1)
    dp[0] = True

    for i in range(m):
        pat = pat_segs[i]
        next_dp = [False] * (n + 1)
        if pat == "**":
            running = False
            for j in range(n + 1):
                running = running or dp[j]
                next_dp[j] = running
        else:
            for j in range(1, n + 1):
                if dp[j - 1] and _segment_matches(pat, path_segs[j - 1]):
                    next_dp[j] = True
        dp = next_dp

    if exact_end:
        return dp[n]
    return any(dp[1:])


@lru_cache(maxsize=512)
def _parse_codeowner_pattern_spec(
    pattern: str,
) -> tuple[bool, bool, bool, tuple[str, ...]] | None:
    """Pre-parse a CODEOWNERS pattern into (anchored, dir_only, last_is_wildcard, segments)."""
    pat = (pattern or "").strip()
    if not pat or len(pat) > _MAX_CODEOWNER_PATTERN_LEN:
        return None

    dir_only = pat.endswith("/")
    core = pat.rstrip("/")
    if not core:
        return None

    # GitHub CODEOWNERS anchors patterns containing any leading or interior slash.
    anchored = core.startswith("/") or ("/" in core)
    core = core.lstrip("/")
    raw_segments = [seg for seg in core.split("/") if seg]
    if not raw_segments:
        return None

    segments: list[str] = []
    for seg in raw_segments:
        if seg == "**" and segments and segments[-1] == "**":
            continue
        segments.append(seg)

    last_is_wildcard = ("*" in segments[-1]) or ("?" in segments[-1])
    return anchored, dir_only, last_is_wildcard, tuple(segments)


def _codeowner_pattern_matches(pattern: str, normalized_path: str) -> bool:
    spec = _parse_codeowner_pattern_spec(pattern)
    if spec is None or not normalized_path:
        return False

    anchored, dir_only, last_is_wildcard, segments = spec
    if segments == ("**",):
        return True

    path_segs = tuple(seg for seg in normalized_path.split("/") if seg)
    if not path_segs:
        return False

    start_indices = (0,) if anchored else range(len(path_segs))
    for start in start_indices:
        sub_path = path_segs[start:]
        if dir_only:
            # Directory-only rule must match a proper directory prefix (at least 1 file segment after it).
            if len(sub_path) < 2:
                continue
            if _match_segments_dp(segments, sub_path[:-1], exact_end=False):
                return True
        elif segments[-1] == "**":
            if _match_segments_dp(segments, sub_path, exact_end=True):
                return True
        elif last_is_wildcard:
            if _match_segments_dp(segments, sub_path, exact_end=True):
                return True
        else:
            # Plain file or directory pattern matches the exact path or any descendant under it.
            if _match_segments_dp(segments, sub_path, exact_end=False):
                return True
    return False


def resolve_codeowners_for_path(
    path: str,
    rules: Sequence[CodeownerRule],
) -> tuple[str, ...]:
    """Resolve effective CODEOWNERS for a repository path using GitHub last-match-wins."""
    normalized = _normalize_repo_path(path)
    if not normalized or not rules:
        return ()

    resolved: tuple[str, ...] = ()
    for rule in rules:
        if _codeowner_pattern_matches(rule.pattern, normalized):
            resolved = tuple(rule.owners)
    return resolved


def _extract_file_contributors(
    entry: Mapping[str, Any],
    safe_inactive_days: int,
) -> list[dict[str, Any]]:
    """Extract normalized contributor records from a file ownership entry."""
    records: dict[str, dict[str, Any]] = {}

    def _upsert(
        raw_name: str,
        *,
        commits: int = 1,
        inactive_days: Optional[int] = None,
        is_active: Optional[bool] = None,
        email: str = "",
    ) -> None:
        clean_name = (raw_name or "").strip()
        if not clean_name:
            return
        key = _normalize_owner_key(clean_name)
        if not key:
            return
        classified = classify_author(clean_name.lstrip("@"), email=email)
        days_val = int(inactive_days) if inactive_days is not None else None
        if is_active is None:
            active_val = True if days_val is None else (days_val <= safe_inactive_days)
        else:
            active_val = bool(is_active) and (days_val is None or days_val <= safe_inactive_days)

        prev = records.get(key)
        if prev is None:
            records[key] = {
                "key": key,
                "display": clean_name.lstrip("@"),
                "commits": max(0, int(commits)),
                "inactive_days": days_val,
                "is_active": active_val,
                "is_bot": classified.is_bot,
            }
        else:
            prev["commits"] = max(prev["commits"], max(0, int(commits)))
            if days_val is not None:
                prev["inactive_days"] = (
                    days_val if prev["inactive_days"] is None else min(prev["inactive_days"], days_val)
                )
            prev["is_active"] = prev["is_active"] or active_val

    raw_list = entry.get("contributors") or entry.get("top_authors") or entry.get("active_authors")
    if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
        for item in raw_list:
            if isinstance(item, str):
                _upsert(item, commits=1, inactive_days=0, is_active=True)
            elif isinstance(item, Mapping):
                name = str(item.get("login") or item.get("author") or item.get("name") or "").strip()
                if not name:
                    continue
                commits_raw = item.get("commits")
                if commits_raw is None:
                    commits_raw = item.get("touches", 1)
                days_raw = item.get("inactive_days")
                days_int = int(days_raw) if days_raw is not None else None
                active_raw = item.get("is_active")
                active_bool = bool(active_raw) if isinstance(active_raw, bool) else None
                _upsert(
                    name,
                    commits=int(commits_raw or 0),
                    inactive_days=days_int,
                    is_active=active_bool,
                    email=str(item.get("email") or ""),
                )

    raw_map = entry.get("authors") or entry.get("author_activity")
    if isinstance(raw_map, Mapping):
        for raw_name, meta in raw_map.items():
            if isinstance(meta, Mapping):
                days_raw = meta.get("inactive_days")
                days_int = int(days_raw) if days_raw is not None else None
                active_raw = meta.get("is_active")
                active_bool = bool(active_raw) if isinstance(active_raw, bool) else None
                commits_val = int(meta.get("commits") or meta.get("touches") or 1)
                _upsert(
                    str(raw_name),
                    commits=commits_val,
                    inactive_days=days_int,
                    is_active=active_bool,
                    email=str(meta.get("email") or ""),
                )
            elif isinstance(meta, (int, float)):
                days_int = max(0, int(meta))
                _upsert(
                    str(raw_name),
                    commits=1,
                    inactive_days=days_int,
                    is_active=days_int <= safe_inactive_days,
                )

    primary = str(entry.get("primary_author") or "").strip()
    if primary:
        primary_days_raw = entry.get("primary_author_inactive_days")
        primary_days = int(primary_days_raw) if primary_days_raw is not None else None
        primary_inactive_raw = entry.get("primary_author_inactive")
        if isinstance(primary_inactive_raw, bool):
            primary_active = not primary_inactive_raw
            if primary_inactive_raw and primary_days is None:
                primary_days = safe_inactive_days + 1
        elif primary_days is not None:
            primary_active = primary_days <= safe_inactive_days
        else:
            primary_active = True
        touches_val = int(entry.get("touches") or entry.get("commits") or 1)
        _upsert(
            primary,
            commits=touches_val,
            inactive_days=primary_days,
            is_active=primary_active,
        )

    return sorted(records.values(), key=lambda r: (-r["commits"], r["key"]))


def detect_codeowners_drift(
    rules: Sequence[CodeownerRule],
    hotspots: Sequence[Mapping[str, Any]],
    ownership_by_file: Mapping[str, Mapping[str, Any]],
    *,
    inactive_days: int = 180,
) -> dict[str, Any]:
    """Detect unowned hotspots, stale/absent CODEOWNERS, and copyable patch suggestions.

    Compares resolved CODEOWNERS rules against file hotspots and git ownership
    activity, excluding bots from suggested human replacements.
    """
    safe_inactive_days = max(1, int(inactive_days))

    # Normalize ownership map and aggregate repo-wide contributor activity.
    norm_ownership: dict[str, Mapping[str, Any]] = {}
    file_contributors: dict[str, list[dict[str, Any]]] = {}
    global_activity: dict[str, dict[str, Any]] = {}

    for raw_path, entry in ownership_by_file.items():
        if not isinstance(entry, Mapping):
            continue
        norm_path = _normalize_repo_path(str(raw_path))
        if not norm_path:
            continue
        norm_ownership[norm_path] = entry
        contribs = _extract_file_contributors(entry, safe_inactive_days)
        file_contributors[norm_path] = contribs
        for rec in contribs:
            key = rec["key"]
            prev = global_activity.get(key)
            if prev is None:
                global_activity[key] = dict(rec)
            else:
                prev["commits"] += rec["commits"]
                if rec["inactive_days"] is not None:
                    prev["inactive_days"] = (
                        rec["inactive_days"]
                        if prev["inactive_days"] is None
                        else min(prev["inactive_days"], rec["inactive_days"])
                    )
                prev["is_active"] = prev["is_active"] or rec["is_active"]

    has_contributor_history = bool(global_activity)

    # Normalize hotspot list while preserving input priority order.
    normalized_hotspots: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for hs in hotspots:
        if not isinstance(hs, Mapping):
            continue
        norm_path = _normalize_repo_path(str(hs.get("file") or hs.get("path") or ""))
        if not norm_path or norm_path in seen_paths:
            continue
        seen_paths.add(norm_path)
        touches = int(hs.get("touches") or hs.get("commits") or 0)
        raw_score = hs.get("score")
        if raw_score is None:
            raw_score = hs.get("hotspot_score")
        if raw_score is None:
            raw_score = touches
        try:
            score_val = float(raw_score or 0.0)
        except (TypeError, ValueError):
            score_val = 0.0
        normalized_hotspots.append({"file": norm_path, "touches": touches, "score": score_val})

    def _suggest_active_humans(path: str, limit: int = 2) -> list[str]:
        candidates = [
            rec
            for rec in file_contributors.get(path, ())
            if rec["is_active"] and not rec["is_bot"]
        ]
        handles: list[str] = []
        for rec in candidates[:limit]:
            handle = _format_owner_handle(rec["display"])
            if handle and handle not in handles:
                handles.append(handle)
        return handles

    unowned_hotspots: list[dict[str, Any]] = []
    stale_owner_hotspots: list[dict[str, Any]] = []
    stale_owner_index: dict[str, dict[str, Any]] = {}
    patch_suggestions: list[str] = []
    owned_count = 0
    active_owned_count = 0

    for hs in normalized_hotspots:
        path = hs["file"]
        declared = resolve_codeowners_for_path(path, rules)
        suggested = _suggest_active_humans(path)

        if not declared:
            unowned_hotspots.append(
                {
                    "file": path,
                    "declared_owners": [],
                    "suggested_owners": suggested,
                    "touches": hs["touches"],
                    "score": hs["score"],
                    "reason": "no_matching_codeowners_rule",
                }
            )
            if suggested:
                patch_line = f"/{path} {' '.join(suggested)}"
                if patch_line not in patch_suggestions:
                    patch_suggestions.append(patch_line)
            continue

        owned_count += 1
        stale_for_file: list[str] = []
        stale_details: list[dict[str, Any]] = []
        active_declared: list[str] = []

        for owner in declared:
            owner_key = _normalize_owner_key(owner)
            activity = global_activity.get(owner_key)

            # GitHub team handles (@org/team) do not appear as git commit authors;
            # treat them as valid unless explicitly marked inactive in contributor data.
            if _is_team_owner(owner):
                if activity is not None and not activity["is_active"]:
                    stale_for_file.append(owner)
                    detail = {
                        "owner": owner,
                        "reason": "inactive",
                        "inactive_days": activity["inactive_days"],
                    }
                    stale_details.append(detail)
                else:
                    active_declared.append(owner)
                continue

            if activity is not None:
                if activity["is_active"]:
                    active_declared.append(owner)
                else:
                    stale_for_file.append(owner)
                    stale_details.append(
                        {
                            "owner": owner,
                            "reason": "inactive",
                            "inactive_days": activity["inactive_days"],
                        }
                    )
            elif has_contributor_history:
                stale_for_file.append(owner)
                stale_details.append(
                    {
                        "owner": owner,
                        "reason": "absent_from_active_contributors",
                        "inactive_days": None,
                    }
                )
            else:
                active_declared.append(owner)

        if active_declared:
            active_owned_count += 1

        if stale_for_file:
            stale_owner_hotspots.append(
                {
                    "file": path,
                    "declared_owners": list(declared),
                    "stale_owners": stale_for_file,
                    "active_declared_owners": active_declared,
                    "stale_details": stale_details,
                    "suggested_owners": suggested,
                    "touches": hs["touches"],
                    "score": hs["score"],
                }
            )
            for detail in stale_details:
                owner_name = detail["owner"]
                summary = stale_owner_index.setdefault(
                    owner_name,
                    {
                        "owner": owner_name,
                        "reason": detail["reason"],
                        "inactive_days": detail["inactive_days"],
                        "files": [],
                    },
                )
                if path not in summary["files"]:
                    summary["files"].append(path)

            replacement_owners: list[str] = []
            for handle in [*active_declared, *suggested]:
                if handle not in replacement_owners:
                    replacement_owners.append(handle)
            if replacement_owners:
                patch_line = f"/{path} {' '.join(replacement_owners)}"
                if patch_line not in patch_suggestions:
                    patch_suggestions.append(patch_line)

    hotspot_count = len(normalized_hotspots)
    if hotspot_count > 0:
        coverage_pct = round((owned_count / hotspot_count) * 100.0, 1)
        active_coverage_pct = round((active_owned_count / hotspot_count) * 100.0, 1)
    elif norm_ownership:
        all_paths = list(norm_ownership.keys())
        owned_all = sum(1 for p in all_paths if resolve_codeowners_for_path(p, rules))
        coverage_pct = round((owned_all / len(all_paths)) * 100.0, 1)
        active_coverage_pct = coverage_pct
    else:
        coverage_pct = 0.0
        active_coverage_pct = 0.0

    return {
        "has_codeowners": bool(rules),
        "rule_count": len(rules),
        "inactive_days_threshold": safe_inactive_days,
        "hotspot_count": hotspot_count,
        "owned_hotspot_count": owned_count,
        "unowned_hotspot_count": len(unowned_hotspots),
        "stale_hotspot_count": len(stale_owner_hotspots),
        "coverage_pct": coverage_pct,
        "active_coverage_pct": active_coverage_pct,
        "unowned_hotspots": unowned_hotspots,
        "stale_owner_hotspots": stale_owner_hotspots,
        "stale_owners": sorted(stale_owner_index.values(), key=lambda x: (-len(x["files"]), x["owner"])),
        "patch_suggestions": patch_suggestions,
        "suggested_patch": "\n".join(patch_suggestions),
    }


def _extract_pr_author(pr: Mapping[str, Any]) -> tuple[str, str]:
    raw_author = pr.get("author")
    if isinstance(raw_author, Mapping):
        login = str(raw_author.get("login") or raw_author.get("name") or "").strip()
        email = str(raw_author.get("email") or pr.get("author_email") or "").strip()
        return login, email
    if isinstance(raw_author, str) and raw_author.strip():
        return raw_author.strip(), str(pr.get("author_email") or "").strip()
    user = pr.get("user")
    if isinstance(user, Mapping):
        login = str(user.get("login") or user.get("name") or "").strip()
        email = str(user.get("email") or pr.get("author_email") or "").strip()
        return login, email
    return "", str(pr.get("author_email") or "").strip()


def _extract_pr_files(
    pr: Mapping[str, Any],
    risk_info: Mapping[str, Any],
) -> list[str]:
    raw_files = pr.get("files")
    if raw_files is None:
        raw_files = risk_info.get("files")
    paths: list[str] = []
    if isinstance(raw_files, Sequence) and not isinstance(raw_files, (str, bytes)):
        for item in raw_files:
            if isinstance(item, str):
                norm = _normalize_repo_path(item)
            elif isinstance(item, Mapping):
                norm = _normalize_repo_path(str(item.get("path") or item.get("filename") or ""))
            else:
                norm = ""
            if norm and norm not in paths:
                paths.append(norm)
    return paths


def _extract_requested_reviewers(pr: Mapping[str, Any]) -> list[str]:
    reviewers: list[str] = []
    for field_name in ("requested_reviewers", "requested_teams"):
        raw = pr.get(field_name)
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            continue
        for item in raw:
            if isinstance(item, str) and item.strip():
                handle = _format_owner_handle(item.strip())
            elif isinstance(item, Mapping):
                name = str(item.get("login") or item.get("slug") or item.get("name") or "").strip()
                handle = _format_owner_handle(name) if name else ""
            else:
                handle = ""
            if handle and handle not in reviewers:
                reviewers.append(handle)
    return reviewers


def _is_ai_authored_pr(
    pr: Mapping[str, Any],
    risk_info: Mapping[str, Any],
    author_login: str,
    author_email: str,
) -> bool:
    for source in (pr, risk_info):
        for flag in ("ai_authored", "ai_assisted"):
            if source.get(flag) is True:
                return True

    raw_labels = pr.get("labels")
    if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes)):
        for label in raw_labels:
            label_name = (
                str(label.get("name") or "") if isinstance(label, Mapping) else str(label or "")
            ).lower()
            if any(marker in label_name for marker in _AI_LABEL_MARKERS):
                return True

    text_parts = [str(pr.get("title") or ""), str(pr.get("body") or "")]
    raw_commits = pr.get("commits")
    if isinstance(raw_commits, Sequence) and not isinstance(raw_commits, (str, bytes)):
        for commit in raw_commits:
            if isinstance(commit, Mapping):
                text_parts.append(str(commit.get("message") or commit.get("subject") or ""))
    combined_text = "\n".join(part for part in text_parts if part)
    classified = classify_author(author_login, email=author_email, message=combined_text)
    return bool(classified.ai_assisted)


def rank_pr_triage_inbox(
    open_prs: Sequence[Mapping[str, Any]],
    *,
    risk_by_pr: Mapping[int, Mapping[str, Any]],
    codeowner_rules: Sequence[CodeownerRule] = (),
    now_utc: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """Rank open pull requests for review triage by ``risk_weight * wait_hours * size_factor``.

    Emits deterministic priority scores, wait durations, suggested reviewers
    (excluding the PR author), and actionable tags: ``"High Risk"``,
    ``"Waiting >24h"``, ``"Missing Owner"``, and ``"AI-Authored"``.
    """
    ref_now = _parse_utc(now_utc) or datetime.now(timezone.utc)
    ranked: list[dict[str, Any]] = []

    for pr in open_prs:
        if not isinstance(pr, Mapping):
            continue
        state = str(pr.get("state") or "open").strip().lower()
        if state != "open" or pr.get("merged_at"):
            continue

        try:
            pr_number = int(pr.get("number") or 0)
        except (TypeError, ValueError):
            pr_number = 0

        raw_risk = risk_by_pr.get(pr_number)
        if raw_risk is None and pr_number:
            raw_risk = risk_by_pr.get(str(pr_number))  # type: ignore[arg-type]
        risk_info: Mapping[str, Any] = raw_risk if isinstance(raw_risk, Mapping) else {}

        raw_score = risk_info.get("risk_score")
        if raw_score is None:
            raw_score = risk_info.get("score")
        if raw_score is None:
            raw_score = pr.get("risk_score")
        risk_score: Optional[float] = None
        if raw_score is not None and not isinstance(raw_score, bool):
            try:
                parsed_score = float(raw_score)
                if math.isfinite(parsed_score):
                    risk_score = parsed_score
            except (TypeError, ValueError):
                risk_score = None

        explicit_assessed = risk_info.get("risk_assessed")
        if explicit_assessed is None:
            explicit_assessed = pr.get("risk_assessed")

        raw_level = str(
            risk_info.get("risk_level") or risk_info.get("level") or pr.get("risk_level") or ""
        ).strip().lower()
        if explicit_assessed is False:
            risk_level = "unknown"
            risk_score = None
            risk_assessed = False
        elif raw_level in _RISK_WEIGHTS:
            risk_level = raw_level
            risk_assessed = True
        elif risk_score is not None:
            if risk_score >= 70.0:
                risk_level = "high"
            elif risk_score >= 40.0:
                risk_level = "medium"
            else:
                risk_level = "low"
            risk_assessed = True
        else:
            # Missing risk inputs must remain explicitly unassessed rather than becoming "low".
            risk_level = "unknown"
            risk_assessed = False
        risk_weight = _RISK_WEIGHTS.get(risk_level, 1.0)

        explicit_wait = pr.get("wait_hours")
        if explicit_wait is not None:
            try:
                wait_hours = max(0.0, float(explicit_wait))
            except (TypeError, ValueError):
                wait_hours = 0.0
        else:
            opened_dt = (
                _parse_utc(pr.get("ready_for_review_at"))
                or _parse_utc(pr.get("created_at"))
                or _parse_utc(pr.get("updated_at"))
            )
            wait_hours = (
                max(0.0, (ref_now - opened_dt).total_seconds() / 3600.0)
                if opened_dt is not None
                else 0.0
            )

        additions = max(0, int(pr.get("additions") or 0))
        deletions = max(0, int(pr.get("deletions") or 0))
        size_lines = max(0, int(pr.get("changed_lines") or (additions + deletions)))
        size_factor = 1.0 + min(1.5, math.log1p(size_lines) / 6.0)

        # Keep a small wait floor inside the product so high-risk PRs still sort
        # above low-risk PRs immediately after opening.
        effective_wait = max(wait_hours, 0.1)
        priority_score = round(risk_weight * effective_wait * size_factor, 2)

        author_login, author_email = _extract_pr_author(pr)
        author_key = _normalize_owner_key(author_login)
        pr_files = _extract_pr_files(pr, risk_info)
        requested_reviewers = _extract_requested_reviewers(pr)

        matched_owners: list[str] = []
        unowned_files: list[str] = []
        if codeowner_rules and pr_files:
            for file_path in pr_files:
                file_owners = resolve_codeowners_for_path(file_path, codeowner_rules)
                if not file_owners:
                    unowned_files.append(file_path)
                for owner in file_owners:
                    if owner not in matched_owners:
                        matched_owners.append(owner)
        elif codeowner_rules and not pr_files:
            # No file list available; fall back to requested reviewers for owner presence.
            pass

        missing_owner = False
        if pr.get("has_codeowner") is False:
            missing_owner = True
        elif codeowner_rules and pr_files:
            missing_owner = bool(unowned_files) or not matched_owners
        else:
            missing_owner = not matched_owners and not requested_reviewers

        suggested_reviewers: list[str] = []
        raw_suggested = risk_info.get("suggested_reviewers")
        extra_suggested: list[str] = []
        if isinstance(raw_suggested, Sequence) and not isinstance(raw_suggested, (str, bytes)):
            for item in raw_suggested:
                handle = _format_owner_handle(str(item))
                if handle:
                    extra_suggested.append(handle)

        for candidate in [*matched_owners, *extra_suggested]:
            if _normalize_owner_key(candidate) == author_key and author_key:
                continue
            if candidate not in suggested_reviewers:
                suggested_reviewers.append(candidate)

        tags: list[str] = []
        if risk_level in ("high", "critical") or (risk_score is not None and risk_score >= 70.0):
            tags.append("High Risk")
        if wait_hours > 24.0:
            tags.append("Waiting >24h")
        if missing_owner:
            tags.append("Missing Owner")
        if _is_ai_authored_pr(pr, risk_info, author_login, author_email):
            tags.append("AI-Authored")

        ranked.append(
            {
                "number": pr_number,
                "title": str(pr.get("title") or ""),
                "author": author_login,
                "url": str(pr.get("html_url") or pr.get("url") or ""),
                "risk_level": risk_level,
                "risk_score": risk_score,
                "risk_assessed": risk_assessed,
                "risk_weight": risk_weight,
                "wait_hours": round(wait_hours, 2),
                "size_lines": size_lines,
                "size_factor": round(size_factor, 3),
                "priority_score": priority_score,
                "tags": tags,
                "codeowners": matched_owners,
                "unowned_files": unowned_files,
                "suggested_reviewers": suggested_reviewers,
                "draft": bool(pr.get("draft", False)),
            }
        )

    ranked.sort(
        key=lambda item: (
            -item["priority_score"],
            -item["risk_weight"],
            -item["wait_hours"],
            item["number"],
        )
    )
    return ranked


__all__ = [
    "CodeownerRule",
    "detect_codeowners_drift",
    "parse_codeowners",
    "rank_pr_triage_inbox",
    "resolve_codeowners_for_path",
]
