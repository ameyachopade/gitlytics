# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""AI-assisted vs. human-only PR durability scorecard.

Splits merged pull requests into aggregate cohorts (AI-assisted vs. human-only,
strictly excluding dependency and automation bots), computes cycle time, 14-day
rework, CI first-pass rate, AST blast radius, and module-level rework hotspots,
enforces minimum-sample hygiene, and never emits per-developer rankings.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Optional

from .classifier import _detect_ai_tools, _is_bot_identity, classify_author, extract_coauthors
from .hotspots import _REVERT_RE, _commit_timestamp, _extract_commit_fields, compute_14d_rework_rate
from .models import NormalizedAuthor, NormalizedCommit

_DEPENDENCY_BOT_TOKENS: tuple[str, ...] = (
    "dependabot",
    "renovate",
    "greenkeeper",
    "pyup-bot",
    "snyk-bot",
    "pre-commit-ci",
    "release-please",
    "semantic-release-bot",
    "imgbot",
    "allcontributors",
    "mergify",
    "github-actions",
    "codecov",
    "sonarcloud",
    "deepsource",
    "netlify[bot]",
    "vercel[bot]",
)

_DEPENDENCY_BOT_EMAILS: tuple[str, ...] = (
    "bot@renovateapp.com",
    "dependabot@github.com",
    "support@dependabot.com",
    "actions@github.com",
)

_AGENTIC_TOKEN_RE = re.compile(
    r"(?:^|[\s:/_\-\[\](])(?:"
    r"devin(?:[-_ ]ai)?|"
    r"sweep(?:[-_ ]ai)?|"
    r"copilot[-_ ]swe[-_ ]agent|"
    r"claude[-_ ]code|"
    r"codex|"
    r"jules|"
    r"openhands|"
    r"aider[-_ ]bot|"
    r"aider\[bot\]|"
    r"cursor[-_ ]?agent|"
    r"swe[-_ ]agent|"
    r"coding[-_ ]agent|"
    r"coder[-_ ]bot|"
    r"auto[-_ ]coder"
    r")(?:$|[\s:/_\-\[\])<])",
    re.IGNORECASE,
)

_CODING_AGENT_BOT_SUFFIXES = (
    "[bot]",
    "-bot",
    "_bot",
    " bot",
    "-agent",
    "_agent",
    " agent",
)
_CODING_AGENT_BOT_KEYWORD_RE = re.compile(r"(?:swe|coding|coder|ai[-_ ]dev|agent)", re.IGNORECASE)


def _is_coding_agent_bot_login(login: str) -> bool:
    """Linear-time bounded check for autonomous coding-agent bot logins."""
    cleaned = (login or "").strip().lower()
    if not cleaned or len(cleaned) > 256:
        return False
    if not cleaned.endswith(_CODING_AGENT_BOT_SUFFIXES):
        return False
    return bool(_CODING_AGENT_BOT_KEYWORD_RE.search(cleaned))

_TRAILER_LINE_RE = re.compile(
    r"^[ \t]*(?:co-authored-by|generated-by|authored-by|created-by|agent)[ \t]*:[^\r\n]+$",
    re.IGNORECASE | re.MULTILINE,
)

_EXPLICIT_AI_LABELS = frozenset(
    {
        "ai",
        "ai-assisted",
        "ai_assisted",
        "ai-generated",
        "ai_generated",
        "agentic",
        "copilot",
        "claude",
        "claude-code",
        "cursor",
        "codex",
        "devin",
        "aider",
        "sweep",
    }
)
_EXPLICIT_UNASSISTED_LABELS = frozenset(
    {
        "unassisted",
        "human-authored",
        "human_authored",
        "human-only",
        "human_only",
    }
)
_HEURISTIC_BRANCH_PREFIXES = (
    "ai/",
    "agent/",
    "copilot/",
    "claude/",
    "codex/",
    "cursor/",
    "devin/",
    "sweep/",
    "aider/",
)


def _extract_label_names(change: Mapping[str, Any]) -> list[str]:
    raw_labels = change.get("labels") or ()
    if not isinstance(raw_labels, Sequence) or isinstance(raw_labels, (str, bytes)):
        return []
    names: list[str] = []
    for item in raw_labels:
        if isinstance(item, str) and item.strip():
            names.append(item.strip().lower())
        elif isinstance(item, Mapping):
            name = str(item.get("name") or "").strip().lower()
            if name:
                names.append(name)
    return names


def classify_attribution(change: Mapping[str, Any]) -> dict[str, Any]:
    """Classify AI attribution using explicit metadata first, then labeled heuristics.

    Keeps explicit unassisted declarations strictly separate from unknown changes
    and returns evidence strings explaining how the classification was reached.
    """
    if not isinstance(change, Mapping) or not change:
        return {"kind": "unknown", "confidence": "unknown", "evidence": []}

    explicit_ai_evidence: list[str] = []

    if change.get("ai_assisted") is True:
        explicit_ai_evidence.append("explicit:ai_assisted")

    raw_tools = change.get("ai_tools")
    if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
        for tool in raw_tools:
            clean = str(tool or "").strip().lower()
            if clean:
                explicit_ai_evidence.append(f"explicit:ai_tools:{clean}")

    # Check explicit co-author fields (string or list of strings).
    coauthor_entries: list[str] = []
    for key in ("co_authored_by", "coauthors"):
        raw = change.get(key)
        if isinstance(raw, str) and raw.strip():
            coauthor_entries.append(raw.strip())
        elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    coauthor_entries.append(entry.strip())

    for entry in coauthor_entries:
        detected = _detect_ai_tools(entry)
        if detected:
            for tool in detected:
                explicit_ai_evidence.append(f"trailer:co-authored-by:{tool}")
        elif _AGENTIC_TOKEN_RE.search(entry):
            explicit_ai_evidence.append("trailer:co-authored-by:agent")

    # Check explicit commit/PR trailers in messages.
    messages = _extract_pr_messages(change, {})
    for msg in messages:
        for match in _TRAILER_LINE_RE.finditer(msg):
            line = match.group(0)
            detected = _detect_ai_tools(line)
            if detected:
                for tool in detected:
                    explicit_ai_evidence.append(f"trailer:{tool}")
            elif _AGENTIC_TOKEN_RE.search(line):
                explicit_ai_evidence.append("trailer:agent")

    # Check explicit AI labels.
    labels = _extract_label_names(change)
    for lbl in labels:
        if lbl in _EXPLICIT_AI_LABELS:
            explicit_ai_evidence.append(f"label:{lbl}")

    if explicit_ai_evidence:
        return {
            "kind": "ai_assisted",
            "confidence": "confirmed",
            "evidence": list(dict.fromkeys(explicit_ai_evidence)),
        }

    # Explicit unassisted declarations are kept distinct from unknown.
    explicit_unassisted: list[str] = []
    if change.get("ai_assisted") is False:
        explicit_unassisted.append("explicit:ai_assisted_false")
    if change.get("human_authored") is True:
        explicit_unassisted.append("explicit:human_authored")
    if change.get("unassisted") is True:
        explicit_unassisted.append("explicit:unassisted")
    for lbl in labels:
        if lbl in _EXPLICIT_UNASSISTED_LABELS:
            explicit_unassisted.append(f"label:{lbl}")

    if explicit_unassisted:
        return {
            "kind": "unassisted",
            "confidence": "confirmed",
            "evidence": list(dict.fromkeys(explicit_unassisted)),
        }

    # Labeled heuristics second: branch naming or coding-agent bot identity.
    heuristic_evidence: list[str] = []
    branch = _extract_pr_branch(change)[:256]
    if branch:
        low_branch = branch.lower()
        if any(low_branch.startswith(prefix) for prefix in _HEURISTIC_BRANCH_PREFIXES) or _AGENTIC_TOKEN_RE.search(branch):
            heuristic_evidence.append(f"heuristic:branch:{branch}")

    login, email = _extract_pr_author(change)
    if (login or email) and not _is_dependency_bot(login, email):
        ident = f"{login} {email}"[:512]
        if _AGENTIC_TOKEN_RE.search(ident) or _is_coding_agent_bot_login(login) or _detect_ai_tools(ident):
            heuristic_evidence.append(f"heuristic:author:{login or email}")

    if heuristic_evidence:
        return {
            "kind": "ai_assisted",
            "confidence": "inferred",
            "evidence": list(dict.fromkeys(heuristic_evidence)),
        }

    return {"kind": "unknown", "confidence": "unknown", "evidence": []}


def evaluate_review_concentration(
    reviews: Sequence[Mapping[str, Any]],
    *,
    min_reviews: int = 10,
    concentration_threshold_pct: float = 50.0,
) -> dict[str, Any]:
    """Check aggregate review concentration without emitting individual ratings.

    Enforces a minimum floor of 10 observed reviews before surfacing an overload
    warning so tiny review samples never trigger false concentration alerts.
    """
    safe_min = max(10, int(min_reviews))
    counts_by_reviewer: dict[str, int] = {}
    observed = 0

    for item in reviews:
        if not isinstance(item, Mapping):
            continue
        raw_reviewer = item.get("reviewer") or item.get("author") or item.get("user")
        if isinstance(raw_reviewer, Mapping):
            login = str(raw_reviewer.get("login") or raw_reviewer.get("name") or "").strip().lower()
            email = str(raw_reviewer.get("email") or "").strip().lower()
        else:
            login = str(raw_reviewer or "").strip().lower()
            email = str(item.get("reviewer_email") or "").strip().lower()
        if not login and not email:
            continue
        if _is_dependency_bot(login, email) or _is_bot_identity(login, email):
            continue
        key = login or email
        counts_by_reviewer[key] = counts_by_reviewer.get(key, 0) + 1
        observed += 1

    unique_reviewers = len(counts_by_reviewer)
    if observed < safe_min or unique_reviewers == 0:
        return {
            "observed_reviews": observed,
            "min_reviews": safe_min,
            "unique_reviewers": unique_reviewers,
            "top_reviewer_share_pct": None,
            "overload_warning": False,
            "sufficient_sample": False,
        }

    top_count = max(counts_by_reviewer.values())
    top_share = round((top_count / float(observed)) * 100.0, 1)
    return {
        "observed_reviews": observed,
        "min_reviews": safe_min,
        "unique_reviewers": unique_reviewers,
        "top_reviewer_share_pct": top_share,
        "overload_warning": top_share >= float(concentration_threshold_pct),
        "sufficient_sample": True,
    }


def compute_cohort_survival(
    prs: Sequence[Mapping[str, Any]],
    commits: Sequence[Mapping[str, Any]],
    *,
    now_utc: Optional[datetime] = None,
    min_cohort_size: int = 3,
    horizons: Sequence[int] = (7, 30, 90),
) -> dict[str, Any]:
    """Compute mature 7/30/90-day cohort survival with complementary suppression.

    Changes younger than a horizon are excluded from that horizon's eligibility
    denominator. When any non-empty cohort falls below the minimum PR floor,
    related totals, shares, and cross-cohort deltas are withheld so the suppressed
    cohort cannot be reconstructed by subtraction.
    """
    safe_min = max(3, int(min_cohort_size))
    safe_horizons = tuple(sorted({max(1, int(h)) for h in horizons}))
    ref_now_ts = (
        _parse_iso_timestamp(now_utc)
        if now_utc is not None
        else datetime.now(timezone.utc).timestamp()
    )
    if ref_now_ts is None:
        ref_now_ts = datetime.now(timezone.utc).timestamp()

    commit_events_by_file: dict[str, list[tuple[float, str]]] = {}
    commit_files_by_sha: dict[str, list[str]] = {}
    for commit in commits:
        sha, _, date, _, files = _extract_commit_fields(commit)
        ts = _commit_timestamp(date)
        norm_paths: list[str] = []
        for raw_path, _, _ in files:
            norm = _normalize_path(raw_path)
            if not norm:
                continue
            norm_paths.append(norm)
            if ts != float("-inf"):
                commit_events_by_file.setdefault(norm, []).append((ts, sha))
        if sha:
            commit_files_by_sha[sha] = norm_paths
    for events in commit_events_by_file.values():
        events.sort(key=lambda item: item[0])

    cohort_keys = ("ai_assisted", "unassisted", "unknown")
    raw_buckets: dict[str, dict[str, Any]] = {
        key: {
            "pr_count": 0,
            "eligible": {h: 0 for h in safe_horizons},
            "survived": {h: 0 for h in safe_horizons},
        }
        for key in cohort_keys
    }

    for pr in prs:
        if not isinstance(pr, Mapping) or not _is_merged_pr(pr):
            continue
        login, email = _extract_pr_author(pr)
        if _is_dependency_bot(login, email):
            continue
        attribution = classify_attribution(pr)
        kind = attribution["kind"]
        if kind not in raw_buckets:
            kind = "unknown"
        bucket = raw_buckets[kind]
        bucket["pr_count"] += 1

        merged_ts = _parse_iso_timestamp(pr.get("merged_at"))
        if merged_ts is None:
            continue
        age_seconds = ref_now_ts - merged_ts
        if age_seconds < 0.0:
            continue

        pr_files = _extract_pr_files(pr, commit_files_by_sha)
        pr_shas = _extract_pr_shas(pr)

        for h in safe_horizons:
            h_seconds = float(h) * 86400.0
            if age_seconds < h_seconds:
                continue
            bucket["eligible"][h] += 1

            explicit_survived = pr.get(f"survived_{h}d")
            if isinstance(explicit_survived, bool):
                if explicit_survived:
                    bucket["survived"][h] += 1
                continue

            reworked = False
            for path in pr_files:
                for ev_ts, ev_sha in commit_events_by_file.get(path, ()):
                    if ev_sha and ev_sha in pr_shas:
                        continue
                    delta_s = ev_ts - merged_ts
                    if delta_s <= 0.0:
                        continue
                    if delta_s <= h_seconds:
                        reworked = True
                        break
                if reworked:
                    break
            if not reworked:
                bucket["survived"][h] += 1

    suppressed_cohorts = [
        key for key in cohort_keys if 0 < raw_buckets[key]["pr_count"] < safe_min
    ]
    cohort_level_suppression = len(suppressed_cohorts) > 0
    # Track horizons where any cohort has a non-zero eligible count below the floor
    # so totals and deltas cannot be used to reconstruct the suppressed horizon cell.
    suppressed_horizons = [
        h
        for h in safe_horizons
        if any(0 < raw_buckets[k]["eligible"][h] < safe_min for k in cohort_keys)
    ]
    suppressed_horizons_set = set(suppressed_horizons)
    complementary_suppression = cohort_level_suppression or len(suppressed_horizons) > 0
    total_prs = sum(raw_buckets[key]["pr_count"] for key in cohort_keys)

    cohorts_out: dict[str, dict[str, Any]] = {}
    for key in cohort_keys:
        bucket = raw_buckets[key]
        count = bucket["pr_count"]
        is_suppressed = key in suppressed_cohorts
        entry: dict[str, Any] = {
            "pr_count": None if is_suppressed else count,
            "share_pct": (
                None
                if (is_suppressed or cohort_level_suppression or total_prs <= 0)
                else round((count / float(total_prs)) * 100.0, 1)
            ),
            "suppressed": is_suppressed,
        }
        for h in safe_horizons:
            elig = bucket["eligible"][h]
            surv = bucket["survived"][h]
            horizon_cell_suppressed = 0 < elig < safe_min
            if is_suppressed or horizon_cell_suppressed:
                entry[f"eligible_{h}d"] = None
                entry[f"survival_{h}d"] = None
            elif elig < safe_min:
                entry[f"eligible_{h}d"] = elig
                entry[f"survival_{h}d"] = None
            else:
                entry[f"eligible_{h}d"] = elig
                entry[f"survival_{h}d"] = round((surv / float(elig)) * 100.0, 1)
        cohorts_out[key] = entry

    if cohort_level_suppression:
        totals_out: Optional[dict[str, Any]] = None
        deltas_out: Optional[dict[str, Optional[float]]] = None
    else:
        totals_out = {"total_prs": total_prs}
        deltas_out = {}
        for h in safe_horizons:
            if h in suppressed_horizons_set:
                totals_out[f"eligible_{h}d"] = None
                totals_out[f"survival_{h}d"] = None
                deltas_out[f"survival_{h}d_pp"] = None
                continue
            tot_elig = sum(raw_buckets[k]["eligible"][h] for k in cohort_keys)
            tot_surv = sum(raw_buckets[k]["survived"][h] for k in cohort_keys)
            totals_out[f"eligible_{h}d"] = tot_elig
            totals_out[f"survival_{h}d"] = (
                round((tot_surv / float(tot_elig)) * 100.0, 1)
                if tot_elig >= safe_min
                else None
            )
            ai_val = cohorts_out["ai_assisted"].get(f"survival_{h}d")
            un_val = cohorts_out["unassisted"].get(f"survival_{h}d")
            deltas_out[f"survival_{h}d_pp"] = (
                round(float(ai_val) - float(un_val), 1)
                if (ai_val is not None and un_val is not None)
                else None
            )

    return {
        "min_cohort_size": safe_min,
        "horizons_days": list(safe_horizons),
        "complementary_suppression_applied": complementary_suppression,
        "suppressed_cohorts": suppressed_cohorts,
        "suppressed_horizons": suppressed_horizons,
        "complementary_suppression_horizons": list(suppressed_horizons),
        "cohorts": cohorts_out,
        "totals": totals_out,
        "deltas": deltas_out,
    }


def _extract_pr_branch(pr: Mapping[str, Any]) -> str:
    for key in ("head_ref", "head_branch", "branch", "source_branch"):
        val = pr.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    head = pr.get("head")
    if isinstance(head, Mapping):
        ref = head.get("ref")
        if isinstance(ref, str) and ref.strip():
            return ref.strip()
    return ""


def _is_agentic_pr(
    pr: Mapping[str, Any],
    login: str,
    email: str,
    messages: Sequence[str],
    commit_authors_by_sha: Mapping[str, tuple[str, str]],
) -> bool:
    """Return True when a non-dependency PR shows autonomous coding-agent authorship."""
    if pr.get("agentic") is True or pr.get("is_agentic") is True:
        return True
    if str(pr.get("cohort") or "").strip().lower() == "agentic":
        return True

    identity = f"{login} {email}"[:512]
    if _AGENTIC_TOKEN_RE.search(identity) or _is_coding_agent_bot_login(login):
        return True

    branch = _extract_pr_branch(pr)[:256]
    if branch and _AGENTIC_TOKEN_RE.search(branch):
        return True

    for sha in _extract_pr_shas(pr):
        c_login, c_email = commit_authors_by_sha.get(sha, ("", ""))
        if c_login or c_email:
            c_ident = f"{c_login} {c_email}"[:512]
            if _AGENTIC_TOKEN_RE.search(c_ident) or _is_coding_agent_bot_login(c_login):
                return True

    for msg in messages:
        for match in _TRAILER_LINE_RE.finditer(msg):
            if _AGENTIC_TOKEN_RE.search(match.group(0)):
                return True

    return False


def _normalize_path(path: str) -> str:
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _module_for_path(path: str) -> str:
    """Group a repository-relative file path into a stable module bucket."""
    norm = _normalize_path(path)
    if not norm or "/" not in norm:
        return "(root)"
    parts = norm.split("/")
    if len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _parse_iso_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    raw = str(value).strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_dependency_bot(login: str, email: str = "") -> bool:
    """Return True for pure dependency or CI automation bots (never AI cohorts)."""
    low_login = (login or "").strip().lower()
    low_email = (email or "").strip().lower()
    if any(token in low_login for token in _DEPENDENCY_BOT_TOKENS):
        return True
    if any(marker in low_email for marker in _DEPENDENCY_BOT_EMAILS):
        return True
    return False


def _is_merged_pr(pr: Mapping[str, Any]) -> bool:
    has_merge_signal = any(key in pr for key in ("merged", "merged_at", "state"))
    if not has_merge_signal:
        return True
    if pr.get("merged") is True:
        return True
    if pr.get("merged_at"):
        return True
    if str(pr.get("state") or "").strip().lower() == "merged":
        return True
    return False


def _extract_pr_author(pr: Mapping[str, Any]) -> tuple[str, str]:
    raw_author = pr.get("author")
    if isinstance(raw_author, NormalizedAuthor):
        return raw_author.login, raw_author.email
    if isinstance(raw_author, Mapping):
        login = str(raw_author.get("login") or raw_author.get("name") or "")
        email = str(raw_author.get("email") or pr.get("author_email") or "")
        return login, email
    user = pr.get("user")
    if isinstance(user, Mapping):
        login = str(user.get("login") or user.get("name") or "")
        email = str(user.get("email") or pr.get("author_email") or "")
        return login, email
    login = str(raw_author or pr.get("author_login") or "")
    email = str(pr.get("author_email") or pr.get("email") or "")
    return login, email


def _extract_pr_files(
    pr: Mapping[str, Any],
    commit_files_by_sha: Mapping[str, list[str]],
) -> list[str]:
    seen: set[str] = set()
    files: list[str] = []

    raw_files = pr.get("files") or pr.get("changed_files_list") or ()
    if isinstance(raw_files, Sequence) and not isinstance(raw_files, (str, bytes)):
        for item in raw_files:
            if isinstance(item, str):
                norm = _normalize_path(item)
            elif isinstance(item, Mapping):
                norm = _normalize_path(str(item.get("path") or item.get("filename") or ""))
            else:
                norm = ""
            if norm and norm not in seen:
                seen.add(norm)
                files.append(norm)

    if not files:
        for sha in _extract_pr_shas(pr):
            for path in commit_files_by_sha.get(sha, ()):
                norm = _normalize_path(path)
                if norm and norm not in seen:
                    seen.add(norm)
                    files.append(norm)

    return files


def _extract_pr_shas(pr: Mapping[str, Any]) -> set[str]:
    shas: set[str] = set()
    for key in ("merge_commit_sha", "head_sha", "sha"):
        val = str(pr.get(key) or "").strip()
        if val:
            shas.add(val)
    raw_commits = pr.get("commit_shas") or pr.get("commits") or ()
    if isinstance(raw_commits, Sequence) and not isinstance(raw_commits, (str, bytes)):
        for item in raw_commits:
            if isinstance(item, str) and item.strip():
                shas.add(item.strip())
            elif isinstance(item, Mapping):
                csha = str(item.get("sha") or "").strip()
                if csha:
                    shas.add(csha)
    return shas


def _extract_pr_messages(
    pr: Mapping[str, Any],
    commit_messages_by_sha: Mapping[str, str],
) -> list[str]:
    messages: list[str] = []
    for key in ("message", "body", "title"):
        val = pr.get(key)
        if isinstance(val, str) and val.strip():
            messages.append(val)

    raw_commit_msgs = pr.get("commit_messages") or ()
    if isinstance(raw_commit_msgs, Sequence) and not isinstance(raw_commit_msgs, (str, bytes)):
        for msg in raw_commit_msgs:
            if isinstance(msg, str) and msg.strip():
                messages.append(msg)

    raw_coauthors = pr.get("coauthors") or ()
    if isinstance(raw_coauthors, Sequence) and not isinstance(raw_coauthors, (str, bytes)):
        for entry in raw_coauthors:
            if isinstance(entry, str) and entry.strip():
                line = entry.strip()
                if not line.lower().startswith("co-authored-by:"):
                    line = f"Co-authored-by: {line}"
                messages.append(line)

    raw_commits = pr.get("commits") or ()
    if isinstance(raw_commits, Sequence) and not isinstance(raw_commits, (str, bytes)):
        for item in raw_commits:
            if isinstance(item, Mapping):
                cmsg = str(item.get("message") or item.get("subject") or "").strip()
                if cmsg:
                    messages.append(cmsg)

    for sha in _extract_pr_shas(pr):
        cmsg = commit_messages_by_sha.get(sha, "")
        if cmsg:
            messages.append(cmsg)

    return messages


def _classify_pr_cohort(
    pr: Mapping[str, Any],
    commit_messages_by_sha: Mapping[str, str],
    commit_authors_by_sha: Mapping[str, tuple[str, str]],
) -> tuple[str, tuple[str, ...]]:
    """Classify a merged PR into 'ai_assisted', 'human_only', or 'excluded_bot'."""
    login, email = _extract_pr_author(pr)

    # Always exclude pure dependency/automation bots before scanning PR text so
    # dependency updates mentioning AI SDKs never enter the AI-assisted cohort.
    if _is_dependency_bot(login, email):
        return "excluded_bot", ()

    messages = _extract_pr_messages(pr, commit_messages_by_sha)
    combined_message = "\n".join(messages)
    author = classify_author(login, email=email, message=combined_message)

    tools: list[str] = list(author.ai_tools)

    # Check explicit AI metadata when upstream already normalized the PR.
    raw_tools = pr.get("ai_tools") or ()
    if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
        for tool in raw_tools:
            clean_tool = str(tool or "").strip().lower()
            if clean_tool and clean_tool not in tools:
                tools.append(clean_tool)

    # Inspect linked commit authors for AI bot authors or co-author trailers.
    for sha in _extract_pr_shas(pr):
        c_login, c_email = commit_authors_by_sha.get(sha, ("", ""))
        if c_login or c_email:
            for tool in _detect_ai_tools(f"{c_login} {c_email}"):
                if tool not in tools:
                    tools.append(tool)
        c_msg = commit_messages_by_sha.get(sha, "")
        if c_msg:
            for coauthor in extract_coauthors(c_msg):
                for tool in coauthor["ai_tools"]:
                    if tool not in tools:
                        tools.append(tool)

    explicit_ai = pr.get("ai_assisted")
    is_ai = bool(tools) or (explicit_ai is True)

    if is_ai:
        return "ai_assisted", tuple(tools)
    if author.is_bot or _is_bot_identity(login, email):
        return "excluded_bot", ()
    return "human_only", ()


def _extract_pr_cycle_hours(pr: Mapping[str, Any]) -> Optional[float]:
    for key in ("cycle_hours", "cycle_time_hours"):
        direct = _to_float(pr.get(key))
        if direct is not None and direct >= 0.0:
            return direct
    created_ts = _parse_iso_timestamp(pr.get("created_at"))
    merged_ts = _parse_iso_timestamp(pr.get("merged_at"))
    if created_ts is not None and merged_ts is not None and merged_ts >= created_ts:
        return (merged_ts - created_ts) / 3600.0
    return None


def _extract_pr_ci_first_pass(pr: Mapping[str, Any]) -> Optional[bool]:
    for key in ("ci_first_pass", "first_pass_ci", "ci_passed_first_try"):
        val = pr.get(key)
        if isinstance(val, bool):
            return val
    attempts = pr.get("ci_attempts")
    if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > 0:
        status = str(pr.get("ci_status") or pr.get("checks_conclusion") or "success").lower()
        return attempts == 1 and status in ("success", "passing", "passed", "neutral")
    status_raw = pr.get("ci_status") or pr.get("checks_conclusion")
    if isinstance(status_raw, str) and status_raw.strip():
        low = status_raw.strip().lower()
        if low in ("success", "passing", "passed"):
            return True
        if low in ("failure", "failing", "failed", "error", "timed_out"):
            return False
    return None


def _extract_pr_blast_radius(
    pr: Mapping[str, Any],
    pr_files: Sequence[str],
    normalized_ast: Mapping[str, Mapping[str, Any]],
) -> Optional[float]:
    direct = _to_float(pr.get("ast_blast_radius"))
    if direct is not None and direct >= 0.0:
        return direct
    if not normalized_ast or not pr_files:
        return None
    total_importers = 0.0
    matched = False
    for path in pr_files:
        entry = normalized_ast.get(path)
        if entry is None:
            continue
        matched = True
        val = _to_float(entry.get("incoming_importers"))
        if val is None:
            val = _to_float(entry.get("blast_radius"))
        total_importers += max(0.0, val or 0.0)
    if not matched:
        return None
    return total_importers


def compute_ai_durability_scorecard(
    prs: Sequence[Mapping[str, Any]],
    commits: Sequence[Mapping[str, Any]],
    *,
    ast_by_file: Optional[Mapping[str, Any]] = None,
    min_cohort_size: int = 3,
    now_utc: Optional[datetime] = None,
    reviews: Optional[Sequence[Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """Compare durability metrics for AI-assisted vs. human-only merged PRs.

    Excludes pure dependency bots (such as Dependabot and Renovate), enforces
    minimum-sample hygiene when either cohort falls below ``min_cohort_size``,
    and never emits individual developer rankings or surveillance lists.
    """
    safe_min = max(1, int(min_cohort_size))
    window_seconds = 14.0 * 86400.0

    normalized_ast: dict[str, Mapping[str, Any]] = {}
    if isinstance(ast_by_file, Mapping):
        for raw_path, info in ast_by_file.items():
            if isinstance(info, Mapping):
                norm = _normalize_path(str(raw_path))
                if norm:
                    normalized_ast[norm] = info

    # Index commits by file path and SHA for fast 14-day follow-up rework lookup.
    commit_events_by_file: dict[str, list[tuple[float, str, bool]]] = {}
    commit_files_by_sha: dict[str, list[str]] = {}
    commit_messages_by_sha: dict[str, str] = {}
    commit_authors_by_sha: dict[str, tuple[str, str]] = {}

    for commit in commits:
        sha, _, date, subject, files = _extract_commit_fields(commit)
        ts = _commit_timestamp(date)
        full_message = ""
        author_login = ""
        author_email = ""
        if isinstance(commit, NormalizedCommit):
            full_message = commit.message or commit.subject or ""
            author_login = commit.author.login
            author_email = commit.author.email
        elif isinstance(commit, Mapping):
            full_message = str(commit.get("message") or commit.get("subject") or "")
            raw_author = commit.get("author")
            if isinstance(raw_author, NormalizedAuthor):
                author_login, author_email = raw_author.login, raw_author.email
            elif isinstance(raw_author, Mapping):
                author_login = str(raw_author.get("login") or raw_author.get("name") or "")
                author_email = str(raw_author.get("email") or commit.get("author_email") or "")
            else:
                author_login = str(raw_author or "")
                author_email = str(commit.get("author_email") or commit.get("email") or "")

        is_revert = bool(_REVERT_RE.search(subject or full_message))
        norm_paths: list[str] = []
        for raw_path, _, _ in files:
            norm = _normalize_path(raw_path)
            if not norm:
                continue
            norm_paths.append(norm)
            if ts != float("-inf"):
                commit_events_by_file.setdefault(norm, []).append((ts, sha, is_revert))

        if sha:
            commit_files_by_sha[sha] = norm_paths
            commit_messages_by_sha[sha] = full_message or subject
            commit_authors_by_sha[sha] = (author_login, author_email)

    for events in commit_events_by_file.values():
        events.sort(key=lambda item: item[0])

    def _new_bucket() -> dict[str, Any]:
        return {
            "pr_count": 0,
            "cycle_hours": [],
            "rework_hits": 0,
            "rework_total": 0,
            "ci_passed": 0,
            "ci_total": 0,
            "blast_radii": [],
            "tools": {},
        }

    cohorts_raw: dict[str, dict[str, Any]] = {
        "ai_assisted": _new_bucket(),
        "human_only": _new_bucket(),
    }
    three_cohorts_raw: dict[str, dict[str, Any]] = {
        "agentic": _new_bucket(),
        "ai_assisted": _new_bucket(),
        "unassisted": _new_bucket(),
    }
    module_stats: dict[str, dict[str, int]] = {}
    excluded_bot_pr_count = 0
    unmerged_pr_count = 0

    for pr in prs:
        if not isinstance(pr, Mapping):
            continue
        if not _is_merged_pr(pr):
            unmerged_pr_count += 1
            continue

        login, email = _extract_pr_author(pr)
        cohort_key, tools = _classify_pr_cohort(
            pr, commit_messages_by_sha, commit_authors_by_sha
        )
        pr_messages = _extract_pr_messages(pr, commit_messages_by_sha)
        is_dep_bot = _is_dependency_bot(login, email)
        is_agentic = (not is_dep_bot) and _is_agentic_pr(
            pr, login, email, pr_messages, commit_authors_by_sha
        )

        if is_dep_bot:
            excluded_bot_pr_count += 1
            continue
        if cohort_key == "excluded_bot" and not is_agentic:
            excluded_bot_pr_count += 1
            continue

        if is_agentic:
            cohort_key = "ai_assisted"
            three_key = "agentic"
        elif cohort_key == "ai_assisted":
            three_key = "ai_assisted"
        else:
            three_key = "unassisted"

        bucket = cohorts_raw[cohort_key]
        three_bucket = three_cohorts_raw[three_key]
        bucket["pr_count"] += 1
        three_bucket["pr_count"] += 1
        for tool in tools:
            bucket["tools"][tool] = bucket["tools"].get(tool, 0) + 1
            three_bucket["tools"][tool] = three_bucket["tools"].get(tool, 0) + 1

        cycle = _extract_pr_cycle_hours(pr)
        if cycle is not None:
            bucket["cycle_hours"].append(cycle)
            three_bucket["cycle_hours"].append(cycle)

        ci_first_pass = _extract_pr_ci_first_pass(pr)
        if ci_first_pass is not None:
            bucket["ci_total"] += 1
            three_bucket["ci_total"] += 1
            if ci_first_pass:
                bucket["ci_passed"] += 1
                three_bucket["ci_passed"] += 1

        pr_files = _extract_pr_files(pr, commit_files_by_sha)
        pr_shas = _extract_pr_shas(pr)
        merged_ts = _parse_iso_timestamp(pr.get("merged_at"))

        blast = _extract_pr_blast_radius(pr, pr_files, normalized_ast)
        if blast is not None:
            bucket["blast_radii"].append(blast)
            three_bucket["blast_radii"].append(blast)

        explicit_rework = pr.get("reworked_14d")
        if pr_files and merged_ts is not None and commit_events_by_file:
            for path in pr_files:
                bucket["rework_total"] += 1
                three_bucket["rework_total"] += 1
                mod = _module_for_path(path)
                mstat = module_stats.setdefault(
                    mod,
                    {
                        "ai_rework_touches": 0,
                        "ai_total_touches": 0,
                        "human_rework_touches": 0,
                        "human_total_touches": 0,
                    },
                )
                if cohort_key == "ai_assisted":
                    mstat["ai_total_touches"] += 1
                else:
                    mstat["human_total_touches"] += 1

                # A file touch counts as 14d rework if a distinct later commit touches it
                # within (0, 14 days] after merge or explicitly reverts it in that window.
                reworked = False
                for ev_ts, ev_sha, ev_revert in commit_events_by_file.get(path, ()):
                    if ev_sha and ev_sha in pr_shas:
                        continue
                    delta_s = ev_ts - merged_ts
                    if delta_s <= 0.0:
                        continue
                    if delta_s <= window_seconds:
                        reworked = True
                        break
                if reworked:
                    bucket["rework_hits"] += 1
                    three_bucket["rework_hits"] += 1
                    if cohort_key == "ai_assisted":
                        mstat["ai_rework_touches"] += 1
                    else:
                        mstat["human_rework_touches"] += 1
        elif isinstance(explicit_rework, bool):
            bucket["rework_total"] += 1
            three_bucket["rework_total"] += 1
            if explicit_rework:
                bucket["rework_hits"] += 1
                three_bucket["rework_hits"] += 1
            for path in pr_files:
                mod = _module_for_path(path)
                mstat = module_stats.setdefault(
                    mod,
                    {
                        "ai_rework_touches": 0,
                        "ai_total_touches": 0,
                        "human_rework_touches": 0,
                        "human_total_touches": 0,
                    },
                )
                if cohort_key == "ai_assisted":
                    mstat["ai_total_touches"] += 1
                    if explicit_rework:
                        mstat["ai_rework_touches"] += 1
                else:
                    mstat["human_total_touches"] += 1
                    if explicit_rework:
                        mstat["human_rework_touches"] += 1

    ai_count = cohorts_raw["ai_assisted"]["pr_count"]
    human_count = cohorts_raw["human_only"]["pr_count"]
    sufficient = ai_count >= safe_min and human_count >= safe_min
    status = "ready" if sufficient else "insufficient_sample"

    def _summarize_cohort(key: str) -> dict[str, Any]:
        raw = cohorts_raw[key]
        count = raw["pr_count"]
        cohort_sufficient = count >= safe_min
        if not cohort_sufficient:
            return {
                "pr_count": count,
                "median_cycle_hours": None,
                "rework_14d_pct": None,
                "ci_first_pass_pct": None,
                "avg_ast_blast_radius": None,
                "sample_sufficient": False,
            }
        median_cycle = (
            round(float(statistics.median(raw["cycle_hours"])), 2)
            if raw["cycle_hours"]
            else None
        )
        rework_pct = (
            round((raw["rework_hits"] / raw["rework_total"]) * 100.0, 1)
            if raw["rework_total"] > 0
            else None
        )
        ci_pct = (
            round((raw["ci_passed"] / raw["ci_total"]) * 100.0, 1)
            if raw["ci_total"] > 0
            else None
        )
        avg_blast = (
            round(sum(raw["blast_radii"]) / len(raw["blast_radii"]), 2)
            if raw["blast_radii"]
            else None
        )
        return {
            "pr_count": count,
            "median_cycle_hours": median_cycle,
            "rework_14d_pct": rework_pct,
            "ci_first_pass_pct": ci_pct,
            "avg_ast_blast_radius": avg_blast,
            "sample_sufficient": True,
        }

    ai_summary = _summarize_cohort("ai_assisted")
    human_summary = _summarize_cohort("human_only")

    def _summarize_three_cohort(key: str) -> dict[str, Any]:
        raw = three_cohorts_raw[key]
        count = raw["pr_count"]
        insufficient_sample = count < safe_min
        if insufficient_sample:
            return {
                "pr_count": count,
                "rework_14d_pct": None,
                "median_cycle_hours": None,
                "ci_first_pass_pct": None,
                "avg_ast_blast_radius": None,
                "insufficient_sample": True,
            }
        median_cycle = (
            round(float(statistics.median(raw["cycle_hours"])), 2)
            if raw["cycle_hours"]
            else None
        )
        rework_pct = (
            round((raw["rework_hits"] / raw["rework_total"]) * 100.0, 1)
            if raw["rework_total"] > 0
            else None
        )
        ci_pct = (
            round((raw["ci_passed"] / raw["ci_total"]) * 100.0, 1)
            if raw["ci_total"] > 0
            else None
        )
        avg_blast = (
            round(sum(raw["blast_radii"]) / len(raw["blast_radii"]), 2)
            if raw["blast_radii"]
            else None
        )
        return {
            "pr_count": count,
            "rework_14d_pct": rework_pct,
            "median_cycle_hours": median_cycle,
            "ci_first_pass_pct": ci_pct,
            "avg_ast_blast_radius": avg_blast,
            "insufficient_sample": False,
        }

    cohorts_summary = {
        "agentic": _summarize_three_cohort("agentic"),
        "ai_assisted": _summarize_three_cohort("ai_assisted"),
        "unassisted": _summarize_three_cohort("unassisted"),
    }

    def _diff_metric(metric: str, digits: int = 2) -> Optional[float]:
        if not sufficient:
            return None
        ai_val = ai_summary.get(metric)
        human_val = human_summary.get(metric)
        if ai_val is None or human_val is None:
            return None
        return round(float(ai_val) - float(human_val), digits)

    delta = {
        "median_cycle_hours": _diff_metric("median_cycle_hours", 2),
        "rework_14d_pct": _diff_metric("rework_14d_pct", 1),
        "ci_first_pass_pct": _diff_metric("ci_first_pass_pct", 1),
        "avg_ast_blast_radius": _diff_metric("avg_ast_blast_radius", 2),
        "suppressed": not sufficient,
    }

    rework_hotspots: list[dict[str, Any]] = []
    if sufficient:
        for mod, counts in module_stats.items():
            if counts["ai_rework_touches"] <= 0:
                continue
            ai_pct = round(
                (counts["ai_rework_touches"] / max(1, counts["ai_total_touches"])) * 100.0,
                1,
            )
            human_pct = (
                round(
                    (counts["human_rework_touches"] / counts["human_total_touches"]) * 100.0,
                    1,
                )
                if counts["human_total_touches"] > 0
                else None
            )
            rework_hotspots.append(
                {
                    "module": mod,
                    "ai_rework_touches": counts["ai_rework_touches"],
                    "ai_total_touches": counts["ai_total_touches"],
                    "ai_rework_pct": ai_pct,
                    "human_rework_touches": counts["human_rework_touches"],
                    "human_total_touches": counts["human_total_touches"],
                    "human_rework_pct": human_pct,
                }
            )
        rework_hotspots.sort(
            key=lambda item: (
                -item["ai_rework_touches"],
                -item["ai_rework_pct"],
                item["module"].casefold(),
            )
        )
        rework_hotspots = rework_hotspots[:10]

    overall_rework = compute_14d_rework_rate(commits) if commits else None
    cohort_survival = compute_cohort_survival(
        prs,
        commits,
        now_utc=now_utc,
        min_cohort_size=max(3, safe_min),
    )

    observed_reviews: list[Mapping[str, Any]] = []
    if reviews is not None:
        observed_reviews.extend(r for r in reviews if isinstance(r, Mapping))
    else:
        for pr in prs:
            if not isinstance(pr, Mapping):
                continue
            pr_reviews = pr.get("reviews")
            if isinstance(pr_reviews, Sequence) and not isinstance(pr_reviews, (str, bytes)):
                observed_reviews.extend(r for r in pr_reviews if isinstance(r, Mapping))
    review_concentration = evaluate_review_concentration(observed_reviews)

    return {
        "status": status,
        "min_cohort_size": safe_min,
        "total_merged_prs": ai_count + human_count,
        "excluded_bot_pr_count": excluded_bot_pr_count,
        "unmerged_pr_count": unmerged_pr_count,
        "ai_assisted": ai_summary,
        "human_only": human_summary,
        "cohorts": cohorts_summary,
        "delta": delta,
        "ai_tools_breakdown": dict(
            sorted(cohorts_raw["ai_assisted"]["tools"].items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "rework_hotspots": rework_hotspots,
        "repo_rework_14d_pct": overall_rework["rework_14d_pct"] if overall_rework else None,
        "cohort_survival": cohort_survival,
        "review_concentration": review_concentration,
    }


__all__ = [
    "classify_attribution",
    "compute_ai_durability_scorecard",
    "compute_cohort_survival",
    "evaluate_review_concentration",
]
