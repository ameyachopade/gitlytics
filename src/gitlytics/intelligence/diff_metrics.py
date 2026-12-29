# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Local Git diff maintainability analyzer (moved/refactored vs copy-pasted blocks)."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any

from .classifier import classify_file_bucket

_DIFF_COMMIT_MARKER = "---GITLYTICS-DIFF-COMMIT---"
_GIT_DIFF_TIMEOUT_SECONDS = 30
_SHINGLE_SIZE = 5
_WHITESPACE_RE = re.compile(r"\s+")

_MAX_ERROR_MASKING_LINE_CHARS = 4096

_PY_EXCEPT_INLINE_SWALLOW_RE = re.compile(
    r"^except(?:\s+[^:]{1,256})?:\s*(?:pass|\.\.\.)\s*(?:#.*)?$"
)
_PY_EXCEPT_HEADER_RE = re.compile(r"^except(?:\s+[^:]{1,256})?:\s*(?:#.*)?$")
_PY_SWALLOW_BODY_RE = re.compile(r"^(?:pass|\.\.\.)\s*(?:#.*)?$")
_CATCH_INLINE_EMPTY_RE = re.compile(
    r"\bcatch\s*(?:\([^)]{0,256}\))?\s*\{\s*(?://[^\r\n]{0,256}|/\*.{0,256}?\*/\s*)?\}"
)
_CATCH_OPEN_HEADER_RE = re.compile(
    r"\bcatch\s*(?:\([^)]{0,256}\))?\s*\{\s*(?://[^\r\n]{0,256}|/\*.{0,256}?\*/\s*)?$"
)
_PROMISE_CATCH_SWALLOW_RE = re.compile(
    r"\.catch\s*\(\s*(?:\(\s*[^)]{0,256}\s*\)|[A-Za-z_$][\w$]{0,64})\s*=>\s*(?:\{\s*\}|null|undefined)\s*\)"
)
_GO_IGNORED_ERR_RE = re.compile(r"^_\s*=\s*(?:err|error)\b")
_GO_EMPTY_IF_ERR_INLINE_RE = re.compile(
    r"^if\s+err\s*!=\s*nil\s*\{\s*(?://[^\r\n]{0,256}|/\*.{0,256}?\*/\s*)?\}"
)
_GO_IF_ERR_OPEN_RE = re.compile(r"^if\s+err\s*!=\s*nil\s*\{\s*(?://[^\r\n]{0,256})?$")
_COMMENT_ONLY_RE = re.compile(r"^(?://[^\r\n]{0,256}|/\*.{0,256}?\*/|#[^\r\n]{0,256})$")


def _count_error_masking_lines(run: list[str]) -> int:
    """Count empty or swallowed error-handling patterns within a normalized added run."""
    masked = 0
    total = len(run)
    for idx, line in enumerate(run):
        if len(line) > _MAX_ERROR_MASKING_LINE_CHARS:
            continue
        if (
            _PY_EXCEPT_INLINE_SWALLOW_RE.match(line)
            or _CATCH_INLINE_EMPTY_RE.search(line)
            or _PROMISE_CATCH_SWALLOW_RE.search(line)
            or _GO_IGNORED_ERR_RE.match(line)
            or _GO_EMPTY_IF_ERR_INLINE_RE.match(line)
        ):
            masked += 1
            continue

        if _PY_EXCEPT_HEADER_RE.match(line) and (idx + 1) < total:
            next_line = run[idx + 1]
            if len(next_line) <= _MAX_ERROR_MASKING_LINE_CHARS and _PY_SWALLOW_BODY_RE.match(next_line):
                masked += 1
                continue

        if _CATCH_OPEN_HEADER_RE.search(line) or _GO_IF_ERR_OPEN_RE.match(line):
            next_idx = idx + 1
            if next_idx < total and len(run[next_idx]) <= _MAX_ERROR_MASKING_LINE_CHARS and _COMMENT_ONLY_RE.match(run[next_idx]):
                next_idx += 1
            if next_idx < total and run[next_idx] == "}":
                masked += 1

    return masked


def _run_git_diff(repo_dir: Path, args: list[str]) -> str:
    """Execute a read-only git diff/log subprocess safely without a shell."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_DIFF_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git diff command timed out while analyzing repository.") from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ValueError(err or f"git {' '.join(args)} failed with exit code {proc.returncode}.")
    return proc.stdout


def _has_head(repo_dir: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", "--quiet", "HEAD"],
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_DIFF_TIMEOUT_SECONDS,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _normalize_code_line(line: str) -> str:
    """Collapse indentation and internal whitespace for resilient block matching."""
    stripped = line.strip()
    if not stripped:
        return ""
    return _WHITESPACE_RE.sub(" ", stripped)


def _shingle_hash(lines: list[str]) -> str:
    joined = "\n".join(lines).encode("utf-8")
    return hashlib.blake2b(joined, digest_size=12).hexdigest()


def _parse_diff_file_path(header_line: str) -> str:
    """Extract destination path from `diff --git a/... b/...`."""
    marker = " b/"
    idx = header_line.rfind(marker)
    if idx != -1:
        return header_line[idx + len(marker) :].strip().strip('"')
    parts = header_line.split()
    if len(parts) >= 4:
        return parts[3].removeprefix("b/").strip('"')
    return ""


def _parse_commit_diff_blocks(log_output: str) -> list[dict[str, Any]]:
    """Parse `git log -M -C -p` output into per-commit file add/delete line runs."""
    commits: list[dict[str, Any]] = []
    blocks = log_output.split(_DIFF_COMMIT_MARKER)
    for block in blocks[1:]:
        lines = block.splitlines()
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        sha = lines[0].strip()
        files: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        active_add_run: list[str] = []
        active_del_run: list[str] = []
        active_ctx_run: list[str] = []
        in_hunk = False

        def flush_runs() -> None:
            nonlocal active_add_run, active_del_run, active_ctx_run
            if current is not None:
                if active_add_run:
                    current["added_runs"].append(active_add_run)
                if active_del_run:
                    current["deleted_runs"].append(active_del_run)
                if active_ctx_run:
                    current["context_runs"].append(active_ctx_run)
            active_add_run = []
            active_del_run = []
            active_ctx_run = []

        for line in lines[1:]:
            if line.startswith("diff --git "):
                flush_runs()
                in_hunk = False
                path = _parse_diff_file_path(line)
                current = {
                    "path": path,
                    "is_new_file": False,
                    "is_rename": False,
                    "is_copy": False,
                    "is_binary": False,
                    "added_runs": [],
                    "deleted_runs": [],
                    "context_runs": [],
                }
                files.append(current)
                continue

            if current is None:
                continue

            if line.startswith("new file mode "):
                current["is_new_file"] = True
            elif line.startswith("rename to "):
                current["is_rename"] = True
                renamed = line[len("rename to ") :].strip().strip('"')
                if renamed:
                    current["path"] = renamed
            elif line.startswith("copy to "):
                current["is_copy"] = True
                copied = line[len("copy to ") :].strip().strip('"')
                if copied:
                    current["path"] = copied
            elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
                current["is_binary"] = True
            elif line.startswith("--- /dev/null"):
                current["is_new_file"] = True
            elif line.startswith("+++ b/"):
                plus_path = line[len("+++ b/") :].strip().strip('"')
                if plus_path:
                    current["path"] = plus_path
            elif line.startswith("+++ ") or line.startswith("--- "):
                continue
            elif line.startswith("@@ "):
                flush_runs()
                in_hunk = True
            elif in_hunk and line.startswith("+"):
                if active_del_run:
                    current["deleted_runs"].append(active_del_run)
                    active_del_run = []
                if active_ctx_run:
                    current["context_runs"].append(active_ctx_run)
                    active_ctx_run = []
                norm = _normalize_code_line(line[1:])
                if norm:
                    active_add_run.append(norm)
            elif in_hunk and line.startswith("-"):
                if active_add_run:
                    current["added_runs"].append(active_add_run)
                    active_add_run = []
                if active_ctx_run:
                    current["context_runs"].append(active_ctx_run)
                    active_ctx_run = []
                norm = _normalize_code_line(line[1:])
                if norm:
                    active_del_run.append(norm)
            elif in_hunk and line.startswith(" "):
                if active_add_run:
                    current["added_runs"].append(active_add_run)
                    active_add_run = []
                if active_del_run:
                    current["deleted_runs"].append(active_del_run)
                    active_del_run = []
                norm = _normalize_code_line(line[1:])
                if norm:
                    active_ctx_run.append(norm)
            else:
                flush_runs()

        flush_runs()
        commits.append({"sha": sha, "files": files})
    return commits


def analyze_local_diff_maintainability(
    repo_dir: Path | str,
    *,
    days: int = 90,
    max_commits: int = 300,
) -> dict[str, Any]:
    """Analyze bounded local diffs to separate moved/refactored code from copy-pasted blocks.

    Runs `git log --no-merges -M -C -p` bounded to `max_commits`, skips generated/vendor
    files, and hashes normalized 5-line code blocks in chronological order.
    """
    resolved = Path(repo_dir).expanduser().resolve()
    safe_days = max(1, min(int(days), 3650))
    safe_max_commits = max(1, min(int(max_commits), 1000))

    empty_payload: dict[str, Any] = {
        "commits_analyzed": 0,
        "max_commits": safe_max_commits,
        "truncated": False,
        "files_analyzed": 0,
        "skipped_generated_files": 0,
        "lines_added": 0,
        "lines_deleted": 0,
        "moved_refactored_lines": 0,
        "copy_pasted_lines": 0,
        "legacy_maintenance_lines": 0,
        "moved_refactored_pct": 0.0,
        "copy_pasted_block_pct": 0.0,
        "legacy_maintenance_pct": 0.0,
        "error_masking_delta_pct": 0.0,
        "block_duplication_per_1k": 0.0,
    }
    if not _has_head(resolved):
        return empty_payload

    log_output = _run_git_diff(
        resolved,
        [
            "-c",
            "core.quotepath=false",
            "log",
            f"--since={safe_days}.days.ago",
            f"--max-count={safe_max_commits}",
            "--no-merges",
            "-M",
            "-C",
            "-p",
            f"--format={_DIFF_COMMIT_MARKER}%n%H",
        ],
    )
    parsed_commits = _parse_commit_diff_blocks(log_output)
    if not parsed_commits:
        return empty_payload

    # Process chronologically (oldest -> newest) so copy-paste detection identifies
    # blocks duplicated from earlier commits or earlier locations in the same commit.
    parsed_commits.reverse()

    seen_block_hashes: set[str] = set()
    analyzed_files: set[str] = set()
    skipped_generated_files = 0
    lines_added = 0
    lines_deleted = 0
    moved_refactored_lines = 0
    copy_pasted_lines = 0
    legacy_maintenance_lines = 0
    source_lines_added = 0
    source_copy_pasted_lines = 0
    error_masking_lines = 0

    for commit in parsed_commits:
        eligible_files: list[dict[str, Any]] = []
        commit_deleted_hashes: set[str] = set()

        for file_diff in commit["files"]:
            path = file_diff["path"]
            if not path or file_diff["is_binary"]:
                continue
            bucket = classify_file_bucket(path)
            if bucket == "generated_vendor":
                skipped_generated_files += 1
                continue
            file_diff["_bucket"] = bucket
            eligible_files.append(file_diff)
            analyzed_files.add(path)

            for run in file_diff["deleted_runs"]:
                lines_deleted += len(run)
                if not file_diff["is_new_file"]:
                    legacy_maintenance_lines += len(run)
                if len(run) >= _SHINGLE_SIZE:
                    for idx in range(len(run) - _SHINGLE_SIZE + 1):
                        commit_deleted_hashes.add(_shingle_hash(run[idx : idx + _SHINGLE_SIZE]))

        for file_diff in eligible_files:
            is_rename = bool(file_diff["is_rename"])
            is_copy = bool(file_diff["is_copy"])
            is_existing_file = not bool(file_diff["is_new_file"]) and not is_copy
            is_source = file_diff.get("_bucket") == "source_code"

            # Under `git log -M -C`, copied/renamed files emit carried-over lines as
            # context lines rather than '+' lines. Classify them as moved if deleted
            # elsewhere in the same commit (or renamed), otherwise copy-pasted.
            if is_rename or is_copy:
                for run in file_diff["context_runs"]:
                    run_len = len(run)
                    lines_added += run_len
                    if is_source:
                        source_lines_added += run_len
                    moved_mask = [is_rename] * run_len
                    if not is_rename and run_len >= _SHINGLE_SIZE:
                        for idx in range(run_len - _SHINGLE_SIZE + 1):
                            h = _shingle_hash(run[idx : idx + _SHINGLE_SIZE])
                            if h in commit_deleted_hashes:
                                for offset in range(_SHINGLE_SIZE):
                                    moved_mask[idx + offset] = True
                            else:
                                seen_block_hashes.add(h)
                    file_moved = sum(1 for flag in moved_mask if flag)
                    moved_refactored_lines += file_moved
                    if is_copy:
                        copied_here = run_len - file_moved
                        copy_pasted_lines += copied_here
                        if is_source:
                            source_copy_pasted_lines += copied_here

            for run in file_diff["added_runs"]:
                run_len = len(run)
                lines_added += run_len
                if is_source:
                    source_lines_added += run_len
                    error_masking_lines += _count_error_masking_lines(run)
                moved_mask = [is_rename] * run_len
                copy_mask = [False] * run_len

                if run_len >= _SHINGLE_SIZE:
                    run_shingles: list[tuple[int, str]] = []
                    for idx in range(run_len - _SHINGLE_SIZE + 1):
                        h = _shingle_hash(run[idx : idx + _SHINGLE_SIZE])
                        run_shingles.append((idx, h))

                    for idx, h in run_shingles:
                        if h in commit_deleted_hashes:
                            for offset in range(_SHINGLE_SIZE):
                                moved_mask[idx + offset] = True

                    for idx, h in run_shingles:
                        if all(moved_mask[idx + offset] for offset in range(_SHINGLE_SIZE)):
                            continue
                        if h in seen_block_hashes:
                            for offset in range(_SHINGLE_SIZE):
                                if not moved_mask[idx + offset]:
                                    copy_mask[idx + offset] = True
                        else:
                            seen_block_hashes.add(h)

                file_moved = sum(1 for flag in moved_mask if flag)
                file_copied = sum(1 for flag in copy_mask if flag)
                moved_refactored_lines += file_moved
                copy_pasted_lines += file_copied
                if is_source:
                    source_copy_pasted_lines += file_copied
                if is_existing_file:
                    # Non-moved edits to already existing files count toward ongoing maintenance.
                    legacy_maintenance_lines += max(0, run_len - file_moved)

    commits_analyzed = len(parsed_commits)
    total_churn = lines_added + lines_deleted

    return {
        "commits_analyzed": commits_analyzed,
        "max_commits": safe_max_commits,
        "truncated": commits_analyzed >= safe_max_commits,
        "files_analyzed": len(analyzed_files),
        "skipped_generated_files": skipped_generated_files,
        "lines_added": lines_added,
        "lines_deleted": lines_deleted,
        "moved_refactored_lines": moved_refactored_lines,
        "copy_pasted_lines": copy_pasted_lines,
        "legacy_maintenance_lines": legacy_maintenance_lines,
        "moved_refactored_pct": round(moved_refactored_lines / lines_added * 100.0, 1)
        if lines_added
        else 0.0,
        "copy_pasted_block_pct": round(copy_pasted_lines / lines_added * 100.0, 1)
        if lines_added
        else 0.0,
        "legacy_maintenance_pct": round(legacy_maintenance_lines / total_churn * 100.0, 1)
        if total_churn
        else 0.0,
        "error_masking_delta_pct": round(min(100.0, error_masking_lines / source_lines_added * 100.0), 2)
        if source_lines_added
        else 0.0,
        "block_duplication_per_1k": round(source_copy_pasted_lines / source_lines_added * 1000.0, 1)
        if source_lines_added
        else 0.0,
    }


__all__ = ["analyze_local_diff_maintainability"]
