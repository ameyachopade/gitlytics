# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""CLI handler for `gitlytics vault status|verify|backup|restore|import|export|repair|migrate`."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from gitlytics.core.vault_maintenance import (
    apply_repair,
    backup_vault,
    export_vault,
    import_vault,
    inspect_vault,
    migrate_vault,
    plan_repair,
    restore_vault,
)


def _emit(payload: dict[str, Any], *, as_json: bool, out: TextIO) -> None:
    if as_json:
        out.write(json.dumps(payload, indent=2) + "\n")
        return
    status = payload.get("status", "ok")
    out.write(f"vault status: {status}\n")
    for key in ("root", "file_count", "total_rows", "plan_digest", "needs_repair"):
        if key in payload:
            out.write(f"  {key}: {payload[key]}\n")


def handle_vault_command(
    args: Any,
    *,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    """Dispatch `gitlytics vault` subcommands with preview-by-default safety."""
    subcmd = str(getattr(args, "vault_command", "status") or "status").strip().lower()
    data_dir = Path(getattr(args, "data_dir", None) or "./data")
    source = getattr(args, "source", None)
    destination = getattr(args, "destination", None)
    backup = getattr(args, "backup", None)
    plan_digest = getattr(args, "plan_digest", None)
    dry_run_flag = bool(getattr(args, "dry_run", False))
    apply_flag = bool(getattr(args, "apply", False))
    as_json = bool(getattr(args, "as_json", False))

    # Mutating actions default to dry-run preview unless --apply is explicitly passed.
    effective_dry_run = dry_run_flag or (not apply_flag)

    try:
        if subcmd in ("status", "verify"):
            result = inspect_vault(data_dir)
            _emit(result, as_json=as_json, out=out)
            if subcmd == "verify" and result["status"] != "ok":
                return 2
            return 0

        if subcmd == "backup":
            if not destination:
                err.write("Error: --destination is required for `vault backup`.\n")
                return 1
            result = backup_vault(data_dir, Path(destination), dry_run=effective_dry_run)
            _emit(result, as_json=as_json, out=out)
            return 0

        if subcmd == "restore":
            src_backup = backup or source
            if not src_backup:
                err.write("Error: --backup (or --source) is required for `vault restore`.\n")
                return 1
            result = restore_vault(data_dir, Path(src_backup), dry_run=effective_dry_run)
            _emit(result, as_json=as_json, out=out)
            return 0

        if subcmd == "export":
            if not destination:
                err.write("Error: --destination is required for `vault export`.\n")
                return 1
            result = export_vault(data_dir, Path(destination), dry_run=effective_dry_run)
            _emit(result, as_json=as_json, out=out)
            return 0

        if subcmd == "import":
            if not source:
                err.write("Error: --source is required for `vault import`.\n")
                return 1
            result = import_vault(
                data_dir,
                Path(source),
                dry_run=effective_dry_run,
                backup=Path(backup) if backup else None,
            )
            _emit(result, as_json=as_json, out=out)
            return 0

        if subcmd == "repair":
            plan = plan_repair(data_dir)
            if effective_dry_run:
                _emit(plan, as_json=as_json, out=out)
                return 0
            if not backup:
                err.write("Error: --backup is required when applying `vault repair`.\n")
                return 1
            if not plan_digest:
                err.write("Error: --plan-digest is required when applying `vault repair`.\n")
                return 1
            result = apply_repair(data_dir, str(plan_digest), Path(backup), dry_run=False)
            _emit(result, as_json=as_json, out=out)
            return 0

        if subcmd == "migrate":
            result = migrate_vault(
                data_dir,
                dry_run=effective_dry_run,
                backup=Path(backup) if backup else None,
            )
            _emit(result, as_json=as_json, out=out)
            return 0

        err.write(f"Error: Unknown vault subcommand {subcmd!r}.\n")
        return 1
    except (ValueError, RuntimeError, OSError) as exc:
        err.write(f"Error: {exc}\n")
        return 1


__all__ = ["handle_vault_command"]
