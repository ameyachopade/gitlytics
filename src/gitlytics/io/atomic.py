# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Atomic file writes and cross-platform advisory CSV locking."""

from __future__ import annotations

import contextlib
import csv
import json
import os
import tempfile
import time
from pathlib import Path


def _write_json_safely(path: str, payload) -> None:
    """Write a JSON payload atomically via a temp file in the target folder."""
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise ValueError(f"Refusing to write JSON through symlink: {path}")
    target = raw_target.parent.resolve() / raw_target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp_json_", suffix=".json", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        os.replace(tmp_path, target)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(val):
    """Neutralize spreadsheet formula prefixes in string CSV cells without altering numbers."""
    if not isinstance(val, str) or not val:
        return val
    stripped = val.lstrip(" \t\r\n")
    if val[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in _CSV_FORMULA_PREFIXES):
        # Preserve plain negative numeric strings (e.g. "-42", "-3.14") unchanged.
        try:
            float(val.strip())
            if val[0] == "-":
                return val
        except ValueError:
            pass
        return "'" + val
    return val


def _write_rows_csv_safely(path: str, rows: list[dict]) -> None:
    """Write tidy row dicts to CSV atomically without requiring pandas."""
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise ValueError(f"Refusing to write CSV through symlink: {path}")
    target = raw_target.parent.resolve() / raw_target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp_csv_", suffix=".csv", dir=target.parent
    )
    try:
        fieldnames = list(dict.fromkeys(k for row in rows for k in row.keys()))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            if fieldnames:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                for row in rows:
                    writer.writerow(
                        {
                            col: (
                                ""
                                if row.get(col) is None
                                else sanitize_csv_cell(row.get(col))
                            )
                            for col in fieldnames
                        }
                    )
        os.replace(tmp_path, target)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _write_csv_safely(path: str, df) -> None:
    """Write a DataFrame to CSV atomically so interrupted writes never truncate output."""
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise ValueError(f"Refusing to write CSV through symlink: {path}")
    target = raw_target.parent.resolve() / raw_target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp_csv_", suffix=".csv", dir=target.parent
    )
    os.close(fd)
    try:
        safe_df = df.copy()
        for col in safe_df.columns:
            if safe_df[col].dtype == object or str(safe_df[col].dtype) == "string":
                safe_df[col] = safe_df[col].map(sanitize_csv_cell)
        safe_df.to_csv(tmp_path, index=False)
        os.replace(tmp_path, target)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


@contextlib.contextmanager
def _csv_lock(csv_path: str, timeout: float = 30.0):
    """Hold a cross-platform advisory lock around a CSV read-modify-write cycle."""
    lock_path = os.path.abspath(csv_path) + ".lock"
    if os.path.islink(lock_path):
        raise ValueError(f"Refusing to open symlinked CSV lock file: {lock_path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o644)
    locked = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for CSV lock: {lock_path}")
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
