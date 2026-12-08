# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pre-edit / pre-commit behavioral risk gate and safe .gitlytics.yml rule loader."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .classifier import classify_author, classify_file_bucket
from .models import RepoRule, RiskGateResult, RiskLevel, SeverityLevel, TemporalCouplingPair

_MAX_RULES_FILE_BYTES = 64 * 1024
_MAX_RULES_COUNT = 100
_MAX_GLOB_PATTERN_LEN = 256
_VALID_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low", "info"})


def _normalize_rel_path(path: str) -> str:
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _unquote_yaml_scalar(raw: str) -> str:
    """Safely unquote a single-line YAML scalar value and strip trailing comments."""
    val = raw.strip()
    if not val:
        return ""

    if val[0] == '"':
        chars: list[str] = []
        i = 1
        n = len(val)
        while i < n:
            ch = val[i]
            if ch == "\\" and i + 1 < n:
                nxt = val[i + 1]
                if nxt in ('"', "\\"):
                    chars.append(nxt)
                else:
                    chars.append(ch)
                    chars.append(nxt)
                i += 2
                continue
            if ch == '"':
                trailing = val[i + 1 :].strip()
                if not trailing or trailing.startswith("#"):
                    return "".join(chars).strip()
                break
            chars.append(ch)
            i += 1
    elif val[0] == "'":
        chars = []
        i = 1
        n = len(val)
        while i < n:
            ch = val[i]
            if ch == "'":
                if i + 1 < n and val[i + 1] == "'":
                    chars.append("'")
                    i += 2
                    continue
                trailing = val[i + 1 :].strip()
                if not trailing or trailing.startswith("#"):
                    return "".join(chars).strip()
                break
            chars.append(ch)
            i += 1

    # Strip inline `# comment` only when preceded by whitespace on unquoted scalars.
    comment_idx = val.find(" #")
    if comment_idx != -1:
        val = val[:comment_idx].rstrip()
    return val


def _parse_bool_scalar(raw: str, default: bool = True) -> bool:
    lower = raw.strip().lower()
    if lower in ("true", "yes", "on", "1"):
        return True
    if lower in ("false", "no", "off", "0"):
        return False
    return default


def load_local_repo_rules(repo_dir: Path | str) -> list[RepoRule]:
    """Safely parse optional `.gitlytics.yml` / `.gitlytics.yaml` rules using stdlib only.

    Supports a declarative `rules:` list of mappings with `id`, `pattern`, `severity`,
    `message`, optional `title`, and optional `enabled`. Never invokes PyYAML or `eval`.
    """
    base = Path(repo_dir)
    if not base.exists() or not base.is_dir():
        return []

    base_resolved = base.resolve()
    rule_file: Path | None = None
    for candidate_name in (".gitlytics.yml", ".gitlytics.yaml"):
        candidate = base / candidate_name
        # Never follow symlinked rule files or paths resolving outside the repository root.
        if candidate.is_symlink():
            continue
        if not candidate.is_file():
            continue
        try:
            resolved_candidate = candidate.resolve()
        except OSError:
            continue
        if not resolved_candidate.is_relative_to(base_resolved):
            continue
        rule_file = resolved_candidate
        break
    if rule_file is None:
        return []

    try:
        if rule_file.stat().st_size > _MAX_RULES_FILE_BYTES:
            return []
        text = rule_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    raw_items: list[dict[str, str]] = []
    in_rules = False
    rules_indent = -1
    current_item: dict[str, str] | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if not in_rules:
            if stripped == "rules:" or stripped.startswith("rules: #"):
                in_rules = True
                rules_indent = indent
            continue

        # Left the `rules:` top-level section when encountering another key at <= indent.
        if indent <= rules_indent and not stripped.startswith("-"):
            break

        if stripped.startswith("- ") or stripped == "-":
            if current_item is not None:
                raw_items.append(current_item)
            current_item = {}
            remainder = stripped[1:].strip()
            if remainder and ":" in remainder:
                k, _, v = remainder.partition(":")
                current_item[k.strip().lower()] = _unquote_yaml_scalar(v)
        elif current_item is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            current_item[k.strip().lower()] = _unquote_yaml_scalar(v)

    if current_item is not None:
        raw_items.append(current_item)

    rules: list[RepoRule] = []
    for idx, item in enumerate(raw_items[:_MAX_RULES_COUNT], start=1):
        pattern = _normalize_rel_path(item.get("pattern") or item.get("path_pattern") or "")
        if not pattern:
            continue
        rule_id = (item.get("id") or f"rule-{idx}").strip()
        raw_sev = (item.get("severity") or "medium").strip().lower()
        severity: SeverityLevel = (
            raw_sev if raw_sev in _VALID_SEVERITIES else "medium"  # type: ignore[assignment]
        )
        message = (item.get("message") or item.get("guidance") or "").strip()
        title = (item.get("title") or rule_id).strip()
        enabled = _parse_bool_scalar(item.get("enabled", "true"), default=True)
        if not enabled:
            continue
        rules.append(
            RepoRule(
                id=rule_id,
                pattern=pattern,
                severity=severity,
                message=message,
                title=title,
                enabled=True,
            )
        )
    return rules


def _segment_glob_match(pattern: str, text: str) -> bool:
    """Linear-time non-backtracking wildcard matcher supporting `*` and `?` within one segment."""
    # Collapse consecutive `*` so wildcard runs never multiply work.
    collapsed: list[str] = []
    for ch in pattern:
        if ch == "*" and collapsed and collapsed[-1] == "*":
            continue
        collapsed.append(ch)
    pat = "".join(collapsed)

    pi = 0
    ti = 0
    star_idx = -1
    match_idx = 0
    plen = len(pat)
    tlen = len(text)

    while ti < tlen:
        if pi < plen and (pat[pi] == "?" or pat[pi] == text[ti]):
            pi += 1
            ti += 1
        elif pi < plen and pat[pi] == "*":
            star_idx = pi
            match_idx = ti
            pi += 1
        elif star_idx != -1:
            pi = star_idx + 1
            match_idx += 1
            ti = match_idx
        else:
            return False

    while pi < plen and pat[pi] == "*":
        pi += 1
    return pi == plen


def glob_matches_path(pattern: str, path: str) -> bool:
    """Return True if a repository-relative path matches a glob pattern in polynomial time.

    Uses iterative segment dynamic programming instead of backtracking regular expressions
    so adversarial patterns with many `**` wildcards cannot trigger ReDoS.
    """
    clean_path = _normalize_rel_path(path)
    clean_pattern = _normalize_rel_path(pattern)
    if not clean_path or not clean_pattern or len(clean_pattern) > _MAX_GLOB_PATTERN_LEN:
        return False

    raw_pat_segs = [seg for seg in clean_pattern.split("/") if seg]
    pat_segs: list[str] = []
    for seg in raw_pat_segs:
        if seg == "**" and pat_segs and pat_segs[-1] == "**":
            continue
        pat_segs.append(seg)

    path_segs = [seg for seg in clean_path.split("/") if seg]
    m = len(pat_segs)
    n = len(path_segs)

    # dp[j] represents whether pat_segs[:i] matches path_segs[:j].
    dp = [False] * (n + 1)
    dp[0] = True

    for i in range(m):
        seg = pat_segs[i]
        next_dp = [False] * (n + 1)
        if seg == "**":
            seen_true = False
            for j in range(n + 1):
                if dp[j]:
                    seen_true = True
                next_dp[j] = seen_true
        else:
            for j in range(n):
                if dp[j] and _segment_glob_match(seg, path_segs[j]):
                    next_dp[j + 1] = True
        dp = next_dp

    return dp[n]


def _coerce_coupling_pair(item: TemporalCouplingPair | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(item, TemporalCouplingPair):
        return item.to_dict()
    return {
        "file_a": _normalize_rel_path(str(item.get("file_a") or "")),
        "file_b": _normalize_rel_path(str(item.get("file_b") or "")),
        "shared_commits": int(item.get("shared_commits") or 0),
        "commits_a": int(item.get("commits_a") or 0),
        "commits_b": int(item.get("commits_b") or 0),
        "coupling_ratio": float(item.get("coupling_ratio") or 0.0),
    }


def _coerce_rule(item: RepoRule | Mapping[str, Any]) -> RepoRule | None:
    if isinstance(item, RepoRule):
        return item if item.enabled else None
    if item.get("enabled") is False:
        return None
    pattern = _normalize_rel_path(str(item.get("pattern") or item.get("path_pattern") or ""))
    if not pattern:
        return None
    raw_sev = str(item.get("severity") or "medium").strip().lower()
    severity: SeverityLevel = (
        raw_sev if raw_sev in _VALID_SEVERITIES else "medium"  # type: ignore[assignment]
    )
    rule_id = str(item.get("id") or "custom-rule").strip()
    return RepoRule(
        id=rule_id,
        pattern=pattern,
        severity=severity,
        message=str(item.get("message") or item.get("guidance") or "").strip(),
        title=str(item.get("title") or rule_id).strip(),
        enabled=True,
    )


def evaluate_change_risk(
    target_files: Sequence[str],
    *,
    hotspots: Sequence[Mapping[str, Any]],
    coupling_pairs: Sequence[TemporalCouplingPair | Mapping[str, Any]],
    ownership: Mapping[str, Any],
    repo_rules: Sequence[RepoRule | Mapping[str, Any]] = (),
    ci_head_status: str | None = None,
    confidence: float = 0.85,
    coverage: Mapping[str, Any] | None = None,
) -> RiskGateResult:
    """Evaluate pre-edit / pre-commit behavioral risk for a set of target files."""
    normalized_targets: list[str] = []
    seen_targets: set[str] = set()
    for raw in target_files:
        norm = _normalize_rel_path(str(raw))
        if norm and norm not in seen_targets:
            seen_targets.add(norm)
            normalized_targets.append(norm)

    hotspot_index: dict[str, tuple[int, Mapping[str, Any]]] = {}
    for rank, hs in enumerate(hotspots, start=1):
        hs_file = _normalize_rel_path(str(hs.get("file") or ""))
        if hs_file and hs_file not in hotspot_index:
            hotspot_index[hs_file] = (rank, hs)

    file_ownership_index: dict[str, Mapping[str, Any]] = {}
    for fo in ownership.get("file_ownership") or ():
        if isinstance(fo, Mapping):
            fo_file = _normalize_rel_path(str(fo.get("file") or ""))
            if fo_file:
                file_ownership_index[fo_file] = fo

    file_profiles: list[dict[str, Any]] = []
    hotspot_matches: list[dict[str, Any]] = []
    knowledge_loss_hit = False
    high_rework_hotspot_hit = False

    for path in normalized_targets:
        hs_entry = hotspot_index.get(path)
        fo_entry = file_ownership_index.get(path)
        rank = hs_entry[0] if hs_entry else None
        hs_data = hs_entry[1] if hs_entry else {}
        touches = int(hs_data.get("touches") or (fo_entry.get("touches") if fo_entry else 0) or 0)
        rework_pct = float(hs_data.get("rework_14d_pct") or 0.0)
        bucket = str(
            hs_data.get("file_bucket")
            or (fo_entry.get("file_bucket") if fo_entry else None)
            or classify_file_bucket(path)
        )
        primary_author = str(fo_entry.get("primary_author") or "") if fo_entry else None
        primary_share = float(fo_entry.get("primary_share_pct") or 0.0) if fo_entry else None
        active_share = float(fo_entry.get("active_share_pct") or 0.0) if fo_entry else None
        primary_inactive = bool(fo_entry.get("primary_author_inactive")) if fo_entry else False

        if primary_inactive or (active_share is not None and active_share < 50.0):
            knowledge_loss_hit = True
        if rank is not None and rank <= 3 and rework_pct >= 40.0:
            high_rework_hotspot_hit = True

        profile = {
            "file": path,
            "file_bucket": bucket,
            "hotspot_rank": rank,
            "touches": touches,
            "rework_14d_pct": rework_pct,
            "primary_author": primary_author or None,
            "primary_share_pct": primary_share,
            "active_share_pct": active_share,
            "primary_author_inactive": primary_inactive,
        }
        file_profiles.append(profile)
        if rank is not None:
            hotspot_matches.append(profile)

    # Identify coupled partners missing from target_files.
    missing_by_file: dict[str, dict[str, Any]] = {}
    for raw_pair in coupling_pairs:
        pair = _coerce_coupling_pair(raw_pair)
        fa = pair["file_a"]
        fb = pair["file_b"]
        if not fa or not fb:
            continue
        if fa in seen_targets and fb not in seen_targets:
            partner, source = fb, fa
        elif fb in seen_targets and fa not in seen_targets:
            partner, source = fa, fb
        else:
            continue
        existing = missing_by_file.get(partner)
        if existing is None or pair["coupling_ratio"] > existing["coupling_ratio"]:
            missing_by_file[partner] = {
                "file": partner,
                "coupled_with": source,
                "coupling_ratio": round(pair["coupling_ratio"], 4),
                "shared_commits": pair["shared_commits"],
            }

    missing_cochange_files = sorted(
        missing_by_file.values(),
        key=lambda item: (-item["coupling_ratio"], -item["shared_commits"], item["file"].casefold()),
    )

    # Match declarative `.gitlytics.yml` or workspace RepoRules against target_files.
    matched_rules: list[dict[str, Any]] = []
    for raw_rule in repo_rules:
        rule = _coerce_rule(raw_rule)
        if rule is None:
            continue
        hits = [path for path in normalized_targets if glob_matches_path(rule.pattern, path)]
        if hits:
            matched_rules.append(
                {
                    "id": rule.id,
                    "title": rule.title or rule.id,
                    "pattern": rule.pattern,
                    "severity": rule.severity,
                    "message": rule.message,
                    "matched_files": hits,
                }
            )

    # Suggest active, non-bot human reviewers (target file owners first, then active repo contributors).
    active_contributors: dict[str, dict[str, Any]] = {}
    for contrib in ownership.get("contributors") or ():
        if not isinstance(contrib, Mapping):
            continue
        author_name = str(contrib.get("author") or "").strip()
        if not author_name:
            continue
        if classify_author(author_name).is_bot:
            continue
        inactive_days = int(contrib.get("inactive_days") or 0)
        is_active = bool(contrib.get("is_active", inactive_days <= 180)) and inactive_days <= 180
        if not is_active:
            continue
        key = author_name.casefold()
        active_contributors[key] = {
            "author": author_name,
            "commits": int(contrib.get("commits") or 0),
            "share_pct": float(contrib.get("share_pct") or 0.0),
            "inactive_days": inactive_days,
        }

    reviewer_candidates: list[dict[str, Any]] = []
    seen_reviewers: set[str] = set()
    for profile in file_profiles:
        owner = profile.get("primary_author")
        if not owner or profile.get("primary_author_inactive"):
            continue
        if classify_author(owner).is_bot:
            continue
        key = owner.casefold()
        if key in active_contributors and key not in seen_reviewers:
            seen_reviewers.add(key)
            info = active_contributors[key]
            reviewer_candidates.append(
                {
                    "author": info["author"],
                    "commits": info["commits"],
                    "share_pct": info["share_pct"],
                    "reason": f"Primary active owner of {profile['file']}",
                }
            )

    for key, info in sorted(
        active_contributors.items(),
        key=lambda item: (-item[1]["commits"], item[1]["author"].casefold()),
    ):
        if key in seen_reviewers:
            continue
        seen_reviewers.add(key)
        reviewer_candidates.append(
            {
                "author": info["author"],
                "commits": info["commits"],
                "share_pct": info["share_pct"],
                "reason": f"Active repository contributor ({info['commits']} commits)",
            }
        )
        if len(reviewer_candidates) >= 3:
            break

    suggested_reviewers = reviewer_candidates[:3]

    # Build concise guardrail checklist.
    guardrail_checks: list[str] = []
    if missing_cochange_files:
        partners = ", ".join(m["file"] for m in missing_cochange_files[:3])
        guardrail_checks.append(
            f"Check temporally coupled file(s) not in this edit: {partners}."
        )
    for rule in matched_rules[:3]:
        msg = rule["message"] or f"Follow rule '{rule['id']}' ({rule['pattern']})."
        guardrail_checks.append(f"[{rule['severity'].upper()} {rule['id']}] {msg}")
    if knowledge_loss_hit:
        guardrail_checks.append(
            "Target includes code with inactive primary ownership; add characterization tests before refactoring."
        )
    if hotspot_matches:
        top_hs = hotspot_matches[0]
        guardrail_checks.append(
            f"Target touches hotspot #{top_hs['hotspot_rank']} ({top_hs['file']}, {top_hs['touches']} touches); run targeted regression tests."
        )
    if ci_head_status and ci_head_status.lower() == "failing":
        guardrail_checks.append("Default branch CI HEAD is currently failing; verify test baseline first.")
    if not guardrail_checks:
        guardrail_checks.append("No elevated behavioral risks detected; run standard unit tests before committing.")

    # Compute overall risk level.
    has_high_rule = any(r["severity"] in ("critical", "high") for r in matched_rules)
    has_strong_missing_coupling = any(m["coupling_ratio"] >= 0.70 for m in missing_cochange_files)
    ci_failing = bool(ci_head_status and ci_head_status.lower() == "failing")

    if (
        has_high_rule
        or has_strong_missing_coupling
        or ci_failing
        or high_rework_hotspot_hit
        or knowledge_loss_hit
    ):
        risk_level: RiskLevel = "high"
    elif missing_cochange_files or matched_rules or hotspot_matches:
        risk_level = "medium"
    else:
        risk_level = "low"

    return RiskGateResult(
        risk_level=risk_level,
        target_files=tuple(normalized_targets),
        file_profiles=tuple(file_profiles),
        hotspot_matches=tuple(hotspot_matches),
        missing_cochange_files=tuple(missing_cochange_files),
        matched_rules=tuple(matched_rules),
        suggested_reviewers=tuple(suggested_reviewers),
        guardrail_checks=tuple(guardrail_checks),
        ci_head_status=ci_head_status,
        confidence=round(float(confidence), 2),
        coverage=dict(coverage) if coverage is not None else None,
    )


__all__ = [
    "evaluate_change_risk",
    "glob_matches_path",
    "load_local_repo_rules",
]
