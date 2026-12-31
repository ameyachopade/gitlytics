# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline SemVer suggestions and redacted multi-template release notes.

Provides deterministic version recommendations (including 0.x policy,
prerelease channels, and per-component overrides) and six Markdown release
note templates with secret redaction, exclusion filtering, and explicit
coverage caveats. Never mutates repository files or makes network calls.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping, Sequence
from typing import Any, Optional

from .release_readiness import _UNSUPPORTED_CODE_EXTS

SUPPORTED_TEMPLATES: tuple[str, ...] = (
    "developer",
    "end_user",
    "github",
    "security",
    "engineering",
    "migration",
)

SUPPORTED_CHANNELS: tuple[str, ...] = ("alpha", "beta", "rc")

_SUPPORTED_SYMBOL_EXTS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_SUPPORTED_LANG_NAMES = frozenset(
    {"python", "py", "javascript", "js", "jsx", "typescript", "ts", "tsx", "mjs", "cjs"}
)

_SEMVER_RE = re.compile(
    r"^v?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

_CONVENTIONAL_RE = re.compile(
    r"^(?P<kind>feat|fix|perf|refactor|docs|chore|build|ci|test|style|revert)"
    r"(?:\((?P<scope>[^)]+)\))?(?P<breaking>!)?:\s*(?P<desc>.+)$",
    re.IGNORECASE,
)

_BREAKING_BODY_RE = re.compile(r"\bBREAKING[ -]CHANGE\s*:", re.IGNORECASE)
_SECURITY_HINT_RE = re.compile(
    r"\b(security|vuln(?:erability)?|cve-\d{4}-\d+|xss|csrf|ssrf|sqli|injection|"
    r"auth(?:entication|orization)?|token|secret|credential|redact|permission|sandbox)\b",
    re.IGNORECASE,
)

# Order matters: scrub private key blocks, URL credentials, Bearer values,
# known token prefixes, and key=value secret assignments before output.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED]",
    ),
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+):[^/\s@]+@"), r"\1:[REDACTED]@"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"\b(?P<key>[A-Za-z0-9_]*(?:secret|token|password|passwd|api[_-]?key|"
            r"client[_-]?secret|private[_-]?key|access[_-]?token|auth[_-]?token|"
            r"credentials?|authorization))\b\s*(?P<sep>[:=])\s*"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;)>\]]+)",
            re.IGNORECASE,
        ),
        r"\g<key>\g<sep>[REDACTED]",
    ),
)

_SENSITIVE_FIELD_KEYS = frozenset(
    {
        "secret",
        "token",
        "password",
        "passwd",
        "api_key",
        "api-key",
        "client_secret",
        "private_key",
        "access_token",
        "auth_token",
        "credential",
        "credentials",
        "authorization",
        "before_value",
        "after_value",
        "internal_metadata",
        "_internal",
        "author_email",
    }
)


def redact_secrets(text: str) -> str:
    """Redact common token, credential, and key=value secret patterns from text."""
    if not text:
        return ""
    cleaned = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _parse_semver(raw: Optional[str]) -> Optional[tuple[int, int, int, Optional[str], Optional[int]]]:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    match = _SEMVER_RE.match(cleaned)
    if not match:
        return None
    major = int(match.group("major"))
    minor = int(match.group("minor"))
    patch = int(match.group("patch"))
    pre = match.group("pre")
    pre_label: Optional[str] = None
    pre_num: Optional[int] = None
    if pre:
        parts = pre.split(".")
        pre_label = parts[0].lower()
        if len(parts) >= 2 and parts[-1].isdigit():
            pre_num = int(parts[-1])
        else:
            pre_num = 0
    return major, minor, patch, pre_label, pre_num


def _classify_change(item: Mapping[str, Any]) -> str:
    """Classify a single change dict into breaking, feat, fix, revert, or other."""
    ctype = str(item.get("change_type") or item.get("type") or item.get("kind") or "").strip().lower()
    if (
        bool(item.get("breaking"))
        or ctype in ("removed", "signature_changed", "breaking", "breaking_change")
        or str(item.get("severity") or "").strip().lower() == "breaking"
    ):
        return "breaking"

    subject = str(item.get("subject") or item.get("message") or item.get("title") or "").strip()
    body = str(item.get("body") or "").strip()
    if _BREAKING_BODY_RE.search(subject) or _BREAKING_BODY_RE.search(body):
        return "breaking"

    match = _CONVENTIONAL_RE.match(subject.splitlines()[0] if subject else "")
    if match:
        if match.group("breaking"):
            return "breaking"
        kind = match.group("kind").lower()
        if kind == "feat":
            return "feat"
        if kind in ("fix", "perf"):
            return "fix"
        if kind == "revert":
            return "revert"
        return "other"

    if ctype == "feat" or ctype == "feature":
        return "feat"
    if ctype in ("fix", "bugfix", "perf"):
        return "fix"
    if ctype == "revert" or subject.lower().startswith("revert "):
        return "revert"
    return "other"


def _apply_bump(major: int, minor: int, patch: int, bump: str) -> tuple[int, int, int]:
    if bump == "major":
        return major + 1, 0, 0
    if bump == "minor":
        return major, minor + 1, 0
    if bump == "patch":
        return major, minor, patch + 1
    return major, minor, patch


def suggest_version(
    current: Optional[str],
    changes: Sequence[Mapping[str, Any]],
    *,
    channel: Optional[str] = None,
    zero_minor_breaking: bool = True,
    component: Optional[str] = None,
    component_overrides: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Suggest the next SemVer string deterministically without editing files."""
    clean_channel: Optional[str] = None
    if channel is not None and str(channel).strip():
        clean_channel = str(channel).strip().lower()
        if clean_channel not in SUPPORTED_CHANNELS:
            raise ValueError(
                f"Unsupported prerelease channel {channel!r}; expected one of {list(SUPPORTED_CHANNELS)}."
            )

    parsed = _parse_semver(current)
    if parsed is None:
        return {
            "current": current if current else None,
            "version": None,
            "bump": None,
            "channel": clean_channel,
            "ambiguous": True,
            "reason": (
                "Current version is missing or ambiguous; supply an explicit SemVer "
                "string such as '1.4.2' (no files were modified)."
            ),
            "policy": "0.x-breaking-minor" if zero_minor_breaking else "strict-semver",
            "signals": {"breaking": 0, "features": 0, "fixes": 0, "reverts": 0, "other": 0},
            "mutated_files": False,
        }

    major, minor, patch, cur_pre_label, cur_pre_num = parsed
    policy = "0.x-breaking-minor" if zero_minor_breaking else "strict-semver"

    counts = {"breaking": 0, "features": 0, "fixes": 0, "reverts": 0, "other": 0}
    for item in changes or ():
        if not isinstance(item, Mapping):
            continue
        category = _classify_change(item)
        if category == "breaking":
            counts["breaking"] += 1
        elif category == "feat":
            counts["features"] += 1
        elif category in ("fix",):
            counts["fixes"] += 1
        elif category == "revert":
            counts["reverts"] += 1
        else:
            counts["other"] += 1

    reason_parts: list[str] = []
    if counts["breaking"] > 0:
        if major == 0 and zero_minor_breaking:
            bump = "minor"
            reason_parts.append(
                f"Detected {counts['breaking']} breaking change(s) under 0.x policy "
                "(breaking changes bump minor, compatible fixes bump patch)."
            )
        else:
            bump = "major"
            reason_parts.append(f"Detected {counts['breaking']} breaking change(s); bumping major.")
    elif counts["features"] > 0:
        bump = "minor"
        reason_parts.append(f"Detected {counts['features']} feature change(s); bumping minor.")
    elif counts["fixes"] > 0 or counts["reverts"] > 0:
        bump = "patch"
        total_patch = counts["fixes"] + counts["reverts"]
        reason_parts.append(f"Detected {total_patch} fix/revert change(s); bumping patch.")
    else:
        bump = "none"
        reason_parts.append("No breaking, feature, or fix changes detected; version unchanged.")

    override_applied = False
    if component and component_overrides and component in component_overrides:
        override_raw = str(component_overrides[component]).strip()
        override_lower = override_raw.lower()
        if override_lower in ("major", "minor", "patch", "none"):
            bump = override_lower
            override_applied = True
            reason_parts.append(f"Applied component override '{component}: {override_lower}'.")
        elif _parse_semver(override_raw) is not None:
            o_maj, o_min, o_pat, o_pre_lbl, o_pre_num = _parse_semver(override_raw)  # type: ignore[misc]
            target_version = f"{o_maj}.{o_min}.{o_pat}"
            if o_pre_lbl is not None:
                target_version = override_raw.lstrip("v")
            elif clean_channel:
                target_version = f"{target_version}-{clean_channel}.1"
            return {
                "current": str(current).strip(),
                "version": target_version,
                "bump": "override",
                "channel": clean_channel,
                "ambiguous": False,
                "override_applied": True,
                "reason": f"Applied explicit component version override '{component}: {target_version}'.",
                "policy": policy,
                "signals": counts,
                "mutated_files": False,
            }
        else:
            raise ValueError(
                f"Invalid override {override_raw!r} for component {component!r}; "
                "expected 'major', 'minor', 'patch', 'none', or a SemVer string."
            )

    if cur_pre_label and clean_channel:
        if cur_pre_label == clean_channel and not (
            counts["breaking"] > 0 and major >= 1 and (minor > 0 or patch > 0)
        ) and not override_applied:
            next_seq = (cur_pre_num or 0) + 1
            version = f"{major}.{minor}.{patch}-{clean_channel}.{next_seq}"
            reason_parts.append(f"Incremented prerelease channel '{clean_channel}' to .{next_seq}.")
        elif cur_pre_label != clean_channel and not override_applied:
            version = f"{major}.{minor}.{patch}-{clean_channel}.1"
            reason_parts.append(f"Promoted prerelease channel from '{cur_pre_label}' to '{clean_channel}.1'.")
        else:
            new_maj, new_min, new_pat = _apply_bump(major, minor, patch, bump)
            version = f"{new_maj}.{new_min}.{new_pat}-{clean_channel}.1"
            reason_parts.append(f"Started prerelease channel '{clean_channel}.1'.")
    elif cur_pre_label and clean_channel is None:
        if counts["breaking"] > 0 and major >= 1 and (minor > 0 or patch > 0):
            new_maj, new_min, new_pat = _apply_bump(major, minor, patch, bump)
            version = f"{new_maj}.{new_min}.{new_pat}"
        else:
            version = f"{major}.{minor}.{patch}"
            reason_parts.append("Graduated prerelease version to stable release.")
    else:
        new_maj, new_min, new_pat = _apply_bump(major, minor, patch, bump)
        version = f"{new_maj}.{new_min}.{new_pat}"
        if clean_channel and bump != "none":
            version = f"{version}-{clean_channel}.1"
            reason_parts.append(f"Tagged prerelease channel '{clean_channel}.1'.")

    result: dict[str, Any] = {
        "current": str(current).strip(),
        "version": version,
        "bump": bump,
        "channel": clean_channel,
        "ambiguous": False,
        "override_applied": override_applied,
        "reason": " ".join(reason_parts),
        "policy": policy,
        "signals": counts,
        "mutated_files": False,
    }
    if component_overrides:
        result["component_overrides"] = dict(component_overrides)
    return result


def build_change_entries(release_report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build normalized change dicts from a run_local_release_check result."""
    entries: list[dict[str, Any]] = []
    for sym in release_report.get("breaking_symbols") or ():
        if isinstance(sym, Mapping):
            entries.append(dict(sym))
    for commit in release_report.get("commits_since_tag") or ():
        if isinstance(commit, Mapping):
            entries.append(dict(commit))
    for path_item in release_report.get("unsupported_files") or ():
        if isinstance(path_item, str) and path_item.strip():
            ext = posixpath.splitext(path_item)[1].lstrip(".").lower()
            entries.append(
                {
                    "file": path_item,
                    "language": ext or "unknown",
                    "change_type": "unsupported_language",
                    "unsupported": True,
                }
            )
    return entries


def _normalize_template(template: str) -> str:
    clean = (template or "github").strip().lower().replace("-", "_")
    if clean not in SUPPORTED_TEMPLATES:
        raise ValueError(
            f"Unsupported release notes template {template!r}; expected one of {list(SUPPORTED_TEMPLATES)}."
        )
    return clean


def _sanitize_mapping(item: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, val in item.items():
        key_str = str(key).strip()
        if key_str.lower() in _SENSITIVE_FIELD_KEYS:
            continue
        if isinstance(val, str):
            cleaned[key_str] = redact_secrets(val)
        else:
            cleaned[key_str] = val
    return cleaned


def _matches_exclusion(item: Mapping[str, Any], exclusions: Sequence[str]) -> bool:
    if not exclusions:
        return False
    haystack_parts = [
        str(item.get(k) or "")
        for k in ("subject", "message", "title", "file", "name", "author", "sha", "id", "kind", "change_type")
    ]
    haystack = " ".join(haystack_parts).casefold()
    for pattern in exclusions:
        token = str(pattern or "").strip().casefold()
        if token and token in haystack:
            return True
    return False


def _collect_unsupported_languages(
    changes: Sequence[Mapping[str, Any]],
    coverage: Optional[Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    langs: set[str] = set()
    files: set[str] = set()
    if isinstance(coverage, Mapping):
        for lang in coverage.get("unsupported_languages") or ():
            clean = str(lang or "").strip().lower()
            if clean:
                langs.add(clean)
        for path in coverage.get("unsupported_files") or ():
            clean_path = str(path or "").strip()
            if clean_path:
                files.add(clean_path)

    for item in changes:
        if not isinstance(item, Mapping):
            continue
        lang = str(item.get("language") or "").strip().lower()
        file_path = str(item.get("file") or "").strip()
        if bool(item.get("unsupported")) or str(item.get("change_type") or "").lower() == "unsupported_language":
            if lang:
                langs.add(lang)
            if file_path:
                files.add(file_path)
        elif lang and lang not in _SUPPORTED_LANG_NAMES:
            langs.add(lang)
        elif file_path:
            ext = posixpath.splitext(file_path)[1].lower()
            if ext in _UNSUPPORTED_CODE_EXTS and ext not in _SUPPORTED_SYMBOL_EXTS:
                langs.add(ext.lstrip("."))
                files.add(file_path)

    return sorted(langs), sorted(files)


def _format_commit_desc(item: Mapping[str, Any], *, include_sha: bool) -> str:
    raw_subject = str(item.get("subject") or item.get("message") or item.get("title") or "").strip()
    first_line = raw_subject.splitlines()[0] if raw_subject else ""
    match = _CONVENTIONAL_RE.match(first_line)
    desc = match.group("desc").strip() if match else first_line
    desc = redact_secrets(desc)
    sha = str(item.get("sha") or "").strip()[:7]
    if include_sha and sha:
        return f"- {desc} (`{sha}`)"
    return f"- {desc}"


def _format_breaking_line(item: Mapping[str, Any], *, include_file: bool) -> str:
    ctype = redact_secrets(str(item.get("change_type") or "breaking"))
    kind = redact_secrets(str(item.get("kind") or "symbol"))
    name = redact_secrets(str(item.get("name") or "")).strip()
    file_path = redact_secrets(str(item.get("file") or "")).strip()
    hint = redact_secrets(str(item.get("migration_hint") or "")).strip()
    if name:
        location = f" in `{file_path}`" if (include_file and file_path) else ""
        base = f"- **{ctype}** {kind} `{name}`{location}"
    else:
        base = _format_commit_desc(item, include_sha=include_file)
    if hint:
        base += f" - Migration: {hint}"
    return base


def _prepare_release_notes_data(
    changes: Sequence[Mapping[str, Any]],
    template: str = "github",
    *,
    exclusions: Optional[Sequence[str]] = None,
    coverage: Optional[Mapping[str, Any]] = None,
    version: Optional[str] = None,
) -> dict[str, Any]:
    tmpl = _normalize_template(template)
    clean_exclusions = [str(x).strip() for x in (exclusions or ()) if str(x or "").strip()]
    raw_items = [item for item in (changes or ()) if isinstance(item, Mapping)]
    unsupported_langs, unsupported_files = _collect_unsupported_languages(raw_items, coverage)

    partial_reasons: list[str] = []
    if isinstance(coverage, Mapping) and str(coverage.get("status") or "").lower() == "partial":
        partial_reasons = [str(r) for r in (coverage.get("reasons") or ()) if str(r).strip()]

    filtered: list[dict[str, Any]] = []
    for raw in raw_items:
        if bool(raw.get("internal")) or bool(raw.get("exclude")):
            continue
        if str(raw.get("change_type") or "").lower() == "unsupported_language":
            continue
        sanitized = _sanitize_mapping(raw)
        if _matches_exclusion(sanitized, clean_exclusions):
            continue
        filtered.append(sanitized)

    breaking: list[dict[str, Any]] = []
    features: list[dict[str, Any]] = []
    fixes: list[dict[str, Any]] = []
    reverts: list[dict[str, Any]] = []
    security_items: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    contributors: set[str] = set()

    for item in filtered:
        author = str(item.get("author") or "").strip()
        if author and "bot" not in author.lower():
            contributors.add(redact_secrets(author))
        category = _classify_change(item)
        text_probe = " ".join(
            str(item.get(k) or "") for k in ("subject", "message", "title", "name", "file")
        )
        if _SECURITY_HINT_RE.search(text_probe):
            security_items.append(item)
        if category == "breaking":
            breaking.append(item)
        elif category == "feat":
            features.append(item)
        elif category == "fix":
            fixes.append(item)
        elif category == "revert":
            reverts.append(item)
        else:
            other.append(item)

    return {
        "template": tmpl,
        "version": redact_secrets(version) if version else None,
        "filtered": filtered,
        "breaking": breaking,
        "features": features,
        "fixes": fixes,
        "reverts": reverts,
        "security": security_items,
        "other": other,
        "contributors": sorted(contributors)[:30],
        "unsupported_languages": unsupported_langs,
        "unsupported_files": unsupported_files,
        "partial_reasons": partial_reasons,
    }


def build_release_notes_json(
    changes: Sequence[Mapping[str, Any]],
    template: str = "github",
    *,
    exclusions: Optional[Sequence[str]] = None,
    coverage: Optional[Mapping[str, Any]] = None,
    version: Optional[str] = None,
) -> dict[str, Any]:
    """Build redacted structured JSON changelog entries sharing the Markdown pipeline."""
    data = _prepare_release_notes_data(
        changes,
        template=template,
        exclusions=exclusions,
        coverage=coverage,
        version=version,
    )
    has_caveat = bool(
        data["unsupported_languages"] or data["unsupported_files"] or data["partial_reasons"]
    )
    caveat: Optional[dict[str, Any]] = None
    if has_caveat:
        caveat = {
            "unsupported_languages": data["unsupported_languages"],
            "unsupported_files": [redact_secrets(p) for p in data["unsupported_files"][:15]],
            "partial_reasons": data["partial_reasons"],
        }
    return {
        "template": data["template"],
        "version": data["version"],
        "breaking": data["breaking"][:30],
        "features": data["features"][:40],
        "fixes": data["fixes"][:40],
        "reverts": data["reverts"][:20],
        "security": data["security"][:30],
        "other": data["other"][:30],
        "contributors": data["contributors"],
        "coverage_caveat": caveat,
    }


def build_release_notes(
    changes: Sequence[Mapping[str, Any]],
    template: str = "github",
    *,
    exclusions: Optional[Sequence[str]] = None,
    coverage: Optional[Mapping[str, Any]] = None,
    version: Optional[str] = None,
) -> str:
    """Render redacted Markdown release notes using one of six templates."""
    data = _prepare_release_notes_data(
        changes,
        template=template,
        exclusions=exclusions,
        coverage=coverage,
        version=version,
    )
    tmpl = data["template"]
    filtered = data["filtered"]
    breaking = data["breaking"]
    features = data["features"]
    fixes = data["fixes"]
    reverts = data["reverts"]
    security_items = data["security"]
    other = data["other"]
    contributors = data["contributors"]
    unsupported_langs = data["unsupported_languages"]
    unsupported_files = data["unsupported_files"]
    partial_reasons = data["partial_reasons"]

    has_caveat = bool(unsupported_langs or unsupported_files or partial_reasons)

    def _caveat_lines() -> list[str]:
        if not has_caveat:
            return []
        out = ["### Coverage Caveat"]
        if unsupported_langs or unsupported_files:
            lang_str = ", ".join(unsupported_langs) if unsupported_langs else "unknown"
            out.append(
                f"- Compatibility could not be verified automatically for unsupported language(s): {lang_str}."
            )
            for path in unsupported_files[:15]:
                out.append(f"- Unchecked file: `{redact_secrets(path)}`")
        if partial_reasons:
            out.append(
                f"- Evidence coverage is partial ({', '.join(partial_reasons)}); verify remaining checks manually."
            )
        out.append("")
        return out

    title_suffix = f" {data['version']}" if data["version"] else ""
    lines: list[str] = []

    if tmpl == "developer":
        lines.extend([f"## Developer Release Notes{title_suffix}", ""])
        lines.extend(_caveat_lines())
        if breaking:
            lines.append("### Breaking Changes")
            lines.extend(_format_breaking_line(i, include_file=True) for i in breaking[:30])
            lines.append("")
        if features:
            lines.append("### Features")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in features[:40])
            lines.append("")
        if fixes or reverts:
            lines.append("### Fixes & Reverts")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in (fixes + reverts)[:40])
            lines.append("")
        if other:
            lines.append("### Internal & Refactors")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in other[:30])
            lines.append("")

    elif tmpl == "end_user":
        lines.extend([f"## What's New{title_suffix}", ""])
        lines.extend(_caveat_lines())
        if breaking:
            lines.append("### Important Changes")
            lines.extend(_format_breaking_line(i, include_file=False) for i in breaking[:20])
            lines.append("")
        if features:
            lines.append("### New Features")
            lines.extend(_format_commit_desc(i, include_sha=False) for i in features[:30])
            lines.append("")
        if fixes:
            lines.append("### Improvements & Fixes")
            lines.extend(_format_commit_desc(i, include_sha=False) for i in fixes[:30])
            lines.append("")
        if not (breaking or features or fixes):
            lines.append("- Maintenance updates and stability improvements.")
            lines.append("")

    elif tmpl == "security":
        lines.extend([f"## Security Summary{title_suffix}", ""])
        lines.extend(_caveat_lines())
        if security_items:
            lines.append("### Security-Relevant Changes")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in security_items[:30])
            lines.append("")
        if breaking:
            lines.append("### Breaking API Changes")
            lines.extend(_format_breaking_line(i, include_file=True) for i in breaking[:30])
            lines.append("")
        if not security_items and not has_caveat:
            lines.append("- No security-labeled commits were identified in this diff.")
            lines.append("")
        lines.append("### Advisory Verification")
        lines.append("- Confirm external CVE feeds, dependency advisories, and secrets scans before publishing.")
        lines.append("")

    elif tmpl == "engineering":
        lines.extend([f"## Engineering Summary{title_suffix}", ""])
        lines.append(
            f"- Changes reviewed: {len(filtered)} "
            f"(breaking: {len(breaking)}, features: {len(features)}, fixes: {len(fixes)}, reverts: {len(reverts)})"
        )
        lines.append("")
        lines.extend(_caveat_lines())
        if breaking:
            lines.append("### Breaking Symbol Evidence")
            lines.extend(_format_breaking_line(i, include_file=True) for i in breaking[:30])
            lines.append("")
        if features:
            lines.append("### Feature Work")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in features[:30])
            lines.append("")
        if fixes or reverts:
            lines.append("### Defect Fixes & Reverts")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in (fixes + reverts)[:30])
            lines.append("")
        if other:
            lines.append("### Maintenance")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in other[:20])
            lines.append("")

    elif tmpl == "migration":
        lines.extend([f"## Migration Guide{title_suffix}", ""])
        lines.extend(_caveat_lines())
        if breaking:
            lines.append("### Breaking Changes Requiring Action")
            lines.extend(_format_breaking_line(i, include_file=True) for i in breaking[:30])
            lines.append("")
        elif not has_caveat:
            lines.append("- No supported public symbol removals or signature changes were detected.")
            lines.append("")
        lines.append("### Verification Checklist")
        lines.append("- Review affected callers for removed or signature-changed exports.")
        lines.append("- Validate configuration keys, runtime defaults, and downgrade steps.")
        lines.append("- Run targeted tests against the exact release candidate commit before tagging.")
        lines.append("")

    else:  # github
        lines.extend([f"## Release Notes{title_suffix}", ""])
        lines.extend(_caveat_lines())
        if breaking:
            lines.append("### Breaking Changes")
            lines.extend(_format_breaking_line(i, include_file=True) for i in breaking[:30])
            lines.append("")
        if features:
            lines.append("### Features")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in features[:40])
            lines.append("")
        if fixes:
            lines.append("### Fixes")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in fixes[:40])
            lines.append("")
        if reverts:
            lines.append("### Reverts")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in reverts[:20])
            lines.append("")
        if other:
            lines.append("### Other Changes")
            lines.extend(_format_commit_desc(i, include_sha=True) for i in other[:30])
            lines.append("")
        if contributors:
            lines.append("### Contributors")
            for name in sorted(contributors)[:30]:
                lines.append(f"- {name}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "SUPPORTED_CHANNELS",
    "SUPPORTED_TEMPLATES",
    "build_change_entries",
    "build_release_notes",
    "build_release_notes_json",
    "redact_secrets",
    "suggest_version",
]
