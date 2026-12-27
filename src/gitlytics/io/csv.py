# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""CSV header normalization, schema evolution, upload parsing, and date parsing."""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

from .payloads import _coerce_numeric_columns, _require_pandas, _to_bool
from .rows import (
    _LEGACY_COLUMN_MAP,
    MAX_CSV_FILE_BYTES,
    MAX_CSV_ROWS,
    merge_schema as _merge_schema,
    normalize_field as _normalize_field,
)

logger = logging.getLogger(__name__)


def _parse_date_column(series):
    """Parse mixed date formats safely so valid rows are never turned into NaT."""
    pd = _require_pandas()

    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except (ValueError, TypeError):
        return pd.to_datetime(series, errors="coerce")


def normalize_csv_dataframe(df):
    """Normalize CSV headers to canonical lowercase names and coalesce duplicates."""
    pd = _require_pandas()

    frame = df.copy()
    frame.columns = [_normalize_field(str(c)) for c in frame.columns]
    frame.columns = [_LEGACY_COLUMN_MAP.get(c, c) for c in frame.columns]

    # Backfill duplicate alias columns so df[col] is always a single Series.
    if frame.columns.duplicated().any():
        deduped = {}
        for col_name in dict.fromkeys(frame.columns):
            matches = frame.loc[:, frame.columns == col_name]
            if matches.shape[1] == 1:
                deduped[col_name] = matches.iloc[:, 0]
            else:
                deduped[col_name] = matches.bfill(axis=1).iloc[:, 0]
        frame = pd.DataFrame(deduped, index=frame.index)

    return frame


# Caps uploaded CSV size in rows and unique repositories to bound memory/CPU work.
_MAX_UPLOAD_ROWS = 50_000
_MAX_UPLOAD_REPOS = 2_000


def read_csv_df(
    path: str | os.PathLike[str],
    *,
    max_file_bytes: int = MAX_CSV_FILE_BYTES,
    max_rows: int = MAX_CSV_ROWS,
    **kwargs,
):
    """Read a local CSV file into a normalized DataFrame with size and row guards."""
    if not isinstance(path, (str, os.PathLike)):
        raise ValueError("CSV path must be a local filesystem path.")
    raw_path = os.fspath(path)
    if not isinstance(raw_path, str) or not raw_path.strip() or "://" in raw_path:
        raise ValueError(f"Refusing non-local CSV path or URI: {path!r}")
    if max_file_bytes is not None and max_file_bytes < 0:
        raise ValueError("max_file_bytes must be non-negative.")
    if max_rows is not None and max_rows < 0:
        raise ValueError("max_rows must be non-negative.")

    pd = _require_pandas()
    file_path = Path(raw_path)

    pre_stat = file_path.stat()
    if not stat.S_ISREG(pre_stat.st_mode):
        raise ValueError(f"CSV path '{file_path}' is not a regular file.")
    if max_file_bytes is not None and pre_stat.st_size > max_file_bytes:
        raise ValueError(
            f"CSV file '{file_path}' ({pre_stat.st_size} bytes) exceeds maximum allowed size "
            f"of {max_file_bytes} bytes."
        )

    with open(file_path, "r", encoding="utf-8-sig", newline="") as handle:
        # Re-verify the opened descriptor via fstat to close pre-open TOCTOU windows.
        fd_stat = os.fstat(handle.fileno())
        if not stat.S_ISREG(fd_stat.st_mode):
            raise ValueError(f"CSV path '{file_path}' is not a regular file.")
        if max_file_bytes is not None and fd_stat.st_size > max_file_bytes:
            raise ValueError(
                f"CSV file '{file_path}' ({fd_stat.st_size} bytes) exceeds maximum allowed size "
                f"of {max_file_bytes} bytes."
            )

        read_kwargs = dict(kwargs)
        user_nrows = read_kwargs.get("nrows")
        if max_rows is not None and (user_nrows is None or user_nrows > max_rows):
            read_kwargs["nrows"] = max_rows + 1
        frame = pd.read_csv(handle, **read_kwargs)

    if max_rows is not None and len(frame) > max_rows:
        raise ValueError(
            f"CSV file '{file_path}' exceeds maximum allowed row count of {max_rows}."
        )
    return normalize_csv_dataframe(frame)


def process_uploaded_csv(uploaded_file):
    """Read an uploaded CSV file and normalize its headers, booleans, and numeric columns."""
    pd = _require_pandas()

    raw_df = normalize_csv_dataframe(
        pd.read_csv(uploaded_file, nrows=_MAX_UPLOAD_ROWS + 1)
    )

    if len(raw_df) > _MAX_UPLOAD_ROWS:
        raise ValueError(f"CSV exceeds maximum allowed row count ({_MAX_UPLOAD_ROWS}).")
    if "repository" not in raw_df.columns:
        raise ValueError("Invalid CSV format: missing 'repository' column")
    if "date" not in raw_df.columns:
        raise ValueError("Invalid CSV format: missing required 'date' column")
    if raw_df["repository"].nunique(dropna=True) > _MAX_UPLOAD_REPOS:
        raise ValueError(
            f"CSV exceeds maximum allowed unique repositories ({_MAX_UPLOAD_REPOS})."
        )

    if "is_private" in raw_df.columns:
        raw_df["is_private"] = raw_df["is_private"].map(_to_bool).astype(bool)

    return _coerce_numeric_columns(raw_df)
