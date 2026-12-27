# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Shared bounded Git subprocess runner and size-filtered blob reader."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

DEFAULT_GIT_TIMEOUT_SECONDS = 25
DEFAULT_MAX_BLOB_BYTES = 512_000
DEFAULT_MAX_TOTAL_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_FILES = 4000
_LS_TREE_PATH_CHUNK_SIZE = 400
_LS_TREE_MAX_CHUNK_CHARS = 16_000
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40,64}\Z")


def validate_git_ref(ref: str) -> str:
    """Validate a Git revision string so it cannot inject CLI flags or control chars."""
    cleaned = (ref or "").strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 for ch in cleaned)
    ):
        raise ValueError(f"Invalid Git ref: {ref!r}.")
    return cleaned


def normalize_repo_path(path: str) -> str:
    """Normalize a Git-returned repository-relative path to POSIX form."""
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def validate_repo_relative_path(path: str) -> str:
    """Validate and normalize a caller-supplied repo-relative path without traversal."""
    if not isinstance(path, str):
        raise ValueError(f"Invalid repository path: {path!r}.")
    if "\x00" in path or any(ord(ch) < 32 for ch in path):
        raise ValueError(f"Invalid control character in repository path: {path!r}.")
    raw = path.strip()
    if not raw:
        raise ValueError("Repository path must not be empty.")
    if raw.startswith(("/", "\\")) or _WINDOWS_DRIVE_RE.match(raw):
        raise ValueError(f"Repository path must be relative: {path!r}.")

    posix = raw.replace("\\", "/")
    parts = [part for part in posix.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"Repository path escapes repository root: {path!r}.")
    return "/".join(parts)


def run_git_bytes(
    repo_dir: str | Path,
    args: Sequence[str],
    *,
    stdin_bytes: bytes | None = None,
    check: bool = True,
    timeout: int = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[bytes]:
    """Execute a read-only Git subprocess in binary mode without a shell."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            shell=False,
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) == 206:
            raise RuntimeError(
                "git command failed because the argument list or path length exceeded OS limits."
            ) from exc
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git command timed out while inspecting repository.") from exc

    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(err or f"git {' '.join(args)} failed with exit code {proc.returncode}.")
    return proc


def run_git_text(
    repo_dir: str | Path,
    args: Sequence[str],
    *,
    stdin_text: str | None = None,
    check: bool = True,
    timeout: int = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> str:
    """Execute a read-only Git subprocess and decode stdout as UTF-8 with replacement."""
    stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
    proc = run_git_bytes(
        repo_dir,
        args,
        stdin_bytes=stdin_bytes,
        check=check,
        timeout=timeout,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def _chunk_paths_for_argv(
    paths: Sequence[str],
    *,
    max_items: int = _LS_TREE_PATH_CHUNK_SIZE,
    max_chars: int = _LS_TREE_MAX_CHUNK_CHARS,
) -> list[list[str]]:
    """Split pathspecs by both count and character budget to avoid Windows argv overflow."""
    chunks: list[list[str]] = []
    current: list[str] = []
    current_chars = 0
    for path in paths:
        item_cost = len(path) + 3  # Account for spacing/quoting overhead in CreateProcess.
        if current and (len(current) >= max_items or current_chars + item_cost > max_chars):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(path)
        current_chars += item_cost
    if current:
        chunks.append(current)
    return chunks


def _cat_file_batch_read(
    repo_dir: Path,
    entries: Sequence[tuple[str, str]],
    *,
    max_blob_bytes: int,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    timeout: int = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Read pre-filtered blob SHAs in one binary-safe `git cat-file --batch` call."""
    if not entries:
        return {}
    stdin_payload = b"\n".join(sha.encode("ascii") for _, sha in entries) + b"\n"
    proc = run_git_bytes(
        repo_dir,
        ["cat-file", "--batch"],
        stdin_bytes=stdin_payload,
        timeout=timeout,
    )
    out = proc.stdout
    pos = 0
    total_read = 0
    contents: dict[str, str] = {}
    for rel_path, _ in entries:
        nl = out.find(b"\n", pos)
        if nl == -1:
            break
        header = out[pos:nl].decode("ascii", errors="replace")
        pos = nl + 1
        parts = header.split()
        if len(parts) < 3 or parts[1] == "missing":
            continue
        try:
            size = int(parts[2])
        except ValueError:
            continue
        blob = out[pos : pos + size]
        pos += size + 1
        if size <= max_blob_bytes and total_read + size <= max_total_bytes:
            contents[rel_path] = blob.decode("utf-8", errors="replace")
            total_read += size
    return contents


def read_blobs_by_sha_size_bounded(
    repo_root: str | Path,
    entries: Sequence[tuple[str, str]],
    *,
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    timeout: int = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Pre-filter blob SHAs with `cat-file --batch-check` before reading content."""
    if max_blob_bytes < 0 or max_total_bytes < 0 or max_files < 0:
        raise ValueError("max_blob_bytes, max_total_bytes, and max_files must be non-negative.")
    if not entries or max_files == 0 or max_total_bytes == 0:
        return {}

    repo_dir = Path(repo_root)
    valid_entries = [
        (rel_path, sha)
        for rel_path, sha in entries
        if isinstance(sha, str) and _HEX_SHA_RE.fullmatch(sha)
    ]
    if not valid_entries:
        return {}
    stdin_payload = b"\n".join(sha.encode("ascii") for _, sha in valid_entries) + b"\n"
    check_proc = run_git_bytes(
        repo_dir,
        ["cat-file", "--batch-check"],
        stdin_bytes=stdin_payload,
        check=False,
        timeout=timeout,
    )
    if check_proc.returncode != 0 or not check_proc.stdout:
        return {}

    surviving: list[tuple[str, str]] = []
    total_bytes = 0
    lines = check_proc.stdout.decode("ascii", errors="replace").splitlines()
    for (rel_path, sha), line in zip(valid_entries, lines):
        parts = line.split()
        if len(parts) < 3 or parts[1] != "blob":
            continue
        if not parts[2].isdigit():
            continue
        blob_size = int(parts[2])
        if blob_size > max_blob_bytes:
            continue
        if total_bytes + blob_size > max_total_bytes:
            break
        surviving.append((rel_path, sha))
        total_bytes += blob_size
        if len(surviving) >= max_files:
            break

    return _cat_file_batch_read(
        repo_dir,
        surviving,
        max_blob_bytes=max_blob_bytes,
        max_total_bytes=max_total_bytes,
        timeout=timeout,
    )


def read_blobs_size_bounded(
    repo_root: str | Path,
    ref: str,
    paths: Sequence[str] | None = None,
    *,
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    path_filter: Callable[[str], bool] | None = None,
    timeout: int = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Inspect blob sizes with `git ls-tree -r -l -z` and skip oversized blobs before `cat-file`.

    Any entry exceeding ``max_blob_bytes``, cumulative ``max_total_bytes``, or
    non-blob entries (symlinks, trees, submodules) are filtered out before
    ``git cat-file --batch`` is ever invoked.
    """
    clean_ref = validate_git_ref(ref)
    if max_blob_bytes < 0 or max_total_bytes < 0 or max_files < 0:
        raise ValueError("max_blob_bytes, max_total_bytes, and max_files must be non-negative.")

    wanted: list[str] | None = None
    wanted_set: set[str] | None = None
    if paths is not None:
        validated = sorted({validate_repo_relative_path(p) for p in paths})
        if not validated:
            return {}
        wanted = validated
        wanted_set = set(validated)

    if max_files == 0 or max_total_bytes == 0:
        return {}

    repo_dir = Path(repo_root)
    raw_chunks: list[bytes] = []
    if wanted is None:
        proc = run_git_bytes(
            repo_dir,
            ["ls-tree", "-r", "-l", "-z", clean_ref],
            check=False,
            timeout=timeout,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        raw_chunks.append(proc.stdout)
    else:
        for chunk in _chunk_paths_for_argv(wanted):
            proc = run_git_bytes(
                repo_dir,
                ["ls-tree", "-r", "-l", "-z", clean_ref, "--", *chunk],
                check=False,
                timeout=timeout,
            )
            if proc.returncode == 0 and proc.stdout:
                raw_chunks.append(proc.stdout)

    entries_by_path: dict[str, tuple[str, int]] = {}
    for stdout_blob in raw_chunks:
        for record in stdout_blob.split(b"\x00"):
            if not record or b"\t" not in record:
                continue
            meta_b, path_b = record.split(b"\t", 1)
            meta = meta_b.decode("ascii", errors="replace").split()
            if len(meta) < 4:
                continue
            mode, obj_type, sha, size_str = meta[0], meta[1], meta[2], meta[3]
            if mode == "120000" or mode == "160000" or obj_type != "blob":
                continue
            if not _HEX_SHA_RE.fullmatch(sha):
                continue
            if size_str == "-" or not size_str.isdigit():
                continue
            blob_size = int(size_str)
            if blob_size > max_blob_bytes:
                continue
            rel_path = normalize_repo_path(path_b.decode("utf-8", errors="replace"))
            if not rel_path or rel_path in entries_by_path:
                continue
            # Reject directory-expanded children when exact paths were requested.
            if wanted_set is not None and rel_path not in wanted_set:
                continue
            if path_filter is not None and not path_filter(rel_path):
                continue
            entries_by_path[rel_path] = (sha, blob_size)

    if not entries_by_path:
        return {}

    surviving: list[tuple[str, str]] = []
    total_bytes = 0
    for rel_path, (sha, blob_size) in sorted(entries_by_path.items()):
        if len(surviving) >= max_files:
            break
        if total_bytes + blob_size > max_total_bytes:
            break
        surviving.append((rel_path, sha))
        total_bytes += blob_size

    if not surviving:
        return {}

    return _cat_file_batch_read(
        repo_dir,
        surviving,
        max_blob_bytes=max_blob_bytes,
        max_total_bytes=max_total_bytes,
        timeout=timeout,
    )


__all__ = [
    "DEFAULT_GIT_TIMEOUT_SECONDS",
    "DEFAULT_MAX_BLOB_BYTES",
    "DEFAULT_MAX_FILES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "normalize_repo_path",
    "read_blobs_by_sha_size_bounded",
    "read_blobs_size_bounded",
    "run_git_bytes",
    "run_git_text",
    "validate_git_ref",
    "validate_repo_relative_path",
]
