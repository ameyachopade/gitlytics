# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pre-release readiness gate and exported-symbol breaking-change diff.

Uses strictly Python stdlib AST and regex analysis to extract public symbols
from Python and JS/TS source files, detect removed or signature-changed exports
across a tag..HEAD range, compute a deterministic 0-100 readiness score and
verdict, and render risk-aware Markdown release notes.
"""

from __future__ import annotations

import ast
import hashlib
import posixpath
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from ._git_runner import read_blobs_size_bounded, run_git_bytes, validate_git_ref

_GIT_TIMEOUT_SECONDS = 25
_MAX_SOURCE_BYTES = 512 * 1024
_MAX_DIFF_FILES = 2000
_SYMBOL_EXTS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})

_JS_EXPORT_FUNC_RE = re.compile(
    r"^[ \t]*export[ \t]+(?:default[ \t]+)?(?:async[ \t]+)?function[ \t]*\*?[ \t]*"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)[ \t]*(?:<[^>\n]{1,200}>[ \t]*)?\((?P<params>[^)]{0,1000})\)",
    re.MULTILINE,
)
_JS_EXPORT_CLASS_RE = re.compile(
    r"^[ \t]*export[ \t]+(?:default[ \t]+)?(?:abstract[ \t]+)?class[ \t]+"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)(?P<header>[^\n{]{0,400})",
    re.MULTILINE,
)
_JS_EXPORT_TYPE_RE = re.compile(
    r"^[ \t]*export[ \t]+(?P<kind>type|interface|enum)[ \t]+"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)(?P<header>[^\n{=]{0,400})",
    re.MULTILINE,
)
_JS_EXPORT_ARROW_RE = re.compile(
    r"^[ \t]*export[ \t]+(?:const|let|var)[ \t]+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)"
    r"(?:[ \t]*:[ \t]*[^=\n]{1,200}|[ \t]*)=[ \t]*(?:async[ \t]+)?\((?P<params>[^)]{0,1000})\)[ \t]*(?::[ \t]*[^=\n]{1,200})?=>",
    re.MULTILINE,
)

_CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(?P<kind>feat|fix|perf|refactor|docs|chore|build|ci|test|revert)"
    r"(?:\([^)]+\))?(?P<breaking>!)?:\s*(?P<desc>.+)$",
    re.IGNORECASE,
)


def _normalize_path(path: str) -> str:
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _sig_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _format_py_arg(arg: ast.arg) -> str:
    if arg.annotation is not None:
        try:
            return f"{arg.arg}:{ast.unparse(arg.annotation)}"
        except Exception:
            return arg.arg
    return arg.arg


def _format_py_function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = []
    pos_args = list(args.posonlyargs) + list(args.args)
    default_offset = len(pos_args) - len(args.defaults)
    for idx, arg in enumerate(pos_args):
        piece = _format_py_arg(arg)
        if idx >= default_offset:
            piece += "=?"
        if idx == len(args.posonlyargs) - 1 and args.posonlyargs:
            piece += ",/"
        parts.append(piece)
    if args.vararg is not None:
        parts.append(f"*{_format_py_arg(args.vararg)}")
    elif args.kwonlyargs:
        parts.append("*")
    for kw_arg, kw_default in zip(args.kwonlyargs, args.kw_defaults):
        piece = _format_py_arg(kw_arg)
        if kw_default is not None:
            piece += "=?"
        parts.append(piece)
    if args.kwarg is not None:
        parts.append(f"**{_format_py_arg(args.kwarg)}")
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = ""
    if node.returns is not None:
        try:
            ret = f"->{ast.unparse(node.returns)}"
        except Exception:
            ret = ""
    return f"{prefix}({','.join(parts)}){ret}"


def _extract_python_all(tree: ast.Module) -> Optional[set[str]]:
    for stmt in tree.body:
        target_names: list[str] = []
        value: Optional[ast.expr] = None
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    target_names.append(target.id)
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target_names.append(stmt.target.id)
            value = stmt.value
        if "__all__" in target_names and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            names: set[str] = set()
            all_static = True
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    names.add(elt.value)
                else:
                    all_static = False
                    break
            if all_static:
                return names
    return None


def _extract_python_symbols(source: str) -> list[dict[str, str]]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []

    explicit_all = _extract_python_all(tree)
    symbols: list[dict[str, str]] = []
    seen: set[str] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
            if explicit_all is not None:
                if name not in explicit_all:
                    continue
            elif name.startswith("_"):
                continue
            if name in seen:
                continue
            seen.add(name)
            sig = _format_py_function_signature(node)
            symbols.append(
                {
                    "name": name,
                    "kind": "function",
                    "signature_hash": _sig_hash(f"function:{name}:{sig}"),
                }
            )
        elif isinstance(node, ast.ClassDef):
            name = node.name
            if explicit_all is not None:
                if name not in explicit_all:
                    continue
            elif name.startswith("_"):
                continue
            if name in seen:
                continue
            seen.add(name)
            bases: list[str] = []
            for base in node.bases:
                try:
                    bases.append(ast.unparse(base))
                except Exception:
                    bases.append("?")
            method_sigs: list[str] = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name == "__init__" or not item.name.startswith("_"):
                        method_sigs.append(f"{item.name}:{_format_py_function_signature(item)}")
            method_sigs.sort()
            sig_payload = f"class:{name}:({','.join(bases)}):{';'.join(method_sigs)}"
            symbols.append(
                {
                    "name": name,
                    "kind": "class",
                    "signature_hash": _sig_hash(sig_payload),
                }
            )

    symbols.sort(key=lambda item: (item["name"], item["kind"]))
    return symbols


def _strip_block_comments_linear(text: str) -> str:
    """Strip /* ... */ comments in strict O(n) time without regex backtracking."""
    if "/*" not in text or "*/" not in text:
        return text
    out: list[str] = []
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("/*", idx)
        if start == -1:
            out.append(text[idx:])
            break
        out.append(text[idx:start])
        end = text.find("*/", start + 2)
        if end == -1:
            out.append(text[start:])
            break
        idx = end + 2
    return "".join(out)


def _normalize_js_params(raw_params: str) -> str:
    cleaned = _strip_block_comments_linear(raw_params)
    cleaned = re.sub(r"//[^\n]*", "", cleaned)
    parts = [re.sub(r"\s+", " ", part).strip() for part in cleaned.split(",") if part.strip()]
    return ",".join(parts)


def _extract_js_ts_symbols(source: str) -> list[dict[str, str]]:
    symbols: list[dict[str, str]] = []
    seen: set[str] = set()

    for match in _JS_EXPORT_FUNC_RE.finditer(source):
        name = match.group("name")
        if name in seen:
            continue
        seen.add(name)
        params = _normalize_js_params(match.group("params") or "")
        symbols.append(
            {
                "name": name,
                "kind": "function",
                "signature_hash": _sig_hash(f"function:{name}:({params})"),
            }
        )

    for match in _JS_EXPORT_ARROW_RE.finditer(source):
        name = match.group("name")
        if name in seen:
            continue
        seen.add(name)
        params = _normalize_js_params(match.group("params") or "")
        symbols.append(
            {
                "name": name,
                "kind": "function",
                "signature_hash": _sig_hash(f"function:{name}:({params})"),
            }
        )

    for match in _JS_EXPORT_CLASS_RE.finditer(source):
        name = match.group("name")
        if name in seen:
            continue
        seen.add(name)
        header = re.sub(r"\s+", " ", (match.group("header") or "")).strip()
        symbols.append(
            {
                "name": name,
                "kind": "class",
                "signature_hash": _sig_hash(f"class:{name}:{header}"),
            }
        )

    for match in _JS_EXPORT_TYPE_RE.finditer(source):
        name = match.group("name")
        if name in seen:
            continue
        seen.add(name)
        kind = match.group("kind")
        header = re.sub(r"\s+", " ", (match.group("header") or "")).strip()
        symbols.append(
            {
                "name": name,
                "kind": "type" if kind in ("type", "interface", "enum") else kind,
                "signature_hash": _sig_hash(f"{kind}:{name}:{header}"),
            }
        )

    symbols.sort(key=lambda item: (item["name"], item["kind"]))
    return symbols


def extract_exported_symbols(rel_path: str, source: str) -> list[dict[str, str]]:
    """Extract public exported symbols from a Python or JS/TS source file."""
    if not source or len(source.encode("utf-8", errors="ignore")) > _MAX_SOURCE_BYTES:
        return []
    ext = posixpath.splitext(_normalize_path(rel_path))[1].lower()
    if ext == ".py":
        return _extract_python_symbols(source)
    if ext in _SYMBOL_EXTS:
        return _extract_js_ts_symbols(source)
    return []


def diff_exported_symbols(
    base_symbols: Mapping[str, Sequence[Mapping[str, Any]]],
    head_symbols: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Detect removed and signature-changed public exports between base and head."""
    norm_head: dict[str, dict[str, Mapping[str, Any]]] = {}
    for raw_file, items in (head_symbols or {}).items():
        path = _normalize_path(str(raw_file))
        if not path:
            continue
        by_name: dict[str, Mapping[str, Any]] = {}
        for item in items or ():
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if name and name not in by_name:
                by_name[name] = item
        norm_head[path] = by_name

    findings: list[dict[str, Any]] = []

    for raw_file in sorted((base_symbols or {}).keys(), key=lambda p: _normalize_path(str(p))):
        path = _normalize_path(str(raw_file))
        if not path:
            continue
        base_items = base_symbols.get(raw_file) or ()
        head_map = norm_head.get(path, {})

        seen_names: set[str] = set()
        for base_item in base_items:
            if not isinstance(base_item, Mapping):
                continue
            name = str(base_item.get("name") or "").strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            base_kind = str(base_item.get("kind") or "symbol").strip()
            base_sig = str(
                base_item.get("signature_hash") or base_item.get("signature") or ""
            ).strip()

            head_item = head_map.get(name)
            if head_item is None:
                findings.append(
                    {
                        "file": path,
                        "name": name,
                        "kind": base_kind,
                        "change_type": "removed",
                        "base_signature_hash": base_sig or None,
                        "head_signature_hash": None,
                        "severity": "high",
                        "message": f"Public {base_kind} `{name}` was removed from `{path}`.",
                    }
                )
                continue

            head_kind = str(head_item.get("kind") or base_kind).strip()
            head_sig = str(
                head_item.get("signature_hash") or head_item.get("signature") or ""
            ).strip()
            if head_kind != base_kind or (base_sig and head_sig and head_sig != base_sig):
                findings.append(
                    {
                        "file": path,
                        "name": name,
                        "kind": base_kind,
                        "change_type": "signature_changed",
                        "base_signature_hash": base_sig or None,
                        "head_signature_hash": head_sig or None,
                        "severity": "high",
                        "message": (
                            f"Public {base_kind} `{name}` signature changed in `{path}`."
                        ),
                    }
                )

    findings.sort(
        key=lambda item: (
            0 if item["change_type"] == "removed" else 1,
            item["file"].casefold(),
            item["name"].casefold(),
        )
    )
    return findings


def _render_release_notes_markdown(
    *,
    score: int,
    verdict: str,
    breaking_symbols: Sequence[Mapping[str, Any]],
    commits_since_tag: Sequence[Mapping[str, Any]],
    checks: Sequence[Mapping[str, Any]],
) -> str:
    lines: list[str] = [
        f"## Release Readiness Summary - {verdict.upper()} ({score}/100)",
        "",
    ]

    if breaking_symbols:
        lines.append("### Breaking Changes")
        for sym in breaking_symbols[:25]:
            ctype = str(sym.get("change_type") or "changed")
            kind = str(sym.get("kind") or "symbol")
            name = str(sym.get("name") or "")
            file_path = str(sym.get("file") or "")
            lines.append(f"- **{ctype}** {kind} `{name}` in `{file_path}`")
        lines.append("")

    features: list[str] = []
    fixes: list[str] = []
    reverts: list[str] = []
    other: list[str] = []

    for commit in commits_since_tag:
        if not isinstance(commit, Mapping):
            continue
        subject = str(commit.get("subject") or commit.get("message") or "").splitlines()[0].strip()
        if not subject:
            continue
        sha = str(commit.get("sha") or "").strip()[:7]
        suffix = f" (`{sha}`)" if sha else ""
        match = _CONVENTIONAL_PREFIX_RE.match(subject)
        if match:
            kind = match.group("kind").lower()
            desc = match.group("desc").strip()
            entry = f"- {desc}{suffix}"
            if kind == "feat":
                features.append(entry)
            elif kind == "fix":
                fixes.append(entry)
            elif kind == "revert":
                reverts.append(entry)
            else:
                other.append(entry)
        elif subject.lower().startswith("revert "):
            reverts.append(f"- {subject}{suffix}")
        else:
            other.append(f"- {subject}{suffix}")

    if features:
        lines.append("### Features")
        lines.extend(features[:30])
        lines.append("")
    if fixes:
        lines.append("### Fixes")
        lines.extend(fixes[:30])
        lines.append("")
    if reverts:
        lines.append("### Reverts")
        lines.extend(reverts[:20])
        lines.append("")
    if other:
        lines.append("### Other Changes")
        lines.extend(other[:30])
        lines.append("")

    lines.append("### Readiness Checks")
    for chk in checks:
        st = str(chk.get("status") or "unknown").upper()
        lines.append(f"- **[{st}]** {chk.get('label', chk.get('id', ''))}: {chk.get('detail', '')}")

    return "\n".join(lines).rstrip() + "\n"


_REQUIRED_EVIDENCE_SOURCES: tuple[str, ...] = (
    "head_ci",
    "critical_cves",
    "breaking_symbols",
    "unreviewed_hotspots",
)


def evaluate_release_readiness(
    *,
    head_ci_status: str,
    open_critical_cves: Optional[int] = 0,
    unreviewed_hotspot_prs: Optional[int] = 0,
    breaking_symbols: Sequence[Mapping[str, Any]] = (),
    immutable_releases_enabled: Optional[bool] = None,
    slsa_attestation_present: Optional[bool] = None,
    flaky_ci_pct: Optional[float] = None,
    commits_since_tag: Sequence[Mapping[str, Any]] = (),
    breaking_symbols_checked: bool = True,
    requested_window: Optional[str] = None,
    actual_window: Optional[str] = None,
    extra_missing_sources: Sequence[str] = (),
    source: str = "release_readiness",
) -> dict[str, Any]:
    """Compute a deterministic 0-100 release readiness score, verdict, and evidence."""
    ci_raw = (head_ci_status or "unknown").strip().lower()
    if ci_raw in ("passing", "pass", "success", "green"):
        ci_norm = "passing"
    elif ci_raw in ("failing", "fail", "failure", "error", "red", "cancelled", "timed_out"):
        ci_norm = "failing"
    elif ci_raw in ("pending", "running", "in_progress", "queued"):
        ci_norm = "pending"
    else:
        ci_norm = "unknown"

    cves = max(0, int(open_critical_cves)) if open_critical_cves is not None else None
    unreviewed = max(0, int(unreviewed_hotspot_prs)) if unreviewed_hotspot_prs is not None else None
    breaking_list = [dict(item) for item in (breaking_symbols or ()) if isinstance(item, Mapping)]
    commits_list = [dict(item) for item in (commits_since_tag or ()) if isinstance(item, Mapping)]

    score = 100
    checks: list[dict[str, Any]] = []
    hold_reasons: list[str] = []
    caution_reasons: list[str] = []
    missing_sources: list[str] = []

    def _record_missing(name: str) -> None:
        clean = str(name or "").strip()
        if clean and clean not in missing_sources:
            missing_sources.append(clean)

    for extra in extra_missing_sources or ():
        _record_missing(extra)

    # 1. HEAD CI check
    if ci_norm == "passing":
        checks.append(
            {
                "id": "head_ci",
                "label": "HEAD CI Status",
                "status": "pass",
                "blocking": False,
                "detail": "Latest CI checks on HEAD passed.",
            }
        )
    elif ci_norm == "failing":
        score -= 45
        hold_reasons.append("HEAD CI is failing")
        checks.append(
            {
                "id": "head_ci",
                "label": "HEAD CI Status",
                "status": "fail",
                "blocking": True,
                "detail": "HEAD CI is failing; fix failing checks before releasing.",
            }
        )
    elif ci_norm == "pending":
        score -= 15
        caution_reasons.append("HEAD CI is still pending")
        checks.append(
            {
                "id": "head_ci",
                "label": "HEAD CI Status",
                "status": "warn",
                "blocking": False,
                "detail": "HEAD CI runs are still in progress.",
            }
        )
    else:
        score -= 10
        _record_missing("head_ci")
        checks.append(
            {
                "id": "head_ci",
                "label": "HEAD CI Status",
                "status": "unknown",
                "blocking": False,
                "detail": "HEAD CI status was not observed (offline or no runs).",
            }
        )

    # 2. Critical CVEs
    if cves is None:
        score -= 10
        _record_missing("critical_cves")
        checks.append(
            {
                "id": "critical_cves",
                "label": "Critical Security Advisories",
                "status": "unknown",
                "blocking": False,
                "detail": "Critical security advisories were not checked.",
            }
        )
    elif cves > 0:
        score -= min(40, cves * 25)
        hold_reasons.append(f"{cves} open critical CVE(s)")
        checks.append(
            {
                "id": "critical_cves",
                "label": "Critical Security Advisories",
                "status": "fail",
                "blocking": True,
                "detail": f"{cves} open critical vulnerability alert(s) must be resolved.",
            }
        )
    else:
        checks.append(
            {
                "id": "critical_cves",
                "label": "Critical Security Advisories",
                "status": "pass",
                "blocking": False,
                "detail": "No open critical CVE alerts.",
            }
        )

    # 3. Exported symbol breaking changes
    if not breaking_symbols_checked:
        score -= 5
        _record_missing("breaking_symbols")
        checks.append(
            {
                "id": "breaking_symbols",
                "label": "Public API Compatibility",
                "status": "unknown",
                "blocking": False,
                "detail": "Public API compatibility was not evaluated (missing baseline tag or symbol diff).",
            }
        )
    elif breaking_list:
        score -= min(25, len(breaking_list) * 10)
        caution_reasons.append(f"{len(breaking_list)} exported symbol breaking change(s)")
        checks.append(
            {
                "id": "breaking_symbols",
                "label": "Public API Compatibility",
                "status": "warn",
                "blocking": False,
                "detail": (
                    f"Detected {len(breaking_list)} removed or signature-changed public symbol(s); "
                    "verify SemVer major bump and migration notes."
                ),
            }
        )
    else:
        checks.append(
            {
                "id": "breaking_symbols",
                "label": "Public API Compatibility",
                "status": "pass",
                "blocking": False,
                "detail": "No removed or signature-changed public symbols detected.",
            }
        )

    # 4. Unreviewed hotspot PRs
    if unreviewed is None:
        score -= 5
        _record_missing("unreviewed_hotspots")
        checks.append(
            {
                "id": "unreviewed_hotspots",
                "label": "Hotspot Review Coverage",
                "status": "unknown",
                "blocking": False,
                "detail": "Hotspot PR review coverage was not observed.",
            }
        )
    elif unreviewed > 0:
        score -= min(20, unreviewed * 8)
        caution_reasons.append(f"{unreviewed} unreviewed hotspot PR(s)")
        checks.append(
            {
                "id": "unreviewed_hotspots",
                "label": "Hotspot Review Coverage",
                "status": "warn",
                "blocking": False,
                "detail": f"{unreviewed} merged PR(s) touched churn hotspots without review.",
            }
        )
    else:
        checks.append(
            {
                "id": "unreviewed_hotspots",
                "label": "Hotspot Review Coverage",
                "status": "pass",
                "blocking": False,
                "detail": "No unreviewed hotspot PRs in release window.",
            }
        )

    # 5. CI Flakiness
    if flaky_ci_pct is not None:
        flaky_val = max(0.0, float(flaky_ci_pct))
        if flaky_val >= 25.0:
            score -= 15
            caution_reasons.append(f"elevated CI flake rate ({flaky_val:.1f}%)")
            flaky_status = "warn"
        elif flaky_val >= 15.0:
            score -= 10
            caution_reasons.append(f"elevated CI flake rate ({flaky_val:.1f}%)")
            flaky_status = "warn"
        elif flaky_val >= 5.0:
            score -= 5
            flaky_status = "warn"
        else:
            flaky_status = "pass"
        checks.append(
            {
                "id": "ci_flakiness",
                "label": "CI Flake Rate",
                "status": flaky_status,
                "blocking": False,
                "detail": f"Observed CI rerun flake rate is {flaky_val:.1f}%.",
            }
        )

    # 6. Immutable releases
    if immutable_releases_enabled is True:
        checks.append(
            {
                "id": "immutable_releases",
                "label": "Immutable Releases",
                "status": "pass",
                "blocking": False,
                "detail": "GitHub Immutable Releases protection is enabled.",
            }
        )
    elif immutable_releases_enabled is False:
        score -= 5
        checks.append(
            {
                "id": "immutable_releases",
                "label": "Immutable Releases",
                "status": "warn",
                "blocking": False,
                "detail": "GitHub Immutable Releases is not enabled for this repository.",
            }
        )
    else:
        _record_missing("immutable_releases")
        checks.append(
            {
                "id": "immutable_releases",
                "label": "Immutable Releases",
                "status": "unknown",
                "blocking": False,
                "detail": "Immutable Releases status not checked.",
            }
        )

    # 7. SLSA build provenance attestation
    if slsa_attestation_present is True:
        checks.append(
            {
                "id": "slsa_attestation",
                "label": "SLSA Provenance Attestation",
                "status": "pass",
                "blocking": False,
                "detail": "Build provenance attestation verified.",
            }
        )
    elif slsa_attestation_present is False:
        score -= 5
        checks.append(
            {
                "id": "slsa_attestation",
                "label": "SLSA Provenance Attestation",
                "status": "warn",
                "blocking": False,
                "detail": "No SLSA provenance attestation found for release artifacts.",
            }
        )
    else:
        _record_missing("slsa_attestation")
        checks.append(
            {
                "id": "slsa_attestation",
                "label": "SLSA Provenance Attestation",
                "status": "unknown",
                "blocking": False,
                "detail": "SLSA provenance attestation not checked.",
            }
        )

    required_missing = [item for item in _REQUIRED_EVIDENCE_SOURCES if item in missing_sources]
    window_mismatch = False
    if requested_window is not None and actual_window is not None and requested_window != actual_window:
        # An implicit "latest_tag..HEAD" request matches any accurately resolved "<tag>..HEAD" window.
        latest_tag_resolved = (
            requested_window == "latest_tag..HEAD"
            and actual_window.endswith("..HEAD")
            and actual_window != "history..HEAD"
        )
        window_mismatch = not latest_tag_resolved

    # Missing required evidence or a mismatched evaluation window must never
    # allow an unverified check to surface a green "ready" release verdict,
    # while non-blocking unknowns alone should stay "caution" rather than "hold".
    if required_missing:
        caution_reasons.append(f"missing required evidence ({', '.join(required_missing)})")
        score = min(score, 79)
        if not hold_reasons:
            score = max(score, 50)
    if window_mismatch:
        caution_reasons.append(
            f"evaluated window ({actual_window}) does not match requested window ({requested_window})"
        )
        score = min(score, 79)
        if not hold_reasons:
            score = max(score, 50)

    score = max(0, min(100, int(score)))

    if hold_reasons or score < 50:
        verdict = "hold"
    elif caution_reasons or score < 80:
        verdict = "caution"
    else:
        verdict = "ready"

    if window_mismatch:
        evidence_state = "stale"
    elif len(required_missing) == len(_REQUIRED_EVIDENCE_SOURCES):
        evidence_state = "unavailable"
    elif missing_sources:
        evidence_state = "partial"
    else:
        evidence_state = "verified"

    verified_ready = (
        verdict == "ready"
        and not required_missing
        and not window_mismatch
        and evidence_state == "verified"
    )

    evidence = {
        "state": evidence_state,
        "source": source,
        "verified_ready": verified_ready,
        "required_complete": len(required_missing) == 0,
        "missing_sources": list(missing_sources),
        "required_missing": list(required_missing),
        "requested_window": requested_window,
        "actual_window": actual_window,
        "window_mismatch": window_mismatch,
    }

    notes = _render_release_notes_markdown(
        score=score,
        verdict=verdict,
        breaking_symbols=breaking_list,
        commits_since_tag=commits_list,
        checks=checks,
    )

    if verdict == "hold":
        summary = "Release should be held: " + "; ".join(hold_reasons or ["readiness score below 50"]) + "."
    elif verdict == "caution":
        summary = "Release requires caution: " + "; ".join(caution_reasons or ["readiness score below 80"]) + "."
    else:
        summary = "Release readiness checks passed with no blocking issues."

    return {
        "score": score,
        "verdict": verdict,
        "summary": summary,
        "head_ci_status": ci_norm,
        "checks": checks,
        "breaking_symbols": breaking_list,
        "breaking_symbol_count": len(breaking_list),
        "commit_count": len(commits_list),
        "release_notes_markdown": notes,
        "missing_sources": list(missing_sources),
        "requested_window": requested_window,
        "actual_window": actual_window,
        "evidence": evidence,
    }


def _run_git_bytes(
    repo_dir: Path,
    args: Sequence[str],
    *,
    stdin_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    return run_git_bytes(
        repo_dir,
        args,
        stdin_bytes=stdin_bytes,
        check=check,
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def _validate_ref(ref: str) -> str:
    return validate_git_ref(ref)


def _read_blobs_for_paths(
    repo_root: Path,
    rev: str,
    paths: Sequence[str],
) -> dict[str, str]:
    """Read source blobs at a specific revision safely via size-bounded ls-tree + cat-file."""
    if not paths:
        return {}
    return read_blobs_size_bounded(
        repo_root,
        rev,
        paths,
        max_blob_bytes=_MAX_SOURCE_BYTES,
        max_files=_MAX_DIFF_FILES,
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def run_local_release_check(
    repo_path: str | Path = ".",
    *,
    since_tag: Optional[str] = None,
) -> dict[str, Any]:
    """Run offline pre-release readiness check on a local Git checkout."""
    base_dir = Path(repo_path).expanduser().resolve()
    root_proc = _run_git_bytes(base_dir, ["rev-parse", "--show-toplevel"])
    repo_root = Path(root_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()

    head_proc = _run_git_bytes(repo_root, ["rev-parse", "--verify", "HEAD^{commit}"])
    head_sha = head_proc.stdout.decode("ascii", errors="replace").strip()

    resolved_tag: Optional[str] = None
    base_sha: Optional[str] = None
    if since_tag:
        clean_tag = _validate_ref(since_tag)
        tag_proc = _run_git_bytes(
            repo_root,
            ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{clean_tag}^{{commit}}"],
            check=False,
        )
        if tag_proc.returncode != 0 or not tag_proc.stdout.strip():
            raise ValueError(f"Could not resolve tag or ref {since_tag!r}.")
        resolved_tag = clean_tag
        base_sha = tag_proc.stdout.decode("ascii", errors="replace").strip()
    else:
        desc_proc = _run_git_bytes(
            repo_root,
            ["describe", "--tags", "--abbrev=0", "HEAD"],
            check=False,
        )
        if desc_proc.returncode == 0 and desc_proc.stdout.strip():
            resolved_tag = desc_proc.stdout.decode("utf-8", errors="replace").strip()
            tag_proc = _run_git_bytes(
                repo_root,
                ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{resolved_tag}^{{commit}}"],
                check=False,
            )
            if tag_proc.returncode == 0 and tag_proc.stdout.strip():
                base_sha = tag_proc.stdout.decode("ascii", errors="replace").strip()

    rev_range = f"{base_sha}..{head_sha}" if base_sha else head_sha
    log_proc = _run_git_bytes(
        repo_root,
        ["log", rev_range, "--format=%H%x1f%s%x1f%aI", "-n", "500"],
        check=False,
    )
    commits_since_tag: list[dict[str, str]] = []
    if log_proc.returncode == 0 and log_proc.stdout:
        for line in log_proc.stdout.decode("utf-8", errors="replace").splitlines():
            parts = line.split("\x1f")
            if len(parts) >= 2 and parts[0].strip():
                commits_since_tag.append(
                    {
                        "sha": parts[0].strip(),
                        "subject": parts[1].strip(),
                        "date": parts[2].strip() if len(parts) >= 3 else "",
                    }
                )

    changed_files: list[str] = []
    breaking_symbols: list[dict[str, Any]] = []
    if base_sha:
        diff_proc = _run_git_bytes(
            repo_root,
            ["-c", "core.quotepath=false", "diff", "--name-only", "-z", base_sha, head_sha, "--"],
            check=False,
        )
        if diff_proc.returncode == 0 and diff_proc.stdout:
            for chunk in diff_proc.stdout.split(b"\x00"):
                if not chunk:
                    continue
                norm = _normalize_path(chunk.decode("utf-8", errors="replace"))
                if norm:
                    changed_files.append(norm)

        symbol_paths = [
            p for p in changed_files if posixpath.splitext(p)[1].lower() in _SYMBOL_EXTS
        ]
        if symbol_paths:
            base_blobs = _read_blobs_for_paths(repo_root, base_sha, symbol_paths)
            head_blobs = _read_blobs_for_paths(repo_root, head_sha, symbol_paths)
            base_syms = {
                path: extract_exported_symbols(path, src)
                for path, src in base_blobs.items()
            }
            head_syms = {
                path: extract_exported_symbols(path, src)
                for path, src in head_blobs.items()
            }
            breaking_symbols = diff_exported_symbols(base_syms, head_syms)

    # Identify changed files that overlap repository churn hotspots.
    touched_hotspots: list[dict[str, Any]] = []
    try:
        from .local_git import analyze_local_repo

        local_report = analyze_local_repo(repo_root, days=90)
        hotspot_map = {
            _normalize_path(str(h.get("file") or "")): h
            for h in (local_report.get("hotspots") or ())
            if isinstance(h, Mapping) and h.get("file")
        }
        for path in changed_files:
            if path in hotspot_map:
                touched_hotspots.append(dict(hotspot_map[path]))
    except Exception:
        touched_hotspots = []

    extra_missing: list[str] = []
    if not base_sha:
        extra_missing.append("baseline_tag")

    requested_window = (
        f"{clean_tag}..HEAD"
        if since_tag
        else ("latest_tag..HEAD" if resolved_tag else "history..HEAD")
    )
    actual_window = f"{resolved_tag}..HEAD" if resolved_tag else "history..HEAD"

    # Offline pure-Git execution cannot observe live CI, CVE feeds, or PR reviews;
    # pass None for unmeasured checks so missing evidence can never look verified-ready.
    result = evaluate_release_readiness(
        head_ci_status="unknown",
        open_critical_cves=None,
        unreviewed_hotspot_prs=None,
        breaking_symbols=breaking_symbols,
        breaking_symbols_checked=bool(base_sha),
        commits_since_tag=commits_since_tag,
        requested_window=requested_window,
        actual_window=actual_window,
        extra_missing_sources=extra_missing,
        source="local_git",
    )
    result["since_tag"] = resolved_tag
    result["base_sha"] = base_sha
    result["head_sha"] = head_sha
    result["changed_files_count"] = len(changed_files)
    result["touched_hotspots"] = touched_hotspots[:10]
    return result


__all__ = [
    "diff_exported_symbols",
    "evaluate_release_readiness",
    "extract_exported_symbols",
    "run_local_release_check",
]
