# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline CSV traffic vault inspection, dry-run repair planning, and atomic recovery."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from gitlytics.io.rows import _LEGACY_COLUMN_MAP, _NUMERIC_COLUMNS, normalize_field

_VAULT_CSV_RE = re.compile(r"^traffic_\d{4}(?:-\d{2})?\.csv$")
_LOCK_FILENAME = ".gitlytics-vault.lock"
_MANIFEST_FILENAME = "manifest.json"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CANONICAL_BASE_COLUMNS = (
    "repository",
    "date",
    "views",
    "unique_visitors",
    "clones",
    "unique_cloners",
    "stars",
    "forks",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _escape_csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _parse_iso_date(raw: Any) -> date | None:
    text = str(raw or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_non_negative_int(raw: Any) -> tuple[bool, int | None]:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return True, None
    cleaned = text.replace(",", "")
    try:
        val = int(cleaned)
    except ValueError:
        return False, None
    if val < 0:
        return False, None
    return True, val


def _validate_contained_child(root_resolved: Path, candidate: Path) -> None:
    if candidate.is_symlink():
        raise ValueError(f"Refusing symlink inside vault: {candidate}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Refusing path outside vault root {root_resolved}: {candidate}")


def _validate_destination(root_resolved: Path, dest: Path, *, label: str) -> Path:
    if dest.is_symlink():
        raise ValueError(f"Refusing symlink {label} destination: {dest}")
    dest_resolved = dest.expanduser().resolve()
    if dest_resolved == root_resolved or dest_resolved.is_relative_to(root_resolved):
        raise ValueError(f"Refusing {label} destination inside vault root {root_resolved}: {dest}")
    if root_resolved.is_relative_to(dest_resolved):
        raise ValueError(f"Refusing {label} destination enclosing vault root {root_resolved}: {dest}")
    return dest_resolved


def _acquire_vault_lock(root_resolved: Path) -> Path:
    lock_path = root_resolved / _LOCK_FILENAME
    if lock_path.is_symlink():
        raise ValueError(f"Refusing symlink lock file: {lock_path}")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(lock_path), flags)
    except FileExistsError as exc:
        raise RuntimeError(
            f"Vault lock already held at {lock_path}; another maintenance operation may be running."
        ) from exc
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"pid={os.getpid()}\n")
    return lock_path


def _release_vault_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _list_vault_csvs(root_resolved: Path) -> list[Path]:
    files: list[Path] = []
    for entry in sorted(root_resolved.iterdir(), key=lambda p: p.name):
        if not _VAULT_CSV_RE.match(entry.name):
            continue
        _validate_contained_child(root_resolved, entry)
        if entry.is_file():
            files.append(entry)
    return files


def _analyze_csv_file(csv_path: Path) -> dict[str, Any]:
    raw_bytes = csv_path.read_bytes()
    file_sha = _sha256_bytes(raw_bytes)
    text = raw_bytes.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        raw_headers = next(reader)
    except StopIteration:
        return {
            "name": csv_path.name,
            "sha256": file_sha,
            "size_bytes": len(raw_bytes),
            "schema": "unsupported",
            "raw_headers": [],
            "canonical_headers": [],
            "row_count": 0,
            "valid_row_count": 0,
            "invalid_rows": [],
            "identical_duplicates": [],
            "conflicts": [],
            "parsed_rows": [],
            "needs_schema_migration": False,
        }

    norm_headers = [normalize_field(h) for h in raw_headers]
    canonical_headers: list[str] = []
    for norm in norm_headers:
        mapped = _LEGACY_COLUMN_MAP.get(norm, norm)
        if mapped == "timestamp":
            mapped = "date"
        canonical_headers.append(mapped)

    has_repo = "repository" in canonical_headers
    has_date = "date" in canonical_headers
    if not (has_repo and has_date):
        schema = "unsupported"
        needs_migration = False
    else:
        needs_migration = any(
            raw != canon for raw, canon in zip(raw_headers, canonical_headers)
        )
        schema = "legacy" if needs_migration else "canonical"

    # Deduplicate canonical header order while preserving extra columns.
    unique_canonical_headers = list(dict.fromkeys(canonical_headers))
    invalid_rows: list[dict[str, Any]] = []
    parsed_rows: list[dict[str, Any]] = []

    for row_num, raw_row in enumerate(reader, start=2):
        if not raw_row or all(not cell.strip() for cell in raw_row):
            continue
        row_dict: dict[str, str] = {}
        for idx, canon in enumerate(canonical_headers):
            val = raw_row[idx].strip() if idx < len(raw_row) else ""
            if canon not in row_dict or (not row_dict[canon] and val):
                row_dict[canon] = val

        repo = row_dict.get("repository", "").strip()
        day = _parse_iso_date(row_dict.get("date"))
        reasons: list[str] = []
        if not repo:
            reasons.append("missing_repository")
        if day is None:
            reasons.append("invalid_date")
        for col in _NUMERIC_COLUMNS:
            if col in row_dict:
                ok_num, _ = _parse_non_negative_int(row_dict[col])
                if not ok_num:
                    reasons.append(f"invalid_numeric:{col}")

        if reasons:
            invalid_rows.append(
                {
                    "file": csv_path.name,
                    "line": row_num,
                    "reasons": reasons,
                    "raw": row_dict,
                }
            )
            continue

        assert day is not None
        row_dict["date"] = day.isoformat()
        parsed_rows.append({"line": row_num, "row": row_dict})

    # Distinguish identical duplicates vs conflicting observations per (repository, date).
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in parsed_rows:
        r = item["row"]
        key = (r["repository"], r["date"])
        by_key.setdefault(key, []).append(item)

    identical_duplicates: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for (repo, day_str), group in sorted(by_key.items()):
        if len(group) <= 1:
            continue
        seen_signatures: dict[str, int] = {}
        distinct_rows: list[dict[str, str]] = []
        for entry in group:
            sig = json.dumps(entry["row"], sort_keys=True, separators=(",", ":"))
            if sig in seen_signatures:
                identical_duplicates.append(
                    {
                        "file": csv_path.name,
                        "repository": repo,
                        "date": day_str,
                        "line": entry["line"],
                    }
                )
            else:
                seen_signatures[sig] = entry["line"]
                distinct_rows.append(entry["row"])
        if len(distinct_rows) > 1:
            conflicts.append(
                {
                    "file": csv_path.name,
                    "repository": repo,
                    "date": day_str,
                    "observations": distinct_rows,
                }
            )

    return {
        "name": csv_path.name,
        "sha256": file_sha,
        "size_bytes": len(raw_bytes),
        "schema": schema,
        "raw_headers": raw_headers,
        "canonical_headers": unique_canonical_headers,
        "row_count": len(parsed_rows) + len(invalid_rows),
        "valid_row_count": len(parsed_rows),
        "invalid_rows": invalid_rows,
        "identical_duplicates": identical_duplicates,
        "conflicts": conflicts,
        "parsed_rows": parsed_rows,
        "needs_schema_migration": needs_migration,
    }


def inspect_vault(root: Path) -> dict[str, Any]:
    """Inspect a CSV traffic vault read-only without mutating or interpolating dates."""
    root_path = Path(root).expanduser()
    if not root_path.exists():
        return {
            "root": str(root_path),
            "exists": False,
            "status": "missing",
            "file_count": 0,
            "total_rows": 0,
            "valid_rows": 0,
            "files": [],
            "invalid_rows": [],
            "identical_duplicates": [],
            "conflicting_observations": [],
            "missing_dates": {},
            "repositories": {},
        }
    if root_path.is_symlink():
        raise ValueError(f"Refusing symlink vault root: {root_path}")
    root_resolved = root_path.resolve()
    if not root_resolved.is_dir():
        raise ValueError(f"Vault root is not a directory: {root_resolved}")

    csv_files = _list_vault_csvs(root_resolved)
    files_out: list[dict[str, Any]] = []
    all_invalid: list[dict[str, Any]] = []
    all_dups: list[dict[str, Any]] = []
    all_conflicts: list[dict[str, Any]] = []
    repo_dates: dict[str, set[date]] = {}
    total_rows = 0
    valid_rows = 0

    for csv_path in csv_files:
        info = _analyze_csv_file(csv_path)
        total_rows += info["row_count"]
        valid_rows += info["valid_row_count"]
        all_invalid.extend(info["invalid_rows"])
        all_dups.extend(info["identical_duplicates"])
        all_conflicts.extend(info["conflicts"])
        for entry in info["parsed_rows"]:
            r = entry["row"]
            d = _parse_iso_date(r["date"])
            if d is not None:
                repo_dates.setdefault(r["repository"], set()).add(d)
        files_out.append(
            {
                "name": info["name"],
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "schema": info["schema"],
                "raw_headers": info["raw_headers"],
                "canonical_headers": info["canonical_headers"],
                "row_count": info["row_count"],
                "valid_row_count": info["valid_row_count"],
                "invalid_row_count": len(info["invalid_rows"]),
                "identical_duplicate_count": len(info["identical_duplicates"]),
                "conflict_count": len(info["conflicts"]),
                "needs_schema_migration": info["needs_schema_migration"],
            }
        )

    missing_dates: dict[str, list[str]] = {}
    repositories: dict[str, dict[str, Any]] = {}
    for repo, dates_set in sorted(repo_dates.items()):
        ordered = sorted(dates_set)
        earliest, latest = ordered[0], ordered[-1]
        missing: list[str] = []
        cursor = earliest
        while cursor <= latest:
            if cursor not in dates_set:
                missing.append(cursor.isoformat())
            cursor += timedelta(days=1)
        if missing:
            missing_dates[repo] = missing
        repositories[repo] = {
            "earliest_date": earliest.isoformat(),
            "latest_date": latest.isoformat(),
            "days_observed": len(ordered),
            "missing_date_count": len(missing),
        }

    needs_attention = bool(
        all_invalid
        or all_dups
        or all_conflicts
        or any(f["schema"] != "canonical" for f in files_out)
    )
    return {
        "root": str(root_resolved),
        "exists": True,
        "status": "needs_attention" if needs_attention else "ok",
        "file_count": len(files_out),
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "files": files_out,
        "invalid_rows": all_invalid,
        "identical_duplicates": all_dups,
        "conflicting_observations": all_conflicts,
        "missing_dates": missing_dates,
        "repositories": repositories,
    }


def _render_repaired_csv(info: dict[str, Any]) -> tuple[bytes, int]:
    """Build repaired CSV bytes: dedupe identical rows, preserve conflicts, never fabricate dates."""
    headers = list(info["canonical_headers"])
    seen_exact: set[str] = set()
    kept_rows: list[dict[str, str]] = []
    for entry in info["parsed_rows"]:
        row = entry["row"]
        sig = json.dumps(row, sort_keys=True, separators=(",", ":"))
        if sig in seen_exact:
            continue
        seen_exact.add(sig)
        kept_rows.append(row)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in kept_rows:
        writer.writerow([_escape_csv_cell(row.get(col, "")) for col in headers])
    return buf.getvalue().encode("utf-8"), len(kept_rows)


def plan_repair(root: Path) -> dict[str, Any]:
    """Compute a pure read-only repair plan and digest without mutating source files."""
    inspection = inspect_vault(root)
    if not inspection["exists"]:
        digest = _sha256_bytes(b"empty-vault")
        return {
            "root": inspection["root"],
            "plan_digest": digest,
            "needs_repair": False,
            "files": [],
            "dedupe_identical": [],
            "conflicts_for_review": [],
            "invalid_rows": [],
            "missing_dates": {},
        }

    root_resolved = Path(inspection["root"])
    file_plans: list[dict[str, Any]] = []
    for fmeta in inspection["files"]:
        csv_path = root_resolved / fmeta["name"]
        info = _analyze_csv_file(csv_path)
        file_needs_repair = bool(
            info["schema"] in ("canonical", "legacy")
            and (
                len(info["identical_duplicates"]) > 0
                or info["needs_schema_migration"]
                or len(info["invalid_rows"]) > 0
            )
        )
        planned_rows = info["valid_row_count"] - len(info["identical_duplicates"])
        file_plans.append(
            {
                "name": info["name"],
                "before_sha256": info["sha256"],
                "schema": info["schema"],
                "needs_repair": file_needs_repair,
                "dedupe_identical_count": len(info["identical_duplicates"]),
                "conflicts_preserved_count": len(info["conflicts"]),
                "invalid_rows_count": len(info["invalid_rows"]),
                "planned_row_count": planned_rows,
            }
        )

    needs_repair = any(fp["needs_repair"] for fp in file_plans)
    digest_payload = json.dumps(
        {
            "files": [
                {
                    "name": fp["name"],
                    "before_sha256": fp["before_sha256"],
                    "needs_repair": fp["needs_repair"],
                    "dedupe_identical_count": fp["dedupe_identical_count"],
                    "planned_row_count": fp["planned_row_count"],
                }
                for fp in file_plans
            ]
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return {
        "root": str(root_resolved),
        "plan_digest": _sha256_bytes(digest_payload),
        "needs_repair": needs_repair,
        "files": file_plans,
        "dedupe_identical": inspection["identical_duplicates"],
        "conflicts_for_review": inspection["conflicting_observations"],
        "invalid_rows": inspection["invalid_rows"],
        "missing_dates": inspection["missing_dates"],
    }


def _atomic_write_bytes(target: Path, data: bytes, *, prefix: str = ".gitlytics-tmp-") -> None:
    if target.is_symlink():
        raise ValueError(f"Refusing symlink target file: {target}")
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if target.is_symlink():
            raise ValueError(f"Refusing symlink target file: {target}")
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_manifest_entry_name(name: Any) -> str:
    if not isinstance(name, str) or not _VAULT_CSV_RE.fullmatch(name):
        raise ValueError(f"Invalid vault CSV filename in manifest: {name!r}")
    return name


def _backup_files_verified(
    root_resolved: Path,
    csv_files: list[Path],
    backup_resolved: Path,
) -> dict[str, Any]:
    backup_resolved.mkdir(parents=True, exist_ok=True)
    manifest_files: list[dict[str, Any]] = []
    for src in csv_files:
        src_sha = _sha256_file(src)
        dst = backup_resolved / src.name
        if dst.is_symlink():
            raise ValueError(f"Refusing symlink backup file: {dst}")
        shutil.copy2(src, dst)
        dst_sha = _sha256_file(dst)
        if dst_sha != src_sha:
            raise OSError(f"Backup checksum verification failed for {src.name}.")
        manifest_files.append(
            {
                "name": src.name,
                "sha256": dst_sha,
                "size_bytes": dst.stat().st_size,
            }
        )
    manifest = {
        "source_root": str(root_resolved),
        "file_count": len(manifest_files),
        "files": manifest_files,
    }
    manifest_path = backup_resolved / _MANIFEST_FILENAME
    _atomic_write_bytes(
        manifest_path,
        (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        prefix=".gitlytics-manifest-",
    )
    return manifest


def _check_disk_space(target_dir: Path, required_bytes: int, min_free_bytes: int | None = None) -> None:
    check_dir = target_dir if target_dir.exists() else target_dir.parent
    usage = shutil.disk_usage(str(check_dir))
    needed = max(required_bytes * 3, min_free_bytes or 0)
    if usage.free < needed:
        raise OSError(
            f"Insufficient free disk space at {check_dir} (free={usage.free}, needed={needed})."
        )


def apply_repair(
    root: Path,
    plan_digest: str,
    backup: Path,
    *,
    dry_run: bool = False,
    _inject_failure: Callable[[str, Path], None] | None = None,
    min_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Apply a verified repair plan with mandatory pre-mutation backup and atomic rollback."""
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError(f"Refusing symlink vault root: {root_path}")
    backup_path = Path(backup).expanduser()
    if backup_path.is_symlink():
        raise ValueError(f"Refusing symlink backup destination: {backup_path}")
    root_resolved = root_path.resolve()
    backup_resolved = _validate_destination(root_resolved, backup_path, label="backup")

    current_plan = plan_repair(root_resolved)
    if current_plan["plan_digest"] != plan_digest:
        raise ValueError(
            "Stale plan_digest: vault contents changed since plan_repair(); refusing to mutate."
        )

    if dry_run:
        return {
            "status": "preview",
            "plan_digest": plan_digest,
            "needs_repair": current_plan["needs_repair"],
            "changed_files": [fp["name"] for fp in current_plan["files"] if fp["needs_repair"]],
            "conflicts_for_review": current_plan["conflicts_for_review"],
            "missing_dates": current_plan["missing_dates"],
        }

    if not current_plan["needs_repair"]:
        return {
            "status": "unchanged",
            "plan_digest": plan_digest,
            "changed_files": [],
            "conflicts_for_review": current_plan["conflicts_for_review"],
            "missing_dates": current_plan["missing_dates"],
        }

    lock_path = _acquire_vault_lock(root_resolved)
    staged_paths: list[tuple[Path, Path, int]] = []
    replaced_files: list[str] = []
    try:
        csv_files = _list_vault_csvs(root_resolved)
        total_bytes = sum(p.stat().st_size for p in csv_files)
        _check_disk_space(root_resolved, total_bytes, min_free_bytes=min_free_bytes)
        _check_disk_space(backup_resolved, total_bytes, min_free_bytes=min_free_bytes)

        manifest = _backup_files_verified(root_resolved, csv_files, backup_resolved)

        # Stage beside destination and validate row counts & schema before replacing.
        plan_by_name = {fp["name"]: fp for fp in current_plan["files"]}
        for src in csv_files:
            fp = plan_by_name.get(src.name)
            if not fp or not fp["needs_repair"]:
                continue
            info = _analyze_csv_file(src)
            repaired_bytes, expected_rows = _render_repaired_csv(info)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".gitlytics-stage-{src.stem}-",
                suffix=".tmp",
                dir=str(root_resolved),
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(repaired_bytes)
                handle.flush()
                os.fsync(handle.fileno())

            # Validate staged file parses cleanly and matches expected row count.
            staged_check = _analyze_csv_file(tmp_path)
            if staged_check["schema"] != "canonical" or staged_check["valid_row_count"] != expected_rows:
                tmp_path.unlink(missing_ok=True)
                raise ValueError(f"Staged validation failed for {src.name}.")
            if _inject_failure is not None:
                _inject_failure("stage", src)
            staged_paths.append((tmp_path, src, expected_rows))

        # Replace atomically with reversible rollback from verified backup on any failure.
        for tmp_path, target_path, _ in staged_paths:
            if _inject_failure is not None:
                _inject_failure("replace", target_path)
            os.replace(tmp_path, target_path)
            replaced_files.append(target_path.name)

        return {
            "status": "applied",
            "plan_digest": plan_digest,
            "backup_dir": str(backup_resolved),
            "backup_manifest": manifest,
            "changed_files": replaced_files,
            "conflicts_for_review": current_plan["conflicts_for_review"],
            "missing_dates": current_plan["missing_dates"],
        }
    except Exception:
        # Roll back any already-replaced files atomically from the verified backup.
        for name in replaced_files:
            bak_file = backup_resolved / name
            dst_file = root_resolved / name
            if bak_file.is_symlink() or dst_file.is_symlink():
                continue
            try:
                _validate_contained_child(root_resolved, dst_file)
                if bak_file.is_file():
                    _atomic_write_bytes(
                        dst_file,
                        bak_file.read_bytes(),
                        prefix=".gitlytics-rollback-",
                    )
            except (ValueError, OSError):
                pass
        for tmp_path, _, _ in staged_paths:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        _release_vault_lock(lock_path)


def backup_vault(root: Path, destination: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Create a checksum-verified backup of the CSV vault (preview by default)."""
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError(f"Refusing symlink vault root: {root_path}")
    dest_path = Path(destination).expanduser()
    if dest_path.is_symlink():
        raise ValueError(f"Refusing symlink backup destination: {dest_path}")
    root_resolved = root_path.resolve()
    dest_resolved = _validate_destination(root_resolved, dest_path, label="backup")
    csv_files = _list_vault_csvs(root_resolved)
    if dry_run:
        return {
            "status": "preview",
            "root": str(root_resolved),
            "destination": str(dest_resolved),
            "files": [p.name for p in csv_files],
        }
    manifest = _backup_files_verified(root_resolved, csv_files, dest_resolved)
    return {
        "status": "backed_up",
        "root": str(root_resolved),
        "destination": str(dest_resolved),
        "manifest": manifest,
    }


def restore_vault(root: Path, backup: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Restore a CSV vault from a manifest-verified backup directory (preview by default)."""
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError(f"Refusing symlink vault root: {root_path}")
    backup_path = Path(backup).expanduser()
    if backup_path.is_symlink():
        raise ValueError(f"Refusing symlink backup source: {backup_path}")
    root_resolved = root_path.resolve()
    backup_resolved = _validate_destination(root_resolved, backup_path, label="backup")
    manifest_path = backup_resolved / _MANIFEST_FILENAME
    if manifest_path.is_symlink():
        raise ValueError(f"Refusing symlink backup manifest: {manifest_path}")
    if not manifest_path.is_file():
        raise ValueError(f"Backup manifest not found at {manifest_path}.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("files") or []
    validated_entries: list[tuple[str, str, Path]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid manifest entry format; expected an object.")
        name = _validate_manifest_entry_name(entry.get("name"))
        src = backup_resolved / name
        _validate_contained_child(backup_resolved, src)
        if not src.is_file():
            raise ValueError(f"Backup file missing: {src}")
        expected_sha = str(entry.get("sha256") or "")
        if _sha256_file(src) != expected_sha:
            raise ValueError(f"Backup checksum mismatch for {name}; aborting restore.")
        validated_entries.append((name, expected_sha, src))

    if dry_run:
        return {
            "status": "preview",
            "root": str(root_resolved),
            "backup": str(backup_resolved),
            "files": [name for name, _, _ in validated_entries],
        }

    root_resolved.mkdir(parents=True, exist_ok=True)
    lock_path = _acquire_vault_lock(root_resolved)
    try:
        restored: list[str] = []
        for name, _, src in validated_entries:
            _validate_contained_child(backup_resolved, src)
            dst = root_resolved / name
            _validate_contained_child(root_resolved, dst)
            _atomic_write_bytes(dst, src.read_bytes(), prefix=".gitlytics-restore-")
            restored.append(name)
        return {
            "status": "restored",
            "root": str(root_resolved),
            "backup": str(backup_resolved),
            "restored_files": restored,
        }
    finally:
        _release_vault_lock(lock_path)


def export_vault(root: Path, destination: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Export verified vault CSVs and manifest to an explicit destination (preview by default)."""
    res = backup_vault(root, destination, dry_run=dry_run)
    if res["status"] == "backed_up":
        res["status"] = "exported"
    return res


def import_vault(
    root: Path,
    source: Path,
    *,
    dry_run: bool = True,
    backup: Path | None = None,
) -> dict[str, Any]:
    """Import verified CSV archives from an explicit source directory (preview by default)."""
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError(f"Refusing symlink vault root: {root_path}")
    source_path = Path(source).expanduser()
    if source_path.is_symlink():
        raise ValueError(f"Refusing symlink import source: {source_path}")
    source_resolved = source_path.resolve()
    if not source_resolved.is_dir():
        raise ValueError(f"Import source directory not found: {source_resolved}")
    root_resolved_preview = root_path.resolve()
    if (
        source_resolved == root_resolved_preview
        or source_resolved.is_relative_to(root_resolved_preview)
        or root_resolved_preview.is_relative_to(source_resolved)
    ):
        raise ValueError(
            f"Refusing import source overlapping vault root {root_resolved_preview}: {source_resolved}"
        )
    source_csvs = _list_vault_csvs(source_resolved)
    if dry_run:
        return {
            "status": "preview",
            "root": str(root_path),
            "source": str(source_resolved),
            "files": [p.name for p in source_csvs],
        }

    root_path.mkdir(parents=True, exist_ok=True)
    root_resolved = root_path.resolve()
    lock_path = _acquire_vault_lock(root_resolved)
    try:
        existing_csvs = _list_vault_csvs(root_resolved)
        existing_names = {p.name for p in existing_csvs}
        would_overwrite = any(src.name in existing_names for src in source_csvs)
        if would_overwrite and backup is None:
            raise ValueError(
                "Refusing to overwrite existing vault CSV(s) without an explicit backup destination."
            )
        if backup is not None and existing_csvs:
            backup_path = Path(backup).expanduser()
            if backup_path.is_symlink():
                raise ValueError(f"Refusing symlink backup destination: {backup_path}")
            backup_resolved = _validate_destination(root_resolved, backup_path, label="backup")
            _backup_files_verified(root_resolved, existing_csvs, backup_resolved)

        imported: list[str] = []
        for src in source_csvs:
            _validate_contained_child(source_resolved, src)
            dst = root_resolved / src.name
            _validate_contained_child(root_resolved, dst)
            _atomic_write_bytes(dst, src.read_bytes(), prefix=".gitlytics-import-")
            imported.append(src.name)
        return {
            "status": "imported",
            "root": str(root_resolved),
            "source": str(source_resolved),
            "imported_files": imported,
        }
    finally:
        _release_vault_lock(lock_path)


def migrate_vault(
    root: Path,
    *,
    dry_run: bool = True,
    backup: Path | None = None,
) -> dict[str, Any]:
    """Upgrade legacy CSV headers to canonical headers using the verified repair pipeline."""
    plan = plan_repair(root)
    if dry_run:
        return {
            "status": "preview",
            "plan_digest": plan["plan_digest"],
            "needs_migration": plan["needs_repair"],
            "files": [fp["name"] for fp in plan["files"] if fp["needs_repair"]],
        }
    if backup is None:
        raise ValueError("An explicit backup path is required to apply vault migration.")
    return apply_repair(root, plan["plan_digest"], backup, dry_run=False)


__all__ = [
    "apply_repair",
    "backup_vault",
    "export_vault",
    "import_vault",
    "inspect_vault",
    "migrate_vault",
    "plan_repair",
    "restore_vault",
]
