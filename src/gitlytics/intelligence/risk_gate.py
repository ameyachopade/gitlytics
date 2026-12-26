# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pre-edit / pre-commit behavioral risk gate and safe .gitlytics.yml rule loader."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .architecture import new_import_cycles
from .classifier import classify_author, classify_file_bucket
from .codeowners import CodeownerRule, parse_codeowners, resolve_codeowners_for_path
from .models import RepoRule, RiskGateResult, RiskLevel, SeverityLevel, TemporalCouplingPair

_MAX_RULES_FILE_BYTES = 64 * 1024
_MAX_RULES_COUNT = 100
_MAX_GLOB_PATTERN_LEN = 256
_MAX_AUTOFIX_LABEL_LEN = 128
_VALID_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low", "info"})
_VALID_GATE_MODES: frozenset[str] = frozenset({"advisory", "blocking"})
_VALID_REMEDIATION_MODES: frozenset[str] = frozenset({"advisory", "approve-commit", "auto-fix"})


def _normalize_rel_path(path: str) -> str:
    import posixpath

    cleaned = (path or "").replace("\\", "/").strip()
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned)
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        return ""
    return norm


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


def _parse_optional_bool_scalar(raw: str) -> bool | None:
    lower = raw.strip().lower()
    if lower in ("true", "yes", "on", "1"):
        return True
    if lower in ("false", "no", "off", "0"):
        return False
    return None


def _parse_bool_scalar(raw: str, default: bool = True) -> bool:
    parsed = _parse_optional_bool_scalar(raw)
    return default if parsed is None else parsed


def _parse_int_scalar(raw: str) -> int | None:
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in ("true", "false"):
        return None
    try:
        value = int(cleaned)
    except ValueError:
        return None
    return max(0, min(100, value))


def _apply_pr_gate_entry(target: dict[str, Any], key: str, value: str) -> None:
    if key in ("enabled", "ai_reviewer"):
        parsed_bool = _parse_optional_bool_scalar(value)
        if parsed_bool is not None:
            target[key] = parsed_bool
    elif key == "mode":
        lowered = value.strip().lower()
        if lowered in _VALID_GATE_MODES:
            target[key] = lowered
    elif key == "remediation":
        lowered = value.strip().lower()
        if lowered in _VALID_REMEDIATION_MODES:
            target[key] = lowered
    elif key == "autofix_label":
        label = value.strip()
        if label and len(label) <= _MAX_AUTOFIX_LABEL_LEN:
            target[key] = label
    elif key == "comment_threshold":
        lowered = value.strip().lower()
        if lowered in _VALID_SEVERITIES:
            target[key] = lowered


def _apply_code_guard_rules_entry(target: dict[str, Any], key: str, value: str) -> None:
    if key in ("block_new_cycles", "require_codeowners_on_hotspots"):
        parsed_bool = _parse_optional_bool_scalar(value)
        if parsed_bool is not None:
            target[key] = parsed_bool
    elif key == "min_coupling_pct":
        parsed_int = _parse_int_scalar(value)
        if parsed_int is not None:
            target[key] = parsed_int


def _strip_unquoted_comment(raw: str) -> str:
    """Strip a trailing YAML `# comment` only when outside single/double quotes."""
    in_single = False
    in_double = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
                return raw[:i].rstrip()
        i += 1
    return raw.strip()


def _split_top_level(raw: str, delimiter: str) -> list[str]:
    """Split a YAML flow fragment by delimiter while ignoring quotes and nested braces."""
    parts: list[str] = []
    start = 0
    depth = 0
    in_single = False
    in_double = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth = max(0, depth - 1)
            elif ch == delimiter and depth == 0:
                parts.append(raw[start:i].strip())
                start = i + 1
        i += 1
    tail = raw[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_inline_mapping(raw: str) -> dict[str, str]:
    """Parse a single YAML flow mapping such as `{from: "ui/*", to: "db/*"}`."""
    cleaned = _strip_unquoted_comment(raw).strip()
    if not (cleaned.startswith("{") and cleaned.endswith("}")):
        return {}
    inner = cleaned[1:-1].strip()
    if not inner:
        return {}
    result: dict[str, str] = {}
    for entry in _split_top_level(inner, ","):
        if ":" not in entry:
            continue
        # Partition on the first colon outside quotes.
        in_single = False
        in_double = False
        colon_idx = -1
        for idx, ch in enumerate(entry):
            if in_double:
                if ch == '"':
                    in_double = False
            elif in_single:
                if ch == "'":
                    in_single = False
            else:
                if ch == '"':
                    in_double = True
                elif ch == "'":
                    in_single = True
                elif ch == ":":
                    colon_idx = idx
                    break
        if colon_idx == -1:
            continue
        key = _unquote_yaml_scalar(entry[:colon_idx]).strip().lower()
        val = _unquote_yaml_scalar(entry[colon_idx + 1 :])
        if key:
            result[key] = val
    return result


def _parse_inline_list_of_mappings(raw: str) -> list[dict[str, str]]:
    """Parse a YAML flow sequence of mappings such as `[{from: "ui/*", to: "db/*"}]`."""
    cleaned = _strip_unquoted_comment(raw).strip()
    if not (cleaned.startswith("[") and cleaned.endswith("]")):
        return []
    inner = cleaned[1:-1].strip()
    if not inner:
        return []
    items: list[dict[str, str]] = []
    for element in _split_top_level(inner, ","):
        parsed = _parse_inline_mapping(element)
        if parsed:
            items.append(parsed)
    return items


def parse_repo_config(text: str) -> dict[str, Any]:
    """Safely parse `.gitlytics.yml` / `.gitlytics.yaml` policy text using stdlib only.

    Supports:
    - Canonical nested `code_guard:` (`ast_enabled`, `pr_gate`, `rules`)
    - Legacy top-level `rules:` list of path-scoped mappings
    - `deny_new_cycles: true|false` (falls back to `code_guard.rules.block_new_cycles`)
    - `forbidden_imports:` block or inline list of `{from, to}` directed import boundaries

    Never invokes PyYAML or `eval`.
    """
    raw_rule_items: list[dict[str, str]] = []
    raw_forbidden_items: list[dict[str, str]] = []
    top_level_deny_new_cycles: bool | None = None
    cg_ast_enabled: bool | None = None
    cg_pr_gate: dict[str, Any] = {}
    cg_rules: dict[str, Any] = {}

    section: str | None = None
    section_indent = -1
    current_item: dict[str, str] | None = None
    cg_sub: str | None = None
    cg_sub_indent = -1

    def flush_item() -> None:
        nonlocal current_item
        if current_item is None:
            return
        if section == "rules":
            raw_rule_items.append(current_item)
        elif section == "forbidden_imports":
            raw_forbidden_items.append(current_item)
        current_item = None

    for raw_line in (text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if section is not None:
            should_exit = (
                indent <= section_indent
                if section in ("code_guard", "_ignored")
                else (indent <= section_indent and not stripped.startswith("-"))
            )
            if should_exit:
                flush_item()
                section = None
                section_indent = -1
                cg_sub = None
                cg_sub_indent = -1

        if section is None:
            # Ignore stray indented lines so nested unknown keys cannot leak to top level.
            if indent > 0 or ":" not in stripped:
                continue
            key_raw, _, val_raw = stripped.partition(":")
            key = key_raw.strip().lower()
            val_clean = _strip_unquoted_comment(val_raw).strip()
            if key == "rules":
                if val_clean.startswith("["):
                    raw_rule_items.extend(_parse_inline_list_of_mappings(val_clean))
                elif not val_clean:
                    section = "rules"
                    section_indent = indent
            elif key == "deny_new_cycles":
                top_level_deny_new_cycles = _parse_bool_scalar(
                    _unquote_yaml_scalar(val_raw),
                    default=False,
                )
            elif key == "forbidden_imports":
                if val_clean.startswith("["):
                    raw_forbidden_items.extend(_parse_inline_list_of_mappings(val_clean))
                elif not val_clean:
                    section = "forbidden_imports"
                    section_indent = indent
            elif key == "code_guard":
                if val_clean.startswith("{"):
                    inline_cg = _parse_inline_mapping(val_clean)
                    if "ast_enabled" in inline_cg:
                        parsed_bool = _parse_optional_bool_scalar(inline_cg["ast_enabled"])
                        if parsed_bool is not None:
                            cg_ast_enabled = parsed_bool
                elif not val_clean:
                    section = "code_guard"
                    section_indent = indent
            elif not val_clean:
                section = "_ignored"
                section_indent = indent
            continue

        if section == "_ignored":
            continue

        if section == "code_guard":
            if cg_sub is not None and indent <= cg_sub_indent:
                cg_sub = None
                cg_sub_indent = -1
            # Guard against accidental list entries inside dict-shaped code_guard blocks.
            if stripped.startswith("-") or ":" not in stripped:
                continue
            k_raw, _, v_raw = stripped.partition(":")
            sub_key = k_raw.strip().lower()
            sub_clean = _strip_unquoted_comment(v_raw).strip()
            if cg_sub is None:
                if sub_key == "ast_enabled":
                    parsed_bool = _parse_optional_bool_scalar(_unquote_yaml_scalar(v_raw))
                    if parsed_bool is not None:
                        cg_ast_enabled = parsed_bool
                elif sub_key == "pr_gate":
                    if sub_clean.startswith("{"):
                        for ek, ev in _parse_inline_mapping(sub_clean).items():
                            _apply_pr_gate_entry(cg_pr_gate, ek, ev)
                    elif not sub_clean:
                        cg_sub = "pr_gate"
                        cg_sub_indent = indent
                elif sub_key == "rules":
                    if sub_clean.startswith("{"):
                        for ek, ev in _parse_inline_mapping(sub_clean).items():
                            _apply_code_guard_rules_entry(cg_rules, ek, ev)
                    elif not sub_clean:
                        cg_sub = "rules"
                        cg_sub_indent = indent
                elif not sub_clean:
                    cg_sub = "_ignored"
                    cg_sub_indent = indent
            elif cg_sub == "pr_gate":
                _apply_pr_gate_entry(cg_pr_gate, sub_key, _unquote_yaml_scalar(v_raw))
            elif cg_sub == "rules":
                _apply_code_guard_rules_entry(cg_rules, sub_key, _unquote_yaml_scalar(v_raw))
            continue

        if stripped.startswith("- ") or stripped == "-":
            flush_item()
            remainder = stripped[1:].strip()
            if remainder.startswith("{"):
                current_item = _parse_inline_mapping(remainder)
            else:
                current_item = {}
                if remainder and ":" in remainder:
                    k, _, v = remainder.partition(":")
                    current_item[k.strip().lower()] = _unquote_yaml_scalar(v)
        elif current_item is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            current_item[k.strip().lower()] = _unquote_yaml_scalar(v)

    flush_item()

    if top_level_deny_new_cycles is not None:
        deny_new_cycles = top_level_deny_new_cycles
    elif "block_new_cycles" in cg_rules:
        deny_new_cycles = bool(cg_rules["block_new_cycles"])
    else:
        deny_new_cycles = False

    code_guard: dict[str, Any] = {}
    if cg_ast_enabled is not None:
        code_guard["ast_enabled"] = cg_ast_enabled
    if cg_pr_gate:
        code_guard["pr_gate"] = cg_pr_gate
    if cg_rules:
        code_guard["rules"] = cg_rules

    rules: list[RepoRule] = []
    for idx, item in enumerate(raw_rule_items[:_MAX_RULES_COUNT], start=1):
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

    forbidden_imports: list[dict[str, str]] = []
    for item in raw_forbidden_items[:_MAX_RULES_COUNT]:
        if not _parse_bool_scalar(item.get("enabled", "true"), default=True):
            continue
        src_pat = _normalize_rel_path(item.get("from") or item.get("source") or "")
        dst_pat = _normalize_rel_path(item.get("to") or item.get("target") or "")
        if not src_pat or not dst_pat:
            continue
        entry: dict[str, str] = {"from": src_pat, "to": dst_pat}
        if item.get("id"):
            entry["id"] = item["id"].strip()
        if item.get("severity"):
            entry["severity"] = item["severity"].strip().lower()
        if item.get("message"):
            entry["message"] = item["message"].strip()
        forbidden_imports.append(entry)

    return {
        "repo_rules": rules,
        "deny_new_cycles": deny_new_cycles,
        "forbidden_imports": forbidden_imports,
        "code_guard": code_guard,
    }


def load_local_repo_config(repo_dir: Path | str) -> dict[str, Any]:
    """Safely read and parse `.gitlytics.yml` / `.gitlytics.yaml` inside `repo_dir`."""
    default_config: dict[str, Any] = {
        "repo_rules": [],
        "deny_new_cycles": False,
        "forbidden_imports": [],
        "code_guard": {},
    }
    base = Path(repo_dir)
    if not base.exists() or not base.is_dir():
        return default_config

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
        return default_config

    try:
        if rule_file.stat().st_size > _MAX_RULES_FILE_BYTES:
            return default_config
        text = rule_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default_config

    return parse_repo_config(text)


def load_local_repo_rules(repo_dir: Path | str) -> list[RepoRule]:
    """Safely parse optional `.gitlytics.yml` / `.gitlytics.yaml` rules using stdlib only.

    Supports a declarative `rules:` list of mappings with `id`, `pattern`, `severity`,
    `message`, optional `title`, and optional `enabled`. Never invokes PyYAML or `eval`.
    """
    return list(load_local_repo_config(repo_dir)["repo_rules"])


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


def _normalize_import_edges(edges: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
    """Normalize source/target paths on directed import edges."""
    normalized: list[dict[str, str]] = []
    for edge in edges:
        if not isinstance(edge, Mapping):
            continue
        src = _normalize_rel_path(str(edge.get("source") or ""))
        dst = _normalize_rel_path(str(edge.get("target") or ""))
        if src and dst:
            normalized.append({"source": src, "target": dst})
    return normalized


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
    import_edges: Sequence[Mapping[str, str]] | None = None,
    base_import_edges: Sequence[Mapping[str, str]] | None = None,
    baseline_import_edges: Sequence[Mapping[str, str]] | None = None,
    deny_new_cycles: bool = False,
    forbidden_imports: Sequence[Mapping[str, Any]] = (),
    code_guard: Mapping[str, Any] | None = None,
    codeowners_content: str | None = None,
) -> RiskGateResult:
    """Evaluate pre-edit / pre-commit behavioral risk for a set of target files."""
    cg_rules: Mapping[str, Any] = {}
    if isinstance(code_guard, Mapping):
        raw_cg_rules = code_guard.get("rules")
        if isinstance(raw_cg_rules, Mapping):
            cg_rules = raw_cg_rules

    min_coupling_ratio = 0.70
    raw_min_coupling = cg_rules.get("min_coupling_pct")
    if raw_min_coupling is not None and not isinstance(raw_min_coupling, bool):
        try:
            parsed_min = float(raw_min_coupling)
        except (TypeError, ValueError):
            parsed_min = -1.0
        if isinstance(raw_min_coupling, float) and 0.0 < parsed_min <= 1.0:
            min_coupling_ratio = parsed_min
        elif parsed_min > 0.0:
            min_coupling_ratio = min(parsed_min, 100.0) / 100.0

    require_codeowners_on_hotspots = bool(cg_rules.get("require_codeowners_on_hotspots"))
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

    # Evaluate opt-in architectural import policies (directed forbidden imports & new cycles).
    norm_head_edges = _normalize_import_edges(import_edges) if import_edges is not None else None
    effective_base_raw = (
        base_import_edges if base_import_edges is not None else baseline_import_edges
    )
    norm_base_edges = (
        _normalize_import_edges(effective_base_raw) if effective_base_raw is not None else None
    )

    if forbidden_imports and norm_head_edges is not None and seen_targets:
        for policy in forbidden_imports:
            if not isinstance(policy, Mapping) or policy.get("enabled") is False:
                continue
            src_pat = _normalize_rel_path(str(policy.get("from") or policy.get("source") or ""))
            dst_pat = _normalize_rel_path(str(policy.get("to") or policy.get("target") or ""))
            if not src_pat or not dst_pat:
                continue
            violating_edges: list[tuple[str, str]] = []
            violating_sources: set[str] = set()
            for edge in norm_head_edges:
                src = edge["source"]
                dst = edge["target"]
                if (
                    src in seen_targets
                    and glob_matches_path(src_pat, src)
                    and glob_matches_path(dst_pat, dst)
                ):
                    violating_edges.append((src, dst))
                    violating_sources.add(src)
            if violating_sources:
                ordered_hits = [p for p in normalized_targets if p in violating_sources]
                rule_id = str(policy.get("id") or "forbidden_imports").strip() or "forbidden_imports"
                raw_sev = str(policy.get("severity") or "high").strip().lower()
                sev: SeverityLevel = (
                    raw_sev if raw_sev in _VALID_SEVERITIES else "high"  # type: ignore[assignment]
                )
                sample = ", ".join(f"{s} -> {d}" for s, d in violating_edges[:3])
                msg = (
                    str(policy.get("message") or "").strip()
                    or f"Forbidden import boundary ({src_pat} -> {dst_pat}): {sample}."
                )
                matched_rules.append(
                    {
                        "id": rule_id,
                        "title": str(policy.get("title") or "Forbidden import boundary").strip(),
                        "pattern": f"{src_pat} -> {dst_pat}",
                        "severity": sev,
                        "blocking": sev in ("critical", "high"),
                        "message": msg,
                        "matched_files": ordered_hits,
                    }
                )

    # Require explicit opt-in and a known baseline snapshot before flagging new cycles.
    detected_new_cycles: list[list[str]] = []
    if (
        deny_new_cycles
        and norm_head_edges is not None
        and norm_base_edges is not None
        and seen_targets
    ):
        detected_new_cycles = new_import_cycles(norm_base_edges, norm_head_edges, seen_targets)
        if detected_new_cycles:
            cycle_files = [
                p for p in normalized_targets
                if any(p in cycle for cycle in detected_new_cycles)
            ] or list(normalized_targets)
            cycle_preview = "; ".join(" -> ".join(c) for c in detected_new_cycles[:3])
            matched_rules.append(
                {
                    "id": "deny_new_cycles",
                    "title": "Deny new import cycles",
                    "pattern": "deny_new_cycles",
                    "severity": "high",
                    "blocking": True,
                    "message": (
                        f"Introduced {len(detected_new_cycles)} new import cycle(s): {cycle_preview}"
                    ),
                    "matched_files": cycle_files,
                }
            )

    # Enforce code_guard.rules.require_codeowners_on_hotspots when enabled.
    if require_codeowners_on_hotspots and hotspot_matches:
        co_rules: list[CodeownerRule] = []
        raw_co_text = (
            codeowners_content
            if codeowners_content is not None
            else (
                ownership.get("codeowners_content")
                if isinstance(ownership.get("codeowners_content"), str)
                else None
            )
        )
        if raw_co_text:
            co_rules, _ = parse_codeowners(raw_co_text)
        elif isinstance(ownership.get("codeowners_rules"), Sequence):
            co_rules = [
                r for r in ownership["codeowners_rules"] if isinstance(r, CodeownerRule)
            ]

        co_by_file_raw = ownership.get("codeowners_by_file")
        co_by_file: dict[str, Sequence[str]] = (
            {
                _normalize_rel_path(str(k)): v
                for k, v in co_by_file_raw.items()
                if isinstance(v, Sequence) and not isinstance(v, (str, bytes))
            }
            if isinstance(co_by_file_raw, Mapping)
            else {}
        )

        unowned_hotspots: list[str] = []
        for profile in hotspot_matches:
            hs_path = profile["file"]
            fo_entry = file_ownership_index.get(hs_path) or {}
            fo_owners = fo_entry.get("codeowners")
            has_fo_owners = (
                isinstance(fo_owners, Sequence)
                and not isinstance(fo_owners, (str, bytes))
                and len(fo_owners) > 0
            )
            has_map_owners = bool(co_by_file.get(hs_path))
            has_rule_owners = bool(resolve_codeowners_for_path(hs_path, co_rules)) if co_rules else False
            if not (has_fo_owners or has_map_owners or has_rule_owners):
                unowned_hotspots.append(hs_path)

        if unowned_hotspots:
            matched_rules.append(
                {
                    "id": "require_codeowners_on_hotspots",
                    "title": "Require CODEOWNERS on hotspots",
                    "pattern": "require_codeowners_on_hotspots",
                    "severity": "high",
                    "blocking": True,
                    "message": (
                        "Touched hotspot file(s) lack a CODEOWNERS entry: "
                        + ", ".join(unowned_hotspots[:5])
                        + "."
                    ),
                    "matched_files": unowned_hotspots,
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
    has_strong_missing_coupling = any(
        m["coupling_ratio"] >= min_coupling_ratio for m in missing_cochange_files
    )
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
        new_cycles=tuple(tuple(cycle) for cycle in detected_new_cycles),
        ci_head_status=ci_head_status,
        confidence=round(float(confidence), 2),
        coverage=dict(coverage) if coverage is not None else None,
    )


__all__ = [
    "evaluate_change_risk",
    "glob_matches_path",
    "load_local_repo_config",
    "load_local_repo_rules",
    "parse_repo_config",
]
