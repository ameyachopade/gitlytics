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
_MAX_LOG_COMMITS = 500
_SYMBOL_EXTS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_UNSUPPORTED_CODE_EXTS = frozenset(
    {
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".swift",
        ".cs",
        ".fs",
        ".rb",
        ".php",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hh",
        ".hpp",
        ".scala",
        ".ex",
        ".exs",
        ".dart",
        ".lua",
        ".zig",
        ".vue",
        ".svelte",
        ".proto",
        ".graphql",
        ".gql",
        ".sql",
    }
)
_GENERATED_HEADER_RE = re.compile(
    r"(?:@generated|code\s+generated|auto[- ]generated|do\s+not\s+edit)",
    re.IGNORECASE,
)
_GENERATED_SUFFIXES = (
    ".min.js",
    ".min.mjs",
    ".min.cjs",
    ".bundle.js",
    "_pb2.py",
    "_pb2_grpc.py",
)
_GENERATED_DIR_SEGMENTS = ("/generated/", "/dist/", "/build/")
_HEX_PREFIX_RE = re.compile(r"\A[0-9a-fA-F]{7,64}\Z")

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


def _extract_python_symbols_checked(source: str) -> tuple[list[dict[str, str]], bool]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [], False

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
    return symbols, True


def _extract_python_symbols(source: str) -> list[dict[str, str]]:
    symbols, _ok = _extract_python_symbols_checked(source)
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


def _extract_exported_symbols_checked(
    rel_path: str, source: str
) -> tuple[list[dict[str, str]], Optional[str]]:
    """Extract public symbols and report an error reason if oversized or unparseable."""
    if not source:
        return [], None
    if len(source.encode("utf-8", errors="ignore")) > _MAX_SOURCE_BYTES:
        return [], "oversized_file"
    ext = posixpath.splitext(_normalize_path(rel_path))[1].lower()
    if ext == ".py":
        symbols, parse_ok = _extract_python_symbols_checked(source)
        return symbols, (None if parse_ok else "symbol_parse_incomplete")
    if ext in _SYMBOL_EXTS:
        return _extract_js_ts_symbols(source), None
    return [], None


def extract_exported_symbols(rel_path: str, source: str) -> list[dict[str, str]]:
    """Extract public exported symbols from a Python or JS/TS source file."""
    symbols, _error_reason = _extract_exported_symbols_checked(rel_path, source)
    return symbols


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
    coverage: Optional[Mapping[str, Any]] = None,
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

    # Normalize coverage before scoring so partial evidence can never pass as verified-ready.
    if coverage is not None:
        coverage_payload = dict(coverage)
    else:
        cov_reasons: list[str] = []
        if "baseline_tag" in missing_sources:
            cov_reasons.append("no_baseline")
        coverage_payload = {
            "status": "partial" if cov_reasons else "complete",
            "reasons": cov_reasons,
            "is_shallow": False,
            "truncated": False,
            "unsupported_files": [],
            "unsupported_languages": [],
            "renamed_files_count": 0,
        }
    partial_reasons = [
        str(r).strip() for r in (coverage_payload.get("reasons") or ()) if str(r).strip()
    ]
    coverage_is_partial = str(coverage_payload.get("status") or "").strip().lower() == "partial"
    symbol_incomplete_reasons = [
        r for r in partial_reasons if r in ("symbol_parse_incomplete", "oversized_file")
    ]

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
        caveat_suffix = (
            f" Note: some files could not be parsed ({', '.join(symbol_incomplete_reasons)})."
            if symbol_incomplete_reasons
            else ""
        )
        checks.append(
            {
                "id": "breaking_symbols",
                "label": "Public API Compatibility",
                "status": "warn",
                "blocking": False,
                "detail": (
                    f"Detected {len(breaking_list)} removed or signature-changed public symbol(s); "
                    f"verify SemVer major bump and migration notes.{caveat_suffix}"
                ),
            }
        )
    elif symbol_incomplete_reasons:
        checks.append(
            {
                "id": "breaking_symbols",
                "label": "Public API Compatibility",
                "status": "unknown",
                "blocking": False,
                "detail": (
                    "Public API compatibility could not be verified completely "
                    f"({', '.join(symbol_incomplete_reasons)})."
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
    required_ids = set(_REQUIRED_EVIDENCE_SOURCES)
    for chk in checks:
        cid = str(chk.get("id") or "")
        is_req = cid in required_ids
        chk["required"] = is_req
        if str(chk.get("status") or "") == "unknown":
            chk["tier"] = "unavailable"
        elif is_req:
            chk["tier"] = "required"
        else:
            chk["tier"] = "advisory"

    window_mismatch = False
    if requested_window is not None and actual_window is not None and requested_window != actual_window:
        # An implicit "latest_tag..<head>" request matches any resolved "<tag>..<head>" window.
        latest_tag_resolved = False
        if requested_window.startswith("latest_tag..") and ".." in actual_window:
            req_head = requested_window.split("..", 1)[1]
            act_base, act_head = actual_window.split("..", 1)
            latest_tag_resolved = act_head == req_head and act_base != "history"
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
    if coverage_is_partial:
        cov_suffix = f" ({', '.join(partial_reasons)})" if partial_reasons else ""
        caution_reasons.append(f"partial coverage{cov_suffix}")
        score = min(score, 79)

    score = max(0, min(100, int(score)))

    live_checks_missing = all(
        src in missing_sources for src in ("head_ci", "critical_cves", "unreviewed_hotspots")
    )

    if hold_reasons or score < 50:
        verdict = "hold"
    elif "baseline_tag" in missing_sources or (live_checks_missing and not breaking_list):
        verdict = "insufficient_evidence"
    elif caution_reasons or score < 80:
        verdict = "caution"
    else:
        verdict = "ready"

    if window_mismatch:
        evidence_state = "stale"
    elif len(required_missing) == len(_REQUIRED_EVIDENCE_SOURCES):
        evidence_state = "unavailable"
    elif missing_sources or coverage_is_partial:
        evidence_state = "partial"
    else:
        evidence_state = "verified"

    verified_ready = (
        verdict == "ready"
        and not required_missing
        and not window_mismatch
        and not coverage_is_partial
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
    elif verdict == "insufficient_evidence":
        summary = "Release has insufficient evidence: " + "; ".join(
            caution_reasons or ["missing baseline or required evidence"]
        ) + "."
    elif verdict == "caution":
        summary = "Release requires caution: " + "; ".join(caution_reasons or ["readiness score below 80"]) + "."
    else:
        summary = "Release readiness checks passed with no blocking issues."

    return {
        "score": score,
        "status": verdict,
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
        "coverage": coverage_payload,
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


def _is_generated_source(path: str, source: Optional[str]) -> bool:
    norm = _normalize_path(path).lower()
    if norm.endswith(_GENERATED_SUFFIXES):
        return True
    if ".generated." in posixpath.basename(norm):
        return True
    padded = f"/{norm}/"
    if any(seg in padded for seg in _GENERATED_DIR_SEGMENTS):
        return True
    if source:
        head_chunk = source[:512]
        if _GENERATED_HEADER_RE.search(head_chunk):
            return True
    return False


def _resolve_commit_sha(repo_root: Path, ref: str, *, label: str) -> tuple[str, str]:
    clean_ref = _validate_ref(ref)
    proc = _run_git_bytes(
        repo_root,
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{clean_ref}^{{commit}}"],
        check=False,
    )
    sha = proc.stdout.decode("ascii", errors="replace").strip()
    if proc.returncode != 0 or not sha:
        raise ValueError(f"Could not resolve {label} {ref!r}.")
    return clean_ref, sha


def _parse_name_status_z_details(
    raw: bytes,
) -> tuple[list[str], dict[str, str], list[dict[str, str]], dict[str, str]]:
    """Parse `git diff --name-status -z -M` into paths, rename map, records, and status codes."""
    if not raw:
        return [], {}, [], {}
    tokens = [chunk.decode("utf-8", errors="replace") for chunk in raw.split(b"\x00")]
    changed_files: list[str] = []
    rename_map: dict[str, str] = {}
    renamed_files: list[dict[str, str]] = []
    status_map: dict[str, str] = {}
    idx = 0
    count = len(tokens)
    while idx < count:
        status = tokens[idx]
        if not status:
            idx += 1
            continue
        if status.startswith(("R", "C")) and idx + 2 < count:
            old_path = _normalize_path(tokens[idx + 1])
            new_path = _normalize_path(tokens[idx + 2])
            idx += 3
            if new_path:
                changed_files.append(new_path)
                status_map[new_path] = status[0]
            if status.startswith("R") and old_path and new_path:
                rename_map[new_path] = old_path
                renamed_files.append({"from": old_path, "to": new_path, "status": status})
        elif idx + 1 < count:
            path = _normalize_path(tokens[idx + 1])
            idx += 2
            if path:
                changed_files.append(path)
                status_map[path] = status[0]
        else:
            break
    return changed_files, rename_map, renamed_files, status_map


def _parse_name_status_z(raw: bytes) -> tuple[list[str], dict[str, str], list[dict[str, str]]]:
    """Parse `git diff --name-status -z -M` into paths, rename map, and rename records."""
    changed_files, rename_map, renamed_files, _status_map = _parse_name_status_z_details(raw)
    return changed_files, rename_map, renamed_files


def _expected_sha_mismatch(repo_root: Path, expected_sha: str, actual_sha: str) -> tuple[str, bool]:
    clean_expected = _validate_ref(expected_sha)
    if not actual_sha:
        return clean_expected, True
    if _HEX_PREFIX_RE.match(clean_expected):
        expected_lower = clean_expected.lower()
        actual_lower = actual_sha.lower()
        if len(expected_lower) == len(actual_lower):
            return clean_expected, expected_lower != actual_lower
        return clean_expected, not actual_lower.startswith(expected_lower)
    proc = _run_git_bytes(
        repo_root,
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{clean_expected}^{{commit}}"],
        check=False,
    )
    resolved = proc.stdout.decode("ascii", errors="replace").strip()
    if proc.returncode != 0 or not resolved:
        return clean_expected, True
    return clean_expected, resolved.lower() != actual_sha.lower()


def _expected_head_mismatch(repo_root: Path, expected_head_sha: str, actual_head_sha: str) -> tuple[str, bool]:
    return _expected_sha_mismatch(repo_root, expected_head_sha, actual_head_sha)


def run_local_release_check(
    repo_path: str | Path = ".",
    *,
    since_tag: Optional[str] = None,
    base: Optional[str] = None,
    head: str = "HEAD",
    expected_base_sha: Optional[str] = None,
    expected_head_sha: Optional[str] = None,
) -> dict[str, Any]:
    """Run offline pre-release readiness check on a local Git checkout."""
    if since_tag and base:
        raise ValueError("Cannot specify both 'since_tag' and 'base'.")

    base_dir = Path(repo_path).expanduser().resolve()
    root_proc = _run_git_bytes(base_dir, ["rev-parse", "--show-toplevel"])
    repo_root = Path(root_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()

    checkout_proc = _run_git_bytes(repo_root, ["rev-parse", "--verify", "HEAD^{commit}"])
    checkout_head_sha = checkout_proc.stdout.decode("ascii", errors="replace").strip()

    head_ref, head_sha = _resolve_commit_sha(repo_root, head or "HEAD", label="head ref")

    resolved_tag: Optional[str] = None
    base_ref: Optional[str] = None
    base_sha: Optional[str] = None
    explicit_base_ref = since_tag or base
    if explicit_base_ref:
        clean_base, base_sha = _resolve_commit_sha(
            repo_root,
            explicit_base_ref,
            label="tag or ref",
        )
        base_ref = clean_base
        if since_tag:
            resolved_tag = clean_base
    else:
        desc_proc = _run_git_bytes(
            repo_root,
            ["describe", "--tags", "--abbrev=0", head_sha],
            check=False,
        )
        if desc_proc.returncode == 0 and desc_proc.stdout.strip():
            auto_tag = desc_proc.stdout.decode("utf-8", errors="replace").strip()
            tag_proc = _run_git_bytes(
                repo_root,
                ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{auto_tag}^{{commit}}"],
                check=False,
            )
            if tag_proc.returncode == 0 and tag_proc.stdout.strip():
                resolved_tag = auto_tag
                base_ref = auto_tag
                base_sha = tag_proc.stdout.decode("ascii", errors="replace").strip()

    shallow_proc = _run_git_bytes(repo_root, ["rev-parse", "--is-shallow-repository"], check=False)
    is_shallow = shallow_proc.returncode == 0 and shallow_proc.stdout.decode("ascii", errors="replace").strip() == "true"

    coverage_reasons: list[str] = []
    if is_shallow:
        coverage_reasons.append("shallow_history")

    rev_range = f"{base_sha}..{head_sha}" if base_sha else head_sha
    log_proc = _run_git_bytes(
        repo_root,
        ["log", rev_range, "--format=%H%x1f%s%x1f%aI", "-n", str(_MAX_LOG_COMMITS + 1)],
        check=False,
    )
    commits_since_tag: list[dict[str, str]] = []
    truncated = False
    if log_proc.returncode != 0:
        if "git_log_failed" not in coverage_reasons:
            coverage_reasons.append("git_log_failed")
    elif log_proc.stdout:
        lines = log_proc.stdout.decode("utf-8", errors="replace").splitlines()
        if len(lines) > _MAX_LOG_COMMITS:
            truncated = True
            if "truncated_history" not in coverage_reasons:
                coverage_reasons.append("truncated_history")
            lines = lines[:_MAX_LOG_COMMITS]
        for line in lines:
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
    renamed_files: list[dict[str, str]] = []
    unsupported_files: list[str] = []
    unsupported_langs: set[str] = set()
    unverified_symbol_files: list[dict[str, str]] = []
    breaking_symbols: list[dict[str, Any]] = []
    if base_sha:
        # Use -M25% so heavily edited renames still pair instead of appearing as deleted exports.
        diff_proc = _run_git_bytes(
            repo_root,
            ["-c", "core.quotepath=false", "diff", "--name-status", "-z", "-M25%", base_sha, head_sha, "--"],
            check=False,
        )
        rename_map: dict[str, str] = {}
        status_map: dict[str, str] = {}
        if diff_proc.returncode != 0:
            if "git_diff_failed" not in coverage_reasons:
                coverage_reasons.append("git_diff_failed")
        elif diff_proc.stdout:
            changed_files, rename_map, renamed_files, status_map = _parse_name_status_z_details(
                diff_proc.stdout
            )
            if len(changed_files) > _MAX_DIFF_FILES:
                truncated = True
                if "truncated_diff" not in coverage_reasons:
                    coverage_reasons.append("truncated_diff")
                changed_files = changed_files[:_MAX_DIFF_FILES]

        symbol_paths = [
            p for p in changed_files if posixpath.splitext(p)[1].lower() in _SYMBOL_EXTS
        ]
        for path in changed_files:
            ext = posixpath.splitext(path)[1].lower()
            if ext in _UNSUPPORTED_CODE_EXTS:
                unsupported_files.append(path)
                unsupported_langs.add(ext.lstrip("."))
        if unsupported_files and "unsupported_language" not in coverage_reasons:
            coverage_reasons.append("unsupported_language")

        if symbol_paths:
            base_query_paths = sorted({rename_map.get(path, path) for path in symbol_paths})
            base_blobs = _read_blobs_for_paths(repo_root, base_sha, base_query_paths)
            head_blobs = _read_blobs_for_paths(repo_root, head_sha, symbol_paths)
            base_syms: dict[str, list[dict[str, str]]] = {}
            head_syms: dict[str, list[dict[str, str]]] = {}
            for path in symbol_paths:
                file_status = status_map.get(path, "M")
                old_path = rename_map.get(path, path)
                base_src = base_blobs.get(old_path)
                head_src = head_blobs.get(path)
                # Avoid false breaking claims on generated bundles or codegen artifacts.
                if _is_generated_source(old_path, base_src) or _is_generated_source(path, head_src):
                    continue
                # A missing blob on a non-deleted path means it was skipped (e.g. >512 KB).
                if file_status != "D" and head_src is None:
                    if "oversized_file" not in coverage_reasons:
                        coverage_reasons.append("oversized_file")
                    unverified_symbol_files.append(
                        {"file": path, "reason": "oversized_file", "side": "head", "status": "unavailable"}
                    )
                    continue
                if file_status != "A" and base_src is None:
                    if "oversized_file" not in coverage_reasons:
                        coverage_reasons.append("oversized_file")
                    unverified_symbol_files.append(
                        {"file": old_path, "reason": "oversized_file", "side": "base", "status": "unavailable"}
                    )
                    continue
                base_err: Optional[str] = None
                head_err: Optional[str] = None
                b_syms: list[dict[str, str]] = []
                h_syms: list[dict[str, str]] = []
                if base_src is not None:
                    b_syms, base_err = _extract_exported_symbols_checked(old_path, base_src)
                if head_src is not None:
                    h_syms, head_err = _extract_exported_symbols_checked(path, head_src)
                if base_err is not None:
                    if base_err not in coverage_reasons:
                        coverage_reasons.append(base_err)
                    unverified_symbol_files.append(
                        {"file": old_path, "reason": base_err, "side": "base", "status": "unavailable"}
                    )
                    continue
                if head_err is not None:
                    if head_err not in coverage_reasons:
                        coverage_reasons.append(head_err)
                    unverified_symbol_files.append(
                        {"file": path, "reason": head_err, "side": "head", "status": "unavailable"}
                    )
                    continue
                if base_src is not None:
                    base_syms[path] = b_syms
                if head_src is not None:
                    head_syms[path] = h_syms
            breaking_symbols = diff_exported_symbols(base_syms, head_syms)
            for finding in breaking_symbols:
                prev = rename_map.get(str(finding.get("file") or ""))
                if prev:
                    finding["previous_file"] = prev
    else:
        coverage_reasons.append("no_baseline")

    # Identify changed files that overlap repository churn hotspots.
    touched_hotspots: list[dict[str, Any]] = []
    try:
        from .local_git import analyze_local_repo

        local_report = analyze_local_repo(
            repo_root, days=90, include_diff_maintainability=False
        )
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

    if explicit_base_ref:
        requested_window = f"{base_ref}..{head_ref}"
        actual_window = f"{base_ref}..{head_ref}"
    elif base_ref:
        requested_window = f"latest_tag..{head_ref}"
        actual_window = f"{base_ref}..{head_ref}"
    else:
        requested_window = f"history..{head_ref}"
        actual_window = f"history..{head_ref}"

    coverage_payload: dict[str, Any] = {
        "status": "partial" if coverage_reasons else "complete",
        "reasons": coverage_reasons,
        "is_shallow": is_shallow,
        "truncated": truncated,
        "unsupported_files": unsupported_files[:50],
        "unsupported_languages": sorted(unsupported_langs),
        "renamed_files_count": len(renamed_files),
        "unverified_symbol_files": unverified_symbol_files[:50],
    }

    # Offline pure-Git execution cannot observe live CI, CVE feeds, or PR reviews;
    # pass None for unmeasured checks so missing evidence can never look verified-ready.
    result = evaluate_release_readiness(
        head_ci_status="unknown",
        open_critical_cves=None,
        unreviewed_hotspot_prs=None,
        breaking_symbols=breaking_symbols,
        breaking_symbols_checked=bool(base_sha) and ("git_diff_failed" not in coverage_reasons),
        commits_since_tag=commits_since_tag,
        requested_window=requested_window,
        actual_window=actual_window,
        extra_missing_sources=extra_missing,
        source="local_git",
        coverage=coverage_payload,
    )

    outdated_details: list[str] = []
    if expected_base_sha:
        clean_expected_base, base_is_outdated = _expected_sha_mismatch(
            repo_root, expected_base_sha, base_sha or ""
        )
        result["expected_base_sha"] = clean_expected_base
        if not base_sha:
            outdated_details.append(
                f"Base ref is missing; expected revision {clean_expected_base[:12]}."
            )
        elif base_is_outdated:
            outdated_details.append(
                f"Resolved base {base_sha[:12]} differs from expected revision {clean_expected_base[:12]}."
            )
    if expected_head_sha:
        clean_expected_head, head_is_outdated = _expected_sha_mismatch(
            repo_root, expected_head_sha, head_sha
        )
        result["expected_head_sha"] = clean_expected_head
        if head_is_outdated:
            outdated_details.append(
                f"Resolved head {head_sha[:12]} differs from expected revision {clean_expected_head[:12]}."
            )
    if outdated_details:
        detail_msg = " ".join(outdated_details)
        result["status"] = "outdated"
        result["verdict"] = "outdated"
        result["outdated"] = True
        result["evidence"]["state"] = "stale"
        result["evidence"]["verified_ready"] = False
        result["evidence"]["outdated"] = True
        result["checks"].insert(
            0,
            {
                "id": "candidate_revision",
                "label": "Candidate Revision",
                "status": "fail",
                "blocking": True,
                "required": True,
                "tier": "required",
                "detail": detail_msg,
            },
        )
        result["summary"] = f"Release check is outdated: {detail_msg}"
        result["release_notes_markdown"] = _render_release_notes_markdown(
            score=result["score"],
            verdict="outdated",
            breaking_symbols=result["breaking_symbols"],
            commits_since_tag=commits_since_tag,
            checks=result["checks"],
        )

    result["since_tag"] = resolved_tag
    result["base_ref"] = base_ref
    result["base_sha"] = base_sha
    result["head_ref"] = head_ref
    result["head_sha"] = head_sha
    result["checkout_head_sha"] = checkout_head_sha
    result["changed_files_count"] = len(changed_files)
    result["renamed_files"] = renamed_files[:50]
    result["unsupported_files"] = unsupported_files[:50]
    result["commits_since_tag"] = commits_since_tag
    result["touched_hotspots"] = touched_hotspots[:10]
    return result


__all__ = [
    "diff_exported_symbols",
    "evaluate_release_readiness",
    "extract_exported_symbols",
    "run_local_release_check",
]
