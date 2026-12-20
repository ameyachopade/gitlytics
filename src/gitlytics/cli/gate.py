# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Local and CI change-risk gate backed strictly by Git objects and static AST."""

from __future__ import annotations

import ast
import json
import os
import posixpath
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gitlytics._version import __version__
from gitlytics.intelligence.local_git import analyze_local_repo
from gitlytics.intelligence.risk_gate import (
    evaluate_change_risk,
    load_local_repo_config,
    parse_repo_config,
)
from gitlytics.intelligence.sarif import build_sarif_report
from gitlytics.intelligence.scoring import calibrate_confidence

_GIT_TIMEOUT_SECONDS = 25
_MAX_SOURCE_FILES = 4000
_MAX_SOURCE_BYTES = 512 * 1024
_MAX_POLICY_BYTES = 64 * 1024
_SOURCE_EXTS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_SKIP_DIRS = frozenset({
    ".git",
    "node_modules",
    "dist",
    "build",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
})
_JS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"\r\n;]{0,256}?\s+from\s+)?['"](?P<imp>\.[^'"\r\n]+)['"]"""
    r"""|require\(\s*['"](?P<req>\.[^'"\r\n]+)['"]\s*\)"""
)
_JS_RESOLVE_EXTS = (
    "",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    "/index.ts",
    "/index.tsx",
    "/index.js",
    "/index.jsx",
)


def _run_git_bytes(
    repo_dir: Path,
    args: Sequence[str],
    *,
    stdin_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    """Execute a read-only Git subprocess in binary mode without a shell."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            shell=False,
            input=stdin_bytes,
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git command timed out while inspecting repository.") from exc

    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(err or f"git {' '.join(args)} failed with exit code {proc.returncode}.")
    return proc


def _resolve_repo_root(cwd: str | Path = ".") -> Path:
    base = Path(cwd).expanduser().resolve()
    proc = _run_git_bytes(base, ["rev-parse", "--show-toplevel"])
    root_text = proc.stdout.decode("utf-8", errors="replace").strip()
    if not root_text:
        raise ValueError("Not inside a Git repository.")
    return Path(root_text).resolve()


def _validate_ref_syntax(ref: str) -> str:
    cleaned = (ref or "").strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 for ch in cleaned)
    ):
        raise ValueError(f"Invalid Git ref: {ref!r}.")
    return cleaned


def _resolve_commit_ref(repo_dir: Path, ref: str, *, required: bool = True) -> str | None:
    """Validate and resolve a Git ref to a full commit SHA without flag injection."""
    cleaned = _validate_ref_syntax(ref)
    proc = _run_git_bytes(
        repo_dir,
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{cleaned}^{{commit}}"],
        check=False,
    )
    if proc.returncode != 0:
        if required:
            raise ValueError(f"Could not resolve Git ref {ref!r} to a commit.")
        return None
    sha = proc.stdout.decode("ascii", errors="replace").strip()
    if not sha:
        if required:
            raise ValueError(f"Could not resolve Git ref {ref!r} to a commit.")
        return None
    return sha


def _normalize_path(path: str) -> str:
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _is_analyzable_source(rel_path: str) -> bool:
    norm = _normalize_path(rel_path)
    if not norm:
        return False
    parts = norm.split("/")
    if any(part in _SKIP_DIRS for part in parts[:-1]):
        return False
    ext = posixpath.splitext(parts[-1])[1].lower()
    return ext in _SOURCE_EXTS


def _parse_nul_paths(raw: bytes) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for chunk in raw.split(b"\x00"):
        if not chunk:
            continue
        norm = _normalize_path(chunk.decode("utf-8", errors="replace"))
        if norm and norm not in seen:
            seen.add(norm)
            paths.append(norm)
    return paths


def _read_blobs_batch(repo_dir: Path, entries: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Read multiple Git blob SHAs in one binary-safe `git cat-file --batch` call."""
    if not entries:
        return {}
    limited = list(entries[:_MAX_SOURCE_FILES])
    stdin_payload = b"\n".join(sha.encode("ascii") for _, sha in limited) + b"\n"
    proc = _run_git_bytes(repo_dir, ["cat-file", "--batch"], stdin_bytes=stdin_payload)
    out = proc.stdout
    pos = 0
    contents: dict[str, str] = {}
    for rel_path, _ in limited:
        nl = out.find(b"\n", pos)
        if nl == -1:
            break
        header = out[pos:nl].decode("ascii", errors="replace")
        pos = nl + 1
        parts = header.split()
        if len(parts) < 3 or parts[1] == "missing":
            continue
        size = int(parts[2])
        blob = out[pos : pos + size]
        pos += size + 1
        if size <= _MAX_SOURCE_BYTES:
            contents[rel_path] = blob.decode("utf-8", errors="replace")
    return contents


def _read_policy_from_index(repo_dir: Path) -> dict[str, Any]:
    """Read `.gitlytics.yml` / `.gitlytics.yaml` strictly from the Git index."""
    proc = _run_git_bytes(
        repo_dir,
        ["ls-files", "--stage", "-z", "--", ".gitlytics.yml", ".gitlytics.yaml"],
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return parse_repo_config("")
    found: dict[str, tuple[str, str]] = {}
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk or b"\t" not in chunk:
            continue
        meta_b, path_b = chunk.split(b"\t", 1)
        meta = meta_b.decode("ascii", errors="replace").split()
        path = _normalize_path(path_b.decode("utf-8", errors="replace"))
        if len(meta) >= 3 and meta[0] != "120000" and path not in found:
            found[path] = (meta[0], meta[1])
    for candidate in (".gitlytics.yml", ".gitlytics.yaml"):
        if candidate in found:
            blob_proc = _run_git_bytes(repo_dir, ["cat-file", "blob", found[candidate][1]], check=False)
            if blob_proc.returncode == 0 and len(blob_proc.stdout) <= _MAX_POLICY_BYTES:
                return parse_repo_config(blob_proc.stdout.decode("utf-8", errors="replace"))
    return parse_repo_config("")


def _read_policy_from_commit(repo_dir: Path, commit_sha: str) -> dict[str, Any]:
    """Read `.gitlytics.yml` / `.gitlytics.yaml` strictly from a specific commit tree."""
    proc = _run_git_bytes(
        repo_dir,
        ["ls-tree", "-z", commit_sha, "--", ".gitlytics.yml", ".gitlytics.yaml"],
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return parse_repo_config("")
    found: dict[str, str] = {}
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk or b"\t" not in chunk:
            continue
        meta_b, path_b = chunk.split(b"\t", 1)
        meta = meta_b.decode("ascii", errors="replace").split()
        path = _normalize_path(path_b.decode("utf-8", errors="replace"))
        if len(meta) >= 3 and meta[0] != "120000" and meta[1] == "blob":
            found[path] = meta[2]
    for candidate in (".gitlytics.yml", ".gitlytics.yaml"):
        if candidate in found:
            blob_proc = _run_git_bytes(repo_dir, ["cat-file", "blob", found[candidate]], check=False)
            if blob_proc.returncode == 0 and len(blob_proc.stdout) <= _MAX_POLICY_BYTES:
                return parse_repo_config(blob_proc.stdout.decode("utf-8", errors="replace"))
    return parse_repo_config("")


def _read_sources_from_index(repo_dir: Path) -> dict[str, str]:
    proc = _run_git_bytes(repo_dir, ["ls-files", "--stage", "-z"], check=False)
    if proc.returncode != 0 or not proc.stdout:
        return {}
    entries: dict[str, str] = {}
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk or b"\t" not in chunk:
            continue
        meta_b, path_b = chunk.split(b"\t", 1)
        meta = meta_b.decode("ascii", errors="replace").split()
        if len(meta) < 3 or meta[0] == "120000":
            continue
        rel_path = _normalize_path(path_b.decode("utf-8", errors="replace"))
        if _is_analyzable_source(rel_path) and rel_path not in entries:
            entries[rel_path] = meta[1]
    return _read_blobs_batch(repo_dir, sorted(entries.items()))


def _read_sources_from_commit(repo_dir: Path, commit_sha: str) -> dict[str, str]:
    proc = _run_git_bytes(repo_dir, ["ls-tree", "-r", "-z", commit_sha], check=False)
    if proc.returncode != 0 or not proc.stdout:
        return {}
    entries: list[tuple[str, str]] = []
    for chunk in proc.stdout.split(b"\x00"):
        if not chunk or b"\t" not in chunk:
            continue
        meta_b, path_b = chunk.split(b"\t", 1)
        meta = meta_b.decode("ascii", errors="replace").split()
        if len(meta) < 3 or meta[0] == "120000" or meta[1] != "blob":
            continue
        rel_path = _normalize_path(path_b.decode("utf-8", errors="replace"))
        if _is_analyzable_source(rel_path):
            entries.append((rel_path, meta[2]))
    entries.sort()
    return _read_blobs_batch(repo_dir, entries)


def _read_sources_from_worktree(repo_dir: Path) -> dict[str, str]:
    """Read source files from working tree safely without following symlinks."""
    contents: dict[str, str] = {}
    root_resolved = repo_dir.resolve()
    count = 0
    for dirpath, dirnames, filenames in os.walk(root_resolved):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        base = Path(dirpath)
        for fname in sorted(filenames):
            if count >= _MAX_SOURCE_FILES:
                return contents
            fpath = base / fname
            if fpath.is_symlink():
                continue
            try:
                rel = _normalize_path(str(fpath.relative_to(root_resolved)))
            except ValueError:
                continue
            if not _is_analyzable_source(rel):
                continue
            try:
                if fpath.stat().st_size > _MAX_SOURCE_BYTES:
                    continue
                contents[rel] = fpath.read_text(encoding="utf-8", errors="replace")
                count += 1
            except OSError:
                continue
    return contents


def _build_python_module_index(py_paths: Sequence[str]) -> dict[str, str]:
    """Map dotted Python module names to repository-relative source file paths."""
    index: dict[str, str] = {}
    for rel_path in sorted(py_paths):
        no_ext = rel_path[:-3]
        parts = no_ext.split("/")
        if parts[-1] == "__init__":
            mod_parts = parts[:-1]
        else:
            mod_parts = parts
        if not mod_parts:
            continue
        full_mod = ".".join(mod_parts)
        index.setdefault(full_mod, rel_path)
        if len(mod_parts) > 1 and mod_parts[0] == "src":
            index.setdefault(".".join(mod_parts[1:]), rel_path)
    return index


def _resolve_python_module(mod_name: str, module_index: Mapping[str, str]) -> str | None:
    parts = [p for p in mod_name.split(".") if p]
    while parts:
        candidate = ".".join(parts)
        if candidate in module_index:
            return module_index[candidate]
        parts.pop()
    return None


def _extract_python_imports(
    rel_path: str,
    source: str,
    module_index: Mapping[str, str],
) -> set[str]:
    """Parse Python AST statically without ever importing or executing workspace code."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except (SyntaxError, ValueError, RecursionError):
        return set()

    pkg_parts = rel_path.split("/")[:-1]
    if pkg_parts and pkg_parts[0] == "src":
        alt_pkg_parts = pkg_parts[1:]
    else:
        alt_pkg_parts = pkg_parts

    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                hit = _resolve_python_module(alias.name, module_index)
                if hit and hit != rel_path:
                    targets.add(hit)
        elif isinstance(node, ast.ImportFrom):
            level = int(getattr(node, "level", 0) or 0)
            mod = node.module or ""
            if level > 0:
                up = level - 1
                for base_parts in (pkg_parts, alt_pkg_parts):
                    if up > len(base_parts):
                        continue
                    prefix_parts = base_parts[: len(base_parts) - up] if up else list(base_parts)
                    if mod:
                        prefix_parts.extend(p for p in mod.split(".") if p)
                    base_mod = ".".join(prefix_parts)
                    matched_alias = False
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        sub = f"{base_mod}.{alias.name}" if base_mod else alias.name
                        hit = _resolve_python_module(sub, module_index)
                        if hit and hit != rel_path:
                            targets.add(hit)
                            matched_alias = True
                    if not matched_alias and base_mod:
                        hit = _resolve_python_module(base_mod, module_index)
                        if hit and hit != rel_path:
                            targets.add(hit)
            elif mod:
                matched_alias = False
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    hit = _resolve_python_module(f"{mod}.{alias.name}", module_index)
                    if hit and hit != rel_path:
                        targets.add(hit)
                        matched_alias = True
                if not matched_alias:
                    hit = _resolve_python_module(mod, module_index)
                    if hit and hit != rel_path:
                        targets.add(hit)
    return targets


def _extract_js_imports(rel_path: str, source: str, known_files: set[str]) -> set[str]:
    """Resolve relative JS/TS static import specifiers against known snapshot paths."""
    base_dir = posixpath.dirname(rel_path)
    targets: set[str] = set()
    for match in _JS_IMPORT_RE.finditer(source):
        spec = match.group("imp") or match.group("req") or ""
        if not spec.startswith("."):
            continue
        joined = posixpath.normpath(posixpath.join(base_dir, spec))
        if joined.startswith(".."):
            continue
        for suffix in _JS_RESOLVE_EXTS:
            cand = joined + suffix
            if cand in known_files and cand != rel_path:
                targets.add(cand)
                break
    return targets


def _extract_import_edges(files: Mapping[str, str]) -> list[dict[str, str]]:
    """Extract directed static import edges from a snapshot of source files."""
    if not files:
        return []
    known = set(files.keys())
    py_files = [p for p in files if p.endswith(".py")]
    module_index = _build_python_module_index(py_files)
    edges: set[tuple[str, str]] = set()
    for rel_path, text in files.items():
        if rel_path.endswith(".py"):
            targets = _extract_python_imports(rel_path, text, module_index)
        else:
            targets = _extract_js_imports(rel_path, text, known)
        for dst in targets:
            if dst != rel_path:
                edges.add((rel_path, dst))
    return [{"source": src, "target": dst} for src, dst in sorted(edges)]


def should_block(risk_payload: Mapping[str, Any]) -> bool:
    """Return True when a blocking gate run should fail with exit code 1."""
    if risk_payload.get("risk_level") == "high":
        return True
    if risk_payload.get("new_cycles"):
        return True
    for rule in risk_payload.get("matched_rules") or ():
        if rule.get("blocking") or rule.get("severity") in ("critical", "high"):
            return True
    return False


def render_gate_markdown(risk_payload: Mapping[str, Any], *, mode: str = "advisory") -> str:
    """Render a deterministic Markdown summary suitable for Step Summary or PR comments."""
    level = str(risk_payload.get("risk_level") or "low").upper()
    targets = list(risk_payload.get("target_files") or ())
    lines = [
        f"## Gitlytics PR Risk Gate - {level}",
        "",
        f"- **Mode:** `{mode}`",
        f"- **Files analyzed:** {len(targets)}",
    ]
    if targets:
        preview = ", ".join(f"`{p}`" for p in targets[:10])
        suffix = f" (+{len(targets) - 10} more)" if len(targets) > 10 else ""
        lines.append(f"- **Targets:** {preview}{suffix}")

    matched_rules = list(risk_payload.get("matched_rules") or ())
    if matched_rules:
        lines.extend(["", "### Matched Rules"])
        for rule in matched_rules[:10]:
            sev = str(rule.get("severity") or "medium").upper()
            rid = str(rule.get("id") or "rule")
            msg = str(rule.get("message") or rule.get("title") or rule.get("pattern") or rid)
            files_str = ", ".join(f"`{f}`" for f in (rule.get("matched_files") or ())[:5])
            files_part = f" ({files_str})" if files_str else ""
            lines.append(f"- **[{sev}] `{rid}`**{files_part}: {msg}")

    new_cycles = list(risk_payload.get("new_cycles") or ())
    if new_cycles:
        lines.extend(["", "### New Import Cycles"])
        for cycle in new_cycles[:10]:
            lines.append(f"- `{' -> '.join(cycle)}`")

    missing = list(risk_payload.get("missing_cochange_files") or ())
    if missing:
        lines.extend(["", "### Missing Co-Change Partners"])
        for item in missing[:8]:
            ratio = round(float(item.get("coupling_ratio") or 0.0) * 100)
            lines.append(
                f"- `{item['file']}` (coupled {ratio}% with `{item.get('coupled_with', '')}`)"
            )

    hotspots = list(risk_payload.get("hotspot_matches") or ())
    if hotspots:
        lines.extend(["", "### Churn Hotspots"])
        for hs in hotspots[:8]:
            lines.append(
                f"- `{hs['file']}` (rank #{hs.get('hotspot_rank')}, {hs.get('touches', 0)} touches)"
            )

    reviewers = list(risk_payload.get("suggested_reviewers") or ())
    if reviewers:
        lines.extend(["", "### Suggested Reviewers"])
        for rev in reviewers[:3]:
            lines.append(f"- **{rev['author']}** - {rev.get('reason', '')}")

    checks = list(risk_payload.get("guardrail_checks") or ())
    if checks:
        lines.extend(["", "### Guardrail Checks"])
        for chk in checks[:6]:
            lines.append(f"- {chk}")

    return "\n".join(lines) + "\n"


def _assert_no_symlink_components(target: Path, label: str, original_path: str) -> None:
    """Reject symlinks on the target leaf or any existing parent directory component."""
    if target.is_symlink():
        raise ValueError(f"Refusing to write {label} through symlink: {original_path}")
    # Inspect relative prefix components when target is relative, or all existing parents.
    check_path = target if target.is_absolute() else (Path.cwd() / target)
    cur = check_path.parent
    checked: set[Path] = set()
    while cur not in checked:
        checked.add(cur)
        if cur.is_symlink():
            raise ValueError(f"Refusing to write {label} through symlinked directory: {original_path}")
        if cur.parent == cur:
            break
        cur = cur.parent


def _open_nofollow(target: Path, flags: int):
    import os

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(target), flags | nofollow, 0o644)
    return os.fdopen(fd, "a" if (flags & os.O_APPEND) else "w", encoding="utf-8")


def _append_step_summary(path: str, markdown: str) -> None:
    import os

    target = Path(path)
    _assert_no_symlink_components(target, "step summary", path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_symlink_components(target, "step summary", path)
    needs_leading_newline = False
    if target.exists():
        try:
            existing = target.read_bytes()
            if existing and not existing.endswith(b"\n"):
                needs_leading_newline = True
        except OSError:
            pass
    with _open_nofollow(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND) as handle:
        if needs_leading_newline:
            handle.write("\n")
        handle.write(markdown)


def _write_sarif(path: str, risk_payload: Mapping[str, Any]) -> None:
    import os

    report = build_sarif_report(risk_payload, tool_version=__version__)
    target = Path(path)
    _assert_no_symlink_components(target, "SARIF report", path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_symlink_components(target, "SARIF report", path)
    with _open_nofollow(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC) as handle:
        handle.write(json.dumps(report, indent=2) + "\n")


def execute_gate(
    *,
    repo_dir: str | Path = ".",
    base_ref: str | None = None,
    head_ref: str | None = None,
    files: Sequence[str] | None = None,
    staged: bool = False,
    mode: str | None = None,
    sarif_out: str | None = None,
    step_summary: str | None = None,
) -> tuple[int, dict[str, Any], str]:
    """Run local behavioral, rule, and static-import change risk evaluation."""
    if mode is not None and mode not in ("advisory", "blocking"):
        raise ValueError(f"Unsupported gate mode: {mode!r}.")
    if staged and head_ref:
        raise ValueError("Cannot combine --staged with --head-ref.")

    toplevel = _resolve_repo_root(repo_dir)
    explicit_files = [_normalize_path(p) for p in (files or ()) if _normalize_path(p)]

    # Validate explicit refs up front so bad refs never silently fall back to HEAD.
    resolved_base: str | None = (
        _resolve_commit_ref(toplevel, base_ref, required=True) if base_ref else None
    )
    resolved_head: str | None = (
        _resolve_commit_ref(toplevel, head_ref, required=True) if head_ref else None
    )

    if staged:
        if resolved_base is None:
            resolved_base = _resolve_commit_ref(toplevel, "HEAD", required=False)
        config = _read_policy_from_index(toplevel)
        if explicit_files:
            target_files = explicit_files
        elif resolved_base:
            diff_proc = _run_git_bytes(
                toplevel,
                ["-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z", resolved_base, "--"],
            )
            target_files = _parse_nul_paths(diff_proc.stdout)
        else:
            diff_proc = _run_git_bytes(
                toplevel,
                ["-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z"],
            )
            target_files = _parse_nul_paths(diff_proc.stdout)
        snapshot_kind = "staged"
    elif resolved_base is not None or resolved_head is not None or not explicit_files:
        if resolved_head is None:
            resolved_head = _resolve_commit_ref(toplevel, "HEAD", required=True)
        if resolved_base is None and resolved_head is not None:
            resolved_base = _resolve_commit_ref(toplevel, f"{resolved_head}^", required=False)
        # Load .gitlytics.yml from the trusted base commit in diff mode so untrusted PR
        # head commits cannot weaken or delete blocking risk-gate rules.
        policy_ref = resolved_base if resolved_base is not None else resolved_head
        config = _read_policy_from_commit(toplevel, policy_ref)
        if explicit_files:
            target_files = explicit_files
        elif resolved_base:
            diff_proc = _run_git_bytes(
                toplevel,
                [
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--name-only",
                    "-z",
                    resolved_base,
                    resolved_head,
                    "--",
                ],
            )
            target_files = _parse_nul_paths(diff_proc.stdout)
        else:
            diff_proc = _run_git_bytes(
                toplevel,
                [
                    "-c",
                    "core.quotepath=false",
                    "diff-tree",
                    "--no-commit-id",
                    "--name-only",
                    "-r",
                    "--root",
                    "-z",
                    resolved_head,
                ],
            )
            target_files = _parse_nul_paths(diff_proc.stdout)
        snapshot_kind = "commit"
    else:
        config = load_local_repo_config(toplevel)
        target_files = explicit_files
        resolved_base = _resolve_commit_ref(toplevel, "HEAD", required=False)
        snapshot_kind = "worktree"

    need_imports = bool(config["deny_new_cycles"] or config["forbidden_imports"])
    head_edges: list[dict[str, str]] | None = None
    base_edges: list[dict[str, str]] | None = None

    if need_imports:
        if snapshot_kind == "staged":
            head_edges = _extract_import_edges(_read_sources_from_index(toplevel))
            base_edges = (
                _extract_import_edges(_read_sources_from_commit(toplevel, resolved_base))
                if resolved_base
                else []
            )
        elif snapshot_kind == "commit" and resolved_head is not None:
            head_edges = _extract_import_edges(_read_sources_from_commit(toplevel, resolved_head))
            base_edges = (
                _extract_import_edges(_read_sources_from_commit(toplevel, resolved_base))
                if resolved_base
                else []
            )
        else:
            head_edges = _extract_import_edges(_read_sources_from_worktree(toplevel))
            base_edges = (
                _extract_import_edges(_read_sources_from_commit(toplevel, resolved_base))
                if resolved_base
                else None
            )

    report = analyze_local_repo(
        toplevel,
        days=90,
        include_diff_maintainability=False,
    )
    coverage = report.get("coverage") or {}
    findings_list = report.get("engineering_findings") or []
    confidence = (
        float(findings_list[0]["confidence"])
        if findings_list and findings_list[0].get("confidence") is not None
        else calibrate_confidence(
            sampled_items=int(coverage.get("sampled_items") or report.get("total_commits") or 0),
            enriched_ratio=float(coverage.get("enriched_ratio", 1.0)),
            truncated=bool(coverage.get("truncated", False)),
        )
    )

    risk_result = evaluate_change_risk(
        target_files,
        hotspots=report.get("hotspots") or [],
        coupling_pairs=report.get("temporal_coupling") or [],
        ownership=report.get("ownership") or {},
        repo_rules=config["repo_rules"],
        confidence=confidence,
        coverage=coverage,
        import_edges=head_edges,
        base_import_edges=base_edges,
        deny_new_cycles=bool(config["deny_new_cycles"]),
        forbidden_imports=config["forbidden_imports"],
    )
    code_guard = config.get("code_guard") if isinstance(config.get("code_guard"), Mapping) else {}
    pr_gate = code_guard.get("pr_gate") if isinstance(code_guard.get("pr_gate"), Mapping) else {}
    configured_mode = pr_gate.get("mode") if pr_gate.get("mode") in ("advisory", "blocking") else None
    effective_mode = mode if mode is not None else (configured_mode or "advisory")

    risk_payload = {
        "repo_name": report["repo_name"],
        "branch": report["branch"],
        "mode": effective_mode,
        **risk_result.to_dict(),
    }
    if code_guard:
        risk_payload["code_guard"] = dict(code_guard)

    markdown = render_gate_markdown(risk_payload, mode=effective_mode)
    if sarif_out:
        _write_sarif(sarif_out, risk_payload)
    summary_target = step_summary or os.environ.get("GITHUB_STEP_SUMMARY") or None
    if summary_target:
        _append_step_summary(summary_target, markdown)

    exit_code = 1 if (effective_mode == "blocking" and should_block(risk_payload)) else 0
    return exit_code, risk_payload, markdown


def run_gate(args) -> int:
    """CLI handler for `gitlytics gate`."""
    exit_code, risk_payload, markdown = execute_gate(
        base_ref=getattr(args, "base_ref", None),
        head_ref=getattr(args, "head_ref", None),
        files=getattr(args, "files", None),
        staged=bool(getattr(args, "staged", False)),
        mode=getattr(args, "mode", None),
        sarif_out=getattr(args, "sarif_out", None),
        step_summary=getattr(args, "step_summary", None),
    )
    if getattr(args, "as_json", False):
        print(json.dumps(risk_payload, indent=2))
    else:
        print(markdown, end="")
    return exit_code


__all__ = [
    "execute_gate",
    "render_gate_markdown",
    "run_gate",
    "should_block",
]
