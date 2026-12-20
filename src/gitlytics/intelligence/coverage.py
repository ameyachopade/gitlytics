# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Compact client-side coverage parser, uncovered hotspot ranking, and OIDC upload.

Parses LCOV (`lcov.info`) and Cobertura XML (`coverage.xml`) strictly with the
Python standard library into compact <= 50 KB summaries without storing
line-by-line data or allowing XML entity expansion.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

MAX_COVERAGE_PAYLOAD_BYTES = 51_200
_MAX_INPUT_FILE_BYTES = 50 * 1024 * 1024  # 50 MiB safety ceiling for local parse
_XML_UNSAFE_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")


def _normalize_coverage_path(raw_path: str, repo_root: Optional[Path] = None) -> str:
    """Normalize a coverage file path to a clean repository-relative POSIX path."""
    text = (raw_path or "").strip()
    if not text:
        return ""
    if repo_root is not None:
        try:
            root_resolved = repo_root.resolve()
            candidate = Path(text)
            if candidate.is_absolute():
                try:
                    rel = candidate.resolve().relative_to(root_resolved)
                    text = rel.as_posix()
                except ValueError:
                    # Handle case-insensitive or mixed-separator Windows/POSIX prefixes.
                    root_posix = root_resolved.as_posix().rstrip("/")
                    cand_posix = text.replace("\\", "/")
                    if cand_posix.lower().startswith(root_posix.lower() + "/"):
                        text = cand_posix[len(root_posix) + 1 :]
        except OSError:
            pass

    posix_text = text.replace("\\", "/")
    # Strip Windows drive letters if path stayed absolute outside repo_root.
    if len(posix_text) >= 2 and posix_text[1] == ":" and posix_text[0].isalpha():
        posix_text = posix_text[2:]
    while posix_text.startswith("./"):
        posix_text = posix_text[2:]
    posix_text = posix_text.lstrip("/")
    if not posix_text:
        return ""
    normalized = posixpath.normpath(posix_text)
    if normalized in (".", "..") or normalized.startswith("../"):
        return ""
    return normalized


def _parse_lcov(text: str, *, repo_root: Optional[Path] = None) -> dict[str, tuple[int, int]]:
    """Parse LCOV text into {rel_posix_path: (lines_hit, lines_found)}."""
    # Track per-file line-hit maps when DA records exist so multi-suite LCOV merges cleanly.
    da_by_file: dict[str, dict[int, int]] = {}
    summary_by_file: dict[str, tuple[int, int]] = {}

    current_file = ""
    record_lh: Optional[int] = None
    record_lf: Optional[int] = None
    record_da: dict[int, int] = {}
    saw_lcov_marker = False

    def _flush() -> None:
        nonlocal current_file, record_lh, record_lf, record_da
        if not current_file:
            record_lh = None
            record_lf = None
            record_da = {}
            return
        if record_da:
            existing = da_by_file.setdefault(current_file, {})
            for lineno, hits in record_da.items():
                existing[lineno] = max(existing.get(lineno, 0), hits)
        elif record_lf is not None and record_lh is not None:
            prev_hit, prev_found = summary_by_file.get(current_file, (0, 0))
            hit_val = max(0, min(record_lh, record_lf))
            found_val = max(0, record_lf)
            summary_by_file[current_file] = (
                max(prev_hit, hit_val),
                max(prev_found, found_val),
            )
        current_file = ""
        record_lh = None
        record_lf = None
        record_da = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("SF:"):
            saw_lcov_marker = True
            if current_file:
                _flush()
            current_file = _normalize_coverage_path(line[3:], repo_root=repo_root)
        elif line.startswith("DA:"):
            saw_lcov_marker = True
            parts = line[3:].split(",")
            if len(parts) >= 2:
                try:
                    lineno = int(parts[0].strip())
                    hits = int(parts[1].strip())
                except ValueError:
                    continue
                record_da[lineno] = max(record_da.get(lineno, 0), max(0, hits))
        elif line.startswith("LH:"):
            saw_lcov_marker = True
            try:
                record_lh = max(0, int(line[3:].strip()))
            except ValueError:
                pass
        elif line.startswith("LF:"):
            saw_lcov_marker = True
            try:
                record_lf = max(0, int(line[3:].strip()))
            except ValueError:
                pass
        elif line == "end_of_record":
            saw_lcov_marker = True
            _flush()

    if current_file:
        _flush()

    if not saw_lcov_marker:
        raise ValueError("Unrecognized LCOV coverage format.")

    merged: dict[str, tuple[int, int]] = dict(summary_by_file)
    for rel_path, line_hits in da_by_file.items():
        found = len(line_hits)
        hit = sum(1 for count in line_hits.values() if count > 0)
        merged[rel_path] = (hit, found)
    return merged


def _strip_xml_ns(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_cobertura(
    text: str, *, repo_root: Optional[Path] = None
) -> dict[str, tuple[int, int]]:
    """Parse Cobertura XML safely without DOCTYPE/ENTITY expansion."""
    if _XML_UNSAFE_DECL_RE.search(text):
        raise ValueError("XML DOCTYPE/ENTITY declarations are not permitted in coverage reports.")

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed Cobertura XML coverage report: {exc}") from exc

    if _strip_xml_ns(root.tag).lower() != "coverage":
        raise ValueError("Invalid Cobertura XML: root element must be <coverage>.")

    da_by_file: dict[str, dict[int, int]] = {}
    fallback_by_file: dict[str, tuple[int, int]] = {}

    # Single-pass iterative traversal prevents O(N^2) work on nested <class> tags.
    max_depth = 64
    stack: list[tuple[ET.Element, Optional[str], int]] = [(root, None, 0)]
    while stack:
        elem, current_file, depth = stack.pop()
        if depth > max_depth:
            raise ValueError("Cobertura XML exceeds maximum allowed element nesting depth.")

        tag = _strip_xml_ns(elem.tag).lower()
        next_file = current_file
        if tag == "class":
            raw_filename = elem.attrib.get("filename") or ""
            rel_path = _normalize_coverage_path(raw_filename, repo_root=repo_root)
            if rel_path:
                next_file = rel_path
                valid_raw = elem.attrib.get("lines-valid")
                covered_raw = elem.attrib.get("lines-covered")
                if valid_raw is not None and covered_raw is not None:
                    try:
                        found = max(0, int(valid_raw))
                        hit = max(0, min(found, int(covered_raw)))
                    except ValueError:
                        found = -1
                        hit = -1
                    if found >= 0:
                        prev_hit, prev_found = fallback_by_file.get(rel_path, (0, 0))
                        fallback_by_file[rel_path] = (max(prev_hit, hit), max(prev_found, found))
        elif tag == "line" and current_file:
            num_raw = elem.attrib.get("number")
            hits_raw = elem.attrib.get("hits")
            if num_raw is not None and hits_raw is not None:
                try:
                    lineno = int(num_raw)
                    hits = int(float(hits_raw))
                except ValueError:
                    lineno = -1
                    hits = -1
                if lineno >= 0:
                    existing = da_by_file.setdefault(current_file, {})
                    existing[lineno] = max(existing.get(lineno, 0), max(0, hits))

        children = list(elem)
        for child in reversed(children):
            stack.append((child, next_file, depth + 1))

    merged: dict[str, tuple[int, int]] = dict(fallback_by_file)
    for rel_path, line_hits in da_by_file.items():
        found = len(line_hits)
        hit = sum(1 for count in line_hits.values() if count > 0)
        merged[rel_path] = (hit, found)
    return merged


def _serialized_size_bytes(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _prune_files_to_budget(
    base_payload: dict[str, Any],
    files_map: Mapping[str, dict[str, Any]],
    max_bytes: int,
) -> dict[str, Any]:
    """Deterministically prune lowest-impact files so JSON stays <= max_bytes."""
    ordered_keys = sorted(files_map.keys())
    candidate = {**base_payload, "files": {k: files_map[k] for k in ordered_keys}}
    if _serialized_size_bytes(candidate) <= max_bytes:
        return candidate

    # Prioritize keeping files with the most uncovered lines, then largest found lines.
    ranked_keep = sorted(
        files_map.keys(),
        key=lambda path: (
            -(int(files_map[path]["found"]) - int(files_map[path]["hit"])),
            -int(files_map[path]["found"]),
            path.casefold(),
        ),
    )

    lo = 0
    hi = len(ranked_keep)
    best_count = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        kept_keys = sorted(ranked_keep[:mid])
        probe = {
            **base_payload,
            "files": {k: files_map[k] for k in kept_keys},
            "pruned_file_count": len(ranked_keep) - mid,
        }
        if _serialized_size_bytes(probe) <= max_bytes:
            best_count = mid
            lo = mid + 1
        else:
            hi = mid - 1

    kept_keys = sorted(ranked_keep[:best_count])
    pruned_count = len(ranked_keep) - best_count
    result = {
        **base_payload,
        "files": {k: files_map[k] for k in kept_keys},
        "pruned_file_count": pruned_count,
    }
    return result


def parse_coverage_summary(
    path: Path | str,
    *,
    repo_root: Optional[Path] = None,
    max_bytes: int = MAX_COVERAGE_PAYLOAD_BYTES,
) -> dict[str, Any]:
    """Parse LCOV or Cobertura coverage file into a compact <= 50 KB summary dict."""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Coverage file not found: {target}")
    if target.stat().st_size > _MAX_INPUT_FILE_BYTES:
        raise ValueError("Coverage file exceeds maximum supported parse size.")

    raw_text = target.read_text(encoding="utf-8", errors="replace")
    stripped = raw_text.lstrip()
    if not stripped:
        raise ValueError("Coverage file is empty.")

    suffix = target.suffix.lower()
    is_xml = suffix == ".xml" or stripped.startswith("<")
    if is_xml:
        fmt = "cobertura"
        parsed = _parse_cobertura(raw_text, repo_root=repo_root)
    else:
        fmt = "lcov"
        parsed = _parse_lcov(raw_text, repo_root=repo_root)

    total_hit = 0
    total_found = 0
    files_map: dict[str, dict[str, Any]] = {}

    for rel_path in sorted(parsed.keys()):
        hit, found = parsed[rel_path]
        safe_found = max(0, int(found))
        safe_hit = max(0, min(safe_found, int(hit)))
        total_hit += safe_hit
        total_found += safe_found
        rate_pct = round((safe_hit / safe_found) * 100.0, 2) if safe_found > 0 else 0.0
        files_map[rel_path] = {
            "hit": safe_hit,
            "found": safe_found,
            "line_rate_pct": rate_pct,
        }

    overall_rate = round((total_hit / total_found) * 100.0, 2) if total_found > 0 else 0.0
    base_payload: dict[str, Any] = {
        "format": fmt,
        "line_rate_pct": overall_rate,
        "total_lines_hit": total_hit,
        "total_lines_found": total_found,
    }
    return _prune_files_to_budget(base_payload, files_map, max(1024, int(max_bytes)))


def _extract_line_rate(entry: Mapping[str, Any]) -> tuple[float, int, int]:
    found = int(entry.get("found") or 0)
    hit = int(entry.get("hit") or 0)
    if found > 0:
        safe_hit = max(0, min(found, hit))
        return safe_hit / float(found), safe_hit, found
    raw_pct = entry.get("line_rate_pct")
    if raw_pct is not None:
        try:
            rate = max(0.0, min(1.0, float(raw_pct) / 100.0))
            return rate, 0, 0
        except (TypeError, ValueError):
            pass
    raw_rate = entry.get("line_rate")
    if raw_rate is not None:
        try:
            val = float(raw_rate)
            rate = max(0.0, min(1.0, val / 100.0 if val > 1.0 else val))
            return rate, 0, 0
        except (TypeError, ValueError):
            pass
    return 0.0, 0, 0


def compute_uncovered_hotspots(
    coverage_files: Mapping[str, Mapping[str, Any]],
    hotspots: Sequence[Mapping[str, Any]],
    ast_by_file: Optional[Mapping[str, Mapping[str, Any]]] = None,
    *,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Rank high-churn, high-fan-in files with low line coverage.

    Formula: ``uncovered_risk = hotspot_score * (1 + incoming_importers) * (1 - line_rate)``.
    """
    safe_limit = max(0, int(limit))
    if safe_limit == 0 or not coverage_files or not hotspots:
        return []

    norm_cov: dict[str, Mapping[str, Any]] = {}
    for raw_path, entry in coverage_files.items():
        if isinstance(entry, Mapping):
            norm = _normalize_coverage_path(str(raw_path))
            if norm:
                norm_cov[norm] = entry

    norm_ast: dict[str, Mapping[str, Any]] = {}
    if isinstance(ast_by_file, Mapping):
        for raw_path, entry in ast_by_file.items():
            if isinstance(entry, Mapping):
                norm = _normalize_coverage_path(str(raw_path))
                if norm:
                    norm_ast[norm] = entry

    ranked: list[dict[str, Any]] = []
    seen_files: set[str] = set()

    for hs in hotspots:
        if not isinstance(hs, Mapping):
            continue
        norm_path = _normalize_coverage_path(str(hs.get("file") or hs.get("path") or ""))
        if not norm_path or norm_path in seen_files:
            continue
        cov_entry = norm_cov.get(norm_path)
        if cov_entry is None:
            continue
        seen_files.add(norm_path)

        raw_score = hs.get("hotspot_score")
        if raw_score is None:
            raw_score = hs.get("score")
        if raw_score is None:
            raw_score = hs.get("touches")
        if raw_score is None:
            raw_score = hs.get("churn")
        try:
            hotspot_score = max(0.0, float(raw_score or 0.0))
        except (TypeError, ValueError):
            hotspot_score = 0.0
        if hotspot_score <= 0.0:
            continue

        ast_entry = norm_ast.get(norm_path) or {}
        try:
            incoming_importers = max(0, int(ast_entry.get("incoming_importers") or 0))
        except (TypeError, ValueError):
            incoming_importers = 0

        line_rate, lines_hit, lines_found = _extract_line_rate(cov_entry)
        uncovered_risk = hotspot_score * (1.0 + float(incoming_importers)) * (1.0 - line_rate)
        if uncovered_risk <= 0.0:
            continue

        ranked.append(
            {
                "file": norm_path,
                "hotspot_score": round(hotspot_score, 2),
                "incoming_importers": incoming_importers,
                "line_rate_pct": round(line_rate * 100.0, 2),
                "lines_hit": lines_hit,
                "lines_found": lines_found,
                "uncovered_lines": max(0, lines_found - lines_hit),
                "uncovered_risk": round(uncovered_risk, 4),
            }
        )

    ranked.sort(
        key=lambda item: (
            -item["uncovered_risk"],
            item["line_rate_pct"],
            item["file"].casefold(),
        )
    )
    return ranked[:safe_limit]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects so Bearer/OIDC tokens are never forwarded cross-origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({msg})", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def request_github_oidc_token(
    *,
    audience: str = "https://api.gitlytics.dev",
    timeout: float = 10.0,
) -> Optional[str]:
    """Request a short-lived GitHub Actions OIDC JWT using stdlib urllib.

    Returns None when OIDC env vars are absent (such as local runs or workflows
    without `permissions: id-token: write`). Never logs or exposes tokens.
    """
    req_url = (os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL") or "").strip()
    req_token = (os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN") or "").strip()
    if not req_url or not req_token or not req_url.startswith("https://"):
        return None

    sep = "&" if "?" in req_url else "?"
    full_url = f"{req_url}{sep}audience={urllib.parse.quote(audience.strip(), safe='')}"
    request = urllib.request.Request(
        full_url,
        headers={
            "Authorization": f"Bearer {req_token}",
            "Accept": "application/json",
            "User-Agent": "gitlytics-coverage-uploader",
        },
        method="GET",
    )
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return None
    token_val = payload.get("value") if isinstance(payload, dict) else None
    return str(token_val).strip() if isinstance(token_val, str) and token_val.strip() else None


def upload_coverage_summary(
    summary: Mapping[str, Any],
    *,
    repo: str,
    bearer_token: str,
    sha: Optional[str] = None,
    api_url: str = "https://api.gitlytics.dev",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """POST a compact coverage summary to Gitlytics using Bearer auth (OIDC or API key)."""
    clean_repo = (repo or "").strip().strip("/")
    if not _REPO_SLUG_RE.match(clean_repo):
        raise ValueError(f"Invalid repository slug {repo!r}: expected 'owner/repo'.")
    clean_api = (api_url or "https://api.gitlytics.dev").strip().rstrip("/")
    parsed_api = urllib.parse.urlparse(clean_api)
    if parsed_api.scheme == "https":
        if not parsed_api.netloc:
            raise ValueError("api_url must include a valid hostname.")
    elif parsed_api.scheme == "http":
        if (parsed_api.hostname or "").lower() not in _LOOPBACK_HOSTS:
            raise ValueError("Cleartext http:// api_url is only allowed for loopback hosts.")
    else:
        raise ValueError("api_url must use https:// (or http:// on loopback).")
    clean_token = (bearer_token or "").strip()
    if not clean_token:
        raise ValueError("Bearer token is required for coverage upload.")

    base_meta = {
        "format": summary.get("format", "lcov"),
        "line_rate_pct": summary.get("line_rate_pct", 0.0),
        "total_lines_hit": summary.get("total_lines_hit", 0),
        "total_lines_found": summary.get("total_lines_found", 0),
    }
    if sha and sha.strip():
        base_meta["head_sha"] = sha.strip()
    if "pruned_file_count" in summary:
        base_meta["pruned_file_count"] = summary["pruned_file_count"]

    raw_files = summary.get("files") if isinstance(summary.get("files"), Mapping) else {}
    bounded = _prune_files_to_budget(base_meta, raw_files, MAX_COVERAGE_PAYLOAD_BYTES)
    body = json.dumps(bounded, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_COVERAGE_PAYLOAD_BYTES:
        raise ValueError("Coverage payload exceeds 50 KB limit after pruning.")

    owner, repo_name = clean_repo.split("/", 1)
    url = f"{clean_api}/api/repos/{owner}/{repo_name}/coverage"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {clean_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gitlytics-coverage-uploader",
        },
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            return {
                "status": "uploaded",
                "http_status": getattr(resp, "status", 200),
                "bytes_sent": len(body),
                "response": parsed,
            }
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Coverage upload failed with HTTP {exc.code}."
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        detail = getattr(exc, "reason", None) or str(exc)
        raise RuntimeError(f"Coverage upload network error: {detail}") from None


__all__ = [
    "MAX_COVERAGE_PAYLOAD_BYTES",
    "compute_uncovered_hotspots",
    "parse_coverage_summary",
    "request_github_oidc_token",
    "upload_coverage_summary",
]
