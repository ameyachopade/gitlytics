# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Pure-Git local test-impact mapping and test-deletion/shrink guardrail."""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gitlytics.intelligence._git_runner import (
    normalize_repo_path,
    run_git_bytes,
    run_git_text,
    validate_repo_relative_path,
)

_MAX_TEST_FILES_SCANNED = 300
_MAX_TEST_FILE_BYTES = 128 * 1024
_MAX_HISTORY_COMMITS = 500
_SHRINK_MIN_DELETED_LINES = 10
_COMMIT_MARKER = "__GITLYTICS_COMMIT__"

_TEST_DIR_SEGMENTS = frozenset({"tests", "test", "__tests__", "spec"})
_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_JS_TEST_RE = re.compile(r"\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$", re.IGNORECASE)

_PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.{0,3}[A-Za-z0-9_.]*)\s+import\s+([^\n#]+)", re.MULTILINE)
_PY_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.,\s]+)", re.MULTILINE)
_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[^'"]+\s+from\s+)?|require\s*\(\s*|import\s*\(\s*)['"]([^'"]+)['"]"""
)
_GO_IMPORT_STR_RE = re.compile(r'"([^"]+)"')
_DELETE_MODE_RE = re.compile(r"^delete mode \d+\s+(.+)$")


def is_test_file(rel_path: str) -> bool:
    """Return True when a repository-relative path follows common test conventions."""
    norm = normalize_repo_path(rel_path).lower()
    if not norm:
        return False
    parts = norm.split("/")
    name = parts[-1]
    if any(seg in _TEST_DIR_SEGMENTS for seg in parts[:-1]):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith(("_test.py", "_test.go", "_test.rs")):
        return True
    if _JS_TEST_RE.search(name):
        return True
    return False


def _validate_target_path(raw: str) -> str:
    if not isinstance(raw, str) or raw.strip().startswith("-"):
        raise ValueError(f"Invalid repository path: {raw!r}.")
    return validate_repo_relative_path(raw)


def _resolve_git_toplevel(repo_path: str | Path) -> Path:
    raw = str(repo_path)
    if not raw or "\x00" in raw or raw.strip().startswith("-"):
        raise ValueError(f"Invalid repository path: {repo_path!r}.")
    candidate = Path(raw)
    if not candidate.exists() or not candidate.is_dir():
        raise ValueError(f"Repository path does not exist or is not a directory: {repo_path!r}.")
    out = run_git_text(candidate, ["rev-parse", "--show-toplevel"]).strip()
    if not out:
        raise ValueError(f"Could not resolve Git root for: {repo_path!r}.")
    return Path(out).resolve()


def _read_safe_test_file(repo_root: Path, rel_path: str) -> str | None:
    target = repo_root / rel_path
    try:
        if target.is_symlink() or not target.is_file():
            return None
        resolved = target.resolve()
        if not resolved.is_relative_to(repo_root):
            return None
        if resolved.stat().st_size > _MAX_TEST_FILE_BYTES:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _list_tracked_files(repo_root: Path) -> list[str]:
    proc = run_git_bytes(repo_root, ["ls-files", "-z"], check=False)
    if proc.returncode != 0 or not proc.stdout:
        return []
    seen: set[str] = set()
    files: list[str] = []
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk:
            continue
        norm = normalize_repo_path(chunk.decode("utf-8", errors="replace"))
        if norm and norm not in seen:
            seen.add(norm)
            files.append(norm)
    return sorted(files)


def _list_staged_files(repo_root: Path) -> list[str]:
    proc = run_git_bytes(
        repo_root,
        ["diff", "--cached", "--name-only", "-z", "--"],
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    out: list[str] = []
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk:
            continue
        norm = normalize_repo_path(chunk.decode("utf-8", errors="replace"))
        if norm:
            out.append(norm)
    return out


def _python_module_candidates(target: str) -> set[str]:
    if not target.endswith(".py"):
        return set()
    no_ext = target[:-3]
    if no_ext.endswith("/__init__"):
        no_ext = no_ext[: -len("/__init__")]
    dotted = no_ext.replace("/", ".")
    cands = {dotted}
    if dotted.startswith("src."):
        cands.add(dotted[4:])
    parts = dotted.split(".")
    if len(parts) >= 2:
        cands.add(".".join(parts[-2:]))
    return {c for c in cands if c}


def _match_direct_import(test_path: str, test_text: str, target: str) -> bool:
    t_lower = test_path.lower()
    tgt_lower = target.lower()

    if t_lower.endswith(".py") and tgt_lower.endswith(".py"):
        cands = _python_module_candidates(target)
        tgt_stem = posixpath.basename(target)[:-3]
        for m in _PY_FROM_IMPORT_RE.finditer(test_text):
            mod = m.group(1).strip()
            imported = m.group(2)
            stripped_mod = mod.lstrip(".")
            if stripped_mod in cands:
                return True
            if stripped_mod and any(c == stripped_mod or c.endswith("." + stripped_mod) for c in cands):
                return True
            if not stripped_mod and re.search(rf"\b{re.escape(tgt_stem)}\b", imported):
                return True
            if stripped_mod and any(
                c == f"{stripped_mod}.{tok.strip().split(' as ')[0].strip()}"
                for tok in imported.split(",")
                for c in cands
            ):
                return True
        for m in _PY_IMPORT_RE.finditer(test_text):
            for entry in m.group(1).split(","):
                mod = entry.strip().split(" as ", 1)[0].strip()
                if mod in cands:
                    return True
        return False

    if t_lower.endswith(_JS_EXTS) and tgt_lower.endswith(_JS_EXTS):
        test_dir = posixpath.dirname(test_path)
        tgt_no_ext = target.rsplit(".", 1)[0]
        if tgt_no_ext.endswith("/index"):
            tgt_no_ext_dir = tgt_no_ext[: -len("/index")]
        else:
            tgt_no_ext_dir = ""
        for m in _JS_IMPORT_RE.finditer(test_text):
            spec = m.group(1).strip()
            if spec.startswith("."):
                joined = posixpath.normpath(posixpath.join(test_dir, spec))
                joined_no_ext = joined.rsplit(".", 1)[0] if joined.lower().endswith(_JS_EXTS) else joined
                if joined == target or joined_no_ext == tgt_no_ext or (tgt_no_ext_dir and joined_no_ext == tgt_no_ext_dir):
                    return True
            elif spec.endswith(tgt_no_ext) or (tgt_no_ext_dir and spec.endswith(tgt_no_ext_dir)):
                return True
        return False

    if t_lower.endswith("_test.go") and tgt_lower.endswith(".go") and not is_test_file(target):
        if posixpath.dirname(test_path) == posixpath.dirname(target):
            return True
        tgt_dir = posixpath.dirname(target)
        if tgt_dir:
            for m in _GO_IMPORT_STR_RE.finditer(test_text):
                imp = m.group(1).strip()
                if imp == tgt_dir or imp.endswith("/" + tgt_dir):
                    return True
    return False


def _match_naming(test_path: str, target: str) -> bool:
    t_name = posixpath.basename(test_path).lower()
    tgt_name = posixpath.basename(target).lower()
    if "." not in tgt_name:
        return False
    stem, ext = tgt_name.rsplit(".", 1)
    if not stem:
        return False
    if ext == "py":
        return t_name in (f"test_{stem}.py", f"{stem}_test.py")
    if f".{ext}" in _JS_EXTS:
        return any(t_name in (f"{stem}.test{je}", f"{stem}.spec{je}") for je in _JS_EXTS)
    if ext == "go":
        return t_name == f"{stem}_test.go" and posixpath.dirname(test_path) == posixpath.dirname(target)
    if ext == "rs":
        return t_name == f"{stem}_test.rs"
    return False


def _compute_cochange(
    repo_root: Path,
    non_test_targets: set[str],
    days: int,
) -> tuple[Counter[str], dict[tuple[str, str], int]]:
    target_touches: Counter[str] = Counter()
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    if not non_test_targets:
        return target_touches, pair_counts

    raw = run_git_text(
        repo_root,
        [
            "log",
            f"--since={days}.days",
            "--name-only",
            f"--pretty=format:{_COMMIT_MARKER}",
            f"-n",
            str(_MAX_HISTORY_COMMITS),
        ],
        check=False,
    )
    if not raw:
        return target_touches, pair_counts

    current_files: set[str] = set()

    def _flush() -> None:
        if not current_files:
            return
        hit_targets = current_files & non_test_targets
        if not hit_targets:
            current_files.clear()
            return
        hit_tests = {f for f in current_files if is_test_file(f)}
        for tgt in hit_targets:
            target_touches[tgt] += 1
            for tst in hit_tests:
                if tst != tgt:
                    pair_counts[(tgt, tst)] += 1
        current_files.clear()

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s == _COMMIT_MARKER:
            _flush()
        else:
            norm = normalize_repo_path(s)
            if norm:
                current_files.add(norm)
    _flush()
    return target_touches, pair_counts


def _inspect_test_deletion_guard(repo_root: Path, *, staged: bool) -> dict[str, Any]:
    args = ["diff", "--numstat", "--summary", "--"]
    if staged:
        args.insert(1, "--cached")
    raw = run_git_text(repo_root, args, check=False)

    deleted_tests: set[str] = set()
    numstat_rows: list[tuple[int, int, str]] = []
    for line in raw.splitlines():
        del_match = _DELETE_MODE_RE.match(line.strip())
        if del_match:
            dpath = normalize_repo_path(del_match.group(1).strip())
            if dpath and is_test_file(dpath):
                deleted_tests.add(dpath)
            continue
        parts = line.split("\t")
        if len(parts) == 3:
            add_s, del_s, path_s = parts
            if add_s == "-" or del_s == "-":
                continue
            norm = normalize_repo_path(path_s)
            if not norm or not is_test_file(norm):
                continue
            try:
                added = int(add_s)
                deleted = int(del_s)
            except ValueError:
                continue
            numstat_rows.append((added, deleted, norm))

    shrunk_tests: list[dict[str, Any]] = []
    for added, deleted, norm in numstat_rows:
        if norm in deleted_tests:
            continue
        if deleted >= _SHRINK_MIN_DELETED_LINES and deleted > added:
            shrunk_tests.append(
                {
                    "path": norm,
                    "added": added,
                    "deleted": deleted,
                    "net_delta": added - deleted,
                }
            )

    sorted_deleted = sorted(deleted_tests)
    sorted_shrunk = sorted(shrunk_tests, key=lambda x: x["path"])
    triggered = bool(sorted_deleted or sorted_shrunk)
    warning: str | None = None
    if triggered:
        notes: list[str] = []
        if sorted_deleted:
            notes.append(f"{len(sorted_deleted)} deleted test file(s)")
        if sorted_shrunk:
            notes.append(f"{len(sorted_shrunk)} shrunk test file(s)")
        warning = "Test suite reduction detected: " + " and ".join(notes) + "."

    return {
        "triggered": triggered,
        "deleted_tests": sorted_deleted,
        "shrunk_tests": sorted_shrunk,
        "warning": warning,
    }


def _build_suggested_commands(impacted_paths: Sequence[str]) -> list[str]:
    py_tests = [p for p in impacted_paths if p.lower().endswith(".py")]
    js_tests = [p for p in impacted_paths if p.lower().endswith(_JS_EXTS)]
    go_pkgs = sorted({posixpath.dirname(p) or "." for p in impacted_paths if p.lower().endswith("_test.go")})
    rs_tests = [p for p in impacted_paths if p.lower().endswith(".rs")]

    cmds: list[str] = []
    if py_tests:
        cmds.append("pytest " + " ".join(py_tests[:8]))
    if js_tests:
        cmds.append("npx vitest run " + " ".join(js_tests[:8]))
    if go_pkgs:
        cmds.append("go test " + " ".join(f"./{pkg}" if pkg != "." else "." for pkg in go_pkgs[:8]))
    if rs_tests:
        cmds.append("cargo test")
    return cmds


def compute_test_impact(
    repo_path: str | Path,
    *,
    files: Sequence[str] | None = None,
    staged: bool = False,
    days: int = 90,
    max_tests: int = 50,
) -> dict[str, Any]:
    """Map changed or specified source files to impacted tests using pure Git signals."""
    safe_days = max(1, min(int(days), 3650))
    safe_max = max(1, min(int(max_tests), 500))
    toplevel = _resolve_git_toplevel(repo_path)

    explicit: list[str] = []
    if files is not None:
        for item in files:
            explicit.append(_validate_target_path(item))

    staged_files = _list_staged_files(toplevel) if staged else []
    target_files = sorted(set(explicit) | set(staged_files))
    non_test_targets = {f for f in target_files if not is_test_file(f)}

    tracked_files = _list_tracked_files(toplevel)
    tracked_tests = [p for p in tracked_files if is_test_file(p)]

    reasons_by_test: dict[str, set[str]] = defaultdict(set)
    sources_by_test: dict[str, set[str]] = defaultdict(set)
    ratio_by_test: dict[str, float] = defaultdict(float)

    # Signal 1: direct imports inside tracked test files (bounded size and count)
    if non_test_targets:
        for test_path in tracked_tests[:_MAX_TEST_FILES_SCANNED]:
            content = _read_safe_test_file(toplevel, test_path)
            if content is None:
                continue
            for tgt in non_test_targets:
                if _match_direct_import(test_path, content, tgt):
                    reasons_by_test[test_path].add("direct_import")
                    sources_by_test[test_path].add(tgt)

    # Signal 2: temporal co-change frequency from bounded Git log
    target_touches, pair_counts = _compute_cochange(toplevel, non_test_targets, safe_days)
    for (tgt, tst), co_count in pair_counts.items():
        if co_count <= 0:
            continue
        ratio = round(co_count / max(target_touches[tgt], 1), 3)
        reasons_by_test[tst].add("temporal_cochange")
        sources_by_test[tst].add(tgt)
        if ratio > ratio_by_test[tst]:
            ratio_by_test[tst] = ratio

    # Signal 3: naming convention matches
    for tgt in non_test_targets:
        for test_path in tracked_tests:
            if _match_naming(test_path, tgt):
                reasons_by_test[test_path].add("naming_match")
                sources_by_test[test_path].add(tgt)

    impacted: list[dict[str, Any]] = []
    for test_path, reasons in reasons_by_test.items():
        confidence = "high" if "direct_import" in reasons else "medium"
        impacted.append(
            {
                "path": test_path,
                "reasons": sorted(reasons),
                "confidence": confidence,
                "matched_sources": sorted(sources_by_test[test_path]),
                "cochange_ratio": ratio_by_test.get(test_path, 0.0),
            }
        )

    impacted.sort(
        key=lambda item: (
            0 if item["confidence"] == "high" else 1,
            -item["cochange_ratio"],
            -len(item["reasons"]),
            item["path"],
        )
    )
    impacted = impacted[:safe_max]

    guard = _inspect_test_deletion_guard(toplevel, staged=staged)
    suggested_commands = _build_suggested_commands([item["path"] for item in impacted])

    return {
        "repo_name": toplevel.name,
        "target_files": target_files,
        "impacted_tests": impacted,
        "impacted_count": len(impacted),
        "test_deletion_guard": guard,
        "suggested_commands": suggested_commands,
    }


__all__ = [
    "compute_test_impact",
    "is_test_file",
]
