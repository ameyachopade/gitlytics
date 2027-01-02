# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for offline CSV vault inspection, dry-run repair planning, atomic recovery, and CLI vault commands."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from gitlytics.cli.vault import handle_vault_command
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


def _write_csv(path: Path, text: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path.read_bytes()


def test_inspect_vault_detects_missing_dates_identical_duplicates_conflicts_and_legacy_headers(tmp_path: Path):
    vault = tmp_path / "vault"
    csv_path = vault / "traffic_2026-01.csv"
    original_bytes = _write_csv(
        csv_path,
        "Repo_Name,Date,Total Views,Unique Visitors,Total Clones,Unique Cloners,Stars,Forks\n"
        "owner/app,2026-01-01,10,5,2,1,100,10\n"
        "owner/app,2026-01-01,10,5,2,1,100,10\n"  # identical duplicate
        "owner/app,2026-01-03,20,8,4,2,101,10\n"  # 2026-01-02 is missing
        "owner/app,2026-01-03,25,9,4,2,101,10\n"  # conflicting observation (different views)
        "owner/app,not-a-date,5,1,0,0,100,10\n",  # invalid row
    )

    report = inspect_vault(vault)
    assert report["exists"] is True
    assert report["file_count"] == 1
    assert report["files"][0]["schema"] == "legacy"
    assert len(report["identical_duplicates"]) == 1
    assert len(report["conflicting_observations"]) == 1
    assert len(report["invalid_rows"]) == 1
    assert report["missing_dates"]["owner/app"] == ["2026-01-02"]
    # Inspection is strictly read-only.
    assert csv_path.read_bytes() == original_bytes


def test_plan_and_apply_repair_preserves_conflicts_and_missing_dates_and_second_repair_is_empty(tmp_path: Path):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    csv_path = vault / "traffic_2026-02.csv"
    original_bytes = _write_csv(
        csv_path,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-02-01,10,5,2,1,100,10\n"
        "owner/app,2026-02-01,10,5,2,1,100,10\n"  # identical duplicate -> deduped
        "owner/app,2026-02-03,20,8,4,2,101,10\n"  # 2026-02-02 missing -> NEVER fabricated
        "owner/app,2026-02-03,30,9,4,2,101,10\n",  # conflict -> PRESERVED for review
    )

    plan = plan_repair(vault)
    assert plan["needs_repair"] is True
    assert len(plan["dedupe_identical"]) == 1
    assert len(plan["conflicts_for_review"]) == 1
    assert plan["missing_dates"]["owner/app"] == ["2026-02-02"]
    # Preview leaves source bytes untouched.
    assert csv_path.read_bytes() == original_bytes

    # Dry-run apply leaves source bytes untouched.
    dry = apply_repair(vault, plan["plan_digest"], backup, dry_run=True)
    assert dry["status"] == "preview"
    assert csv_path.read_bytes() == original_bytes
    assert not backup.exists()

    # Stale digest is refused without touching source.
    with pytest.raises(ValueError, match="digest"):
        apply_repair(vault, "0" * 64, backup, dry_run=False)
    assert csv_path.read_bytes() == original_bytes

    # Real apply backs up, verifies manifest, deduplicates identical rows, keeps conflicts and missing dates intact.
    applied = apply_repair(vault, plan["plan_digest"], backup, dry_run=False)
    assert applied["status"] == "applied"
    assert (backup / "manifest.json").is_file()
    assert (backup / "traffic_2026-02.csv").read_bytes() == original_bytes

    repaired_text = csv_path.read_text(encoding="utf-8")
    # Missing date 2026-02-02 must NEVER be interpolated or filled with zeros.
    assert "2026-02-02" not in repaired_text
    # Both conflicting rows for 2026-02-03 must remain preserved for human review.
    assert repaired_text.count("2026-02-03") == 2
    # Identical duplicate for 2026-02-01 collapsed to 1 row.
    assert repaired_text.count("2026-02-01") == 1

    # Second repair after verified apply produces an empty plan (needs_repair == False).
    plan2 = plan_repair(vault)
    assert plan2["needs_repair"] is False
    assert plan2["dedupe_identical"] == []
    assert len(plan2["conflicts_for_review"]) == 1
    assert plan2["missing_dates"]["owner/app"] == ["2026-02-02"]


def test_apply_repair_rolls_back_all_files_on_injected_mid_replace_failure(tmp_path: Path):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    f1 = vault / "traffic_2026-01.csv"
    f2 = vault / "traffic_2026-02.csv"
    orig1 = _write_csv(
        f1,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n",
    )
    orig2 = _write_csv(
        f2,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-02-01,12,6,2,1,11,1\n"
        "owner/app,2026-02-01,12,6,2,1,11,1\n",
    )

    plan = plan_repair(vault)
    assert plan["needs_repair"] is True

    def _boom(stage: str, target: Path) -> None:
        if stage == "replace" and target.name == "traffic_2026-02.csv":
            raise OSError("Simulated mid-replace disk failure")

    with pytest.raises(OSError, match="Simulated mid-replace"):
        apply_repair(vault, plan["plan_digest"], backup, dry_run=False, _inject_failure=_boom)

    # Every source file must be restored byte-for-byte identical to original_bytes!
    assert f1.read_bytes() == orig1
    assert f2.read_bytes() == orig2
    # Lock file must be cleaned up.
    assert not (vault / ".gitlytics-vault.lock").exists()


def test_apply_repair_refuses_unsafe_backup_destination_and_concurrent_lock(tmp_path: Path):
    vault = tmp_path / "vault"
    f1 = vault / "traffic_2026-01.csv"
    orig1 = _write_csv(
        f1,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n",
    )
    plan = plan_repair(vault)

    # Refuses backup inside the vault itself.
    with pytest.raises(ValueError, match="inside"):
        apply_repair(vault, plan["plan_digest"], vault / "nested-backup", dry_run=False)

    # Refuses when concurrent lock exists.
    lock_file = vault / ".gitlytics-vault.lock"
    lock_file.write_text("pid=99999\n", encoding="utf-8")
    try:
        with pytest.raises(RuntimeError, match="lock"):
            apply_repair(vault, plan["plan_digest"], tmp_path / "safe-backup", dry_run=False)
    finally:
        lock_file.unlink(missing_ok=True)
    assert f1.read_bytes() == orig1


def test_backup_restore_export_import_migrate_and_cli_handler(tmp_path: Path):
    vault = tmp_path / "vault"
    f1 = vault / "traffic_2026-03.csv"
    orig1 = _write_csv(
        f1,
        "Repo_Name,Date,Total Views,Unique Visitors,Total Clones,Unique Cloners,Stars,Forks\n"
        "owner/app,2026-03-01,15,7,3,2,50,5\n",
    )

    # Backup defaults to dry_run=True
    bk_dir = tmp_path / "bk"
    assert backup_vault(vault, bk_dir)["status"] == "preview"
    assert not bk_dir.exists()
    assert backup_vault(vault, bk_dir, dry_run=False)["status"] == "backed_up"
    assert (bk_dir / "manifest.json").is_file()

    # Migrate legacy headers to canonical headers
    mig_preview = migrate_vault(vault, backup=tmp_path / "mig-bk")
    assert mig_preview["status"] == "preview"
    assert f1.read_bytes() == orig1
    mig_applied = migrate_vault(vault, backup=tmp_path / "mig-bk", dry_run=False)
    assert mig_applied["status"] == "applied"
    assert "repository,date,views" in f1.read_text(encoding="utf-8").splitlines()[0]

    # Restore brings back exact original bytes
    res_restored = restore_vault(vault, bk_dir, dry_run=False)
    assert res_restored["status"] == "restored"
    assert f1.read_bytes() == orig1

    # Export and Import
    exp_dir = tmp_path / "exported"
    assert export_vault(vault, exp_dir, dry_run=False)["status"] == "exported"
    target_vault = tmp_path / "imported-vault"
    assert import_vault(target_vault, exp_dir, dry_run=False)["status"] == "imported"
    assert (target_vault / "traffic_2026-03.csv").is_file()

    # CLI handler smoke test for status & repair preview
    out = io.StringIO()
    err = io.StringIO()
    args = SimpleNamespace(
        vault_command="status",
        data_dir=str(vault),
        source=None,
        destination=None,
        backup=None,
        plan_digest=None,
        dry_run=False,
        apply=False,
        as_json=True,
    )
    assert handle_vault_command(args, out=out, err=err) == 0
    payload = json.loads(out.getvalue())
    assert payload["file_count"] == 1


@pytest.mark.parametrize(
    "bad_name",
    [
        "../outside.csv",
        "sub/traffic_2026-01.csv",
        "/etc/passwd",
        "notes.csv",
        "traffic_2026-01.csv\n",
    ],
)
def test_restore_vault_rejects_malformed_or_traversal_manifest_entries(tmp_path: Path, bad_name: str):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    vault.mkdir()
    backup.mkdir()
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "files": [
                    {"name": bad_name, "sha256": "0" * 64, "size_bytes": 0},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="manifest|vault|filename|path"):
        restore_vault(vault, backup, dry_run=True)
    with pytest.raises(ValueError, match="manifest|vault|filename|path"):
        restore_vault(vault, backup, dry_run=False)


def test_restore_vault_validates_contained_child_even_when_dst_missing(tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    vault.mkdir()
    src = backup / "traffic_2026-04.csv"
    data = _write_csv(src, "repository,date,views\nowner/app,2026-04-01,1\n")
    import hashlib

    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "files": [
                    {
                        "name": "traffic_2026-04.csv",
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "size_bytes": len(data),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    checked: list[Path] = []
    import gitlytics.core.vault_maintenance as vm

    real_check = vm._validate_contained_child

    def _spy(root_resolved: Path, candidate: Path) -> None:
        checked.append(candidate)
        real_check(root_resolved, candidate)

    monkeypatch.setattr(vm, "_validate_contained_child", _spy)
    assert not (vault / "traffic_2026-04.csv").exists()
    res = restore_vault(vault, backup, dry_run=False)
    assert res["status"] == "restored"
    assert (backup.resolve() / "traffic_2026-04.csv") in checked
    assert (vault.resolve() / "traffic_2026-04.csv") in checked


def test_vault_operations_refuse_symlinks_before_resolve(tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    source = tmp_path / "source"
    vault.mkdir()
    backup.mkdir()
    source.mkdir()

    # Symlinked vault root rejected across operations.
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == vault)
    with pytest.raises(ValueError, match="symlink"):
        backup_vault(vault, backup, dry_run=True)
    with pytest.raises(ValueError, match="symlink"):
        restore_vault(vault, backup, dry_run=True)
    with pytest.raises(ValueError, match="symlink"):
        import_vault(vault, source, dry_run=True)
    with pytest.raises(ValueError, match="symlink"):
        export_vault(vault, backup, dry_run=True)
    with pytest.raises(ValueError, match="symlink"):
        apply_repair(vault, "0" * 64, backup, dry_run=True)

    # Symlinked source rejected in import_vault.
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == source)
    with pytest.raises(ValueError, match="symlink"):
        import_vault(vault, source, dry_run=True)

    # Symlinked manifest.json rejected in restore_vault.
    manifest_file = backup / "manifest.json"
    manifest_file.write_text('{"files": []}\n', encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == manifest_file)
    with pytest.raises(ValueError, match="symlink"):
        restore_vault(vault, backup, dry_run=True)


def test_apply_repair_rollback_uses_atomic_replace_and_manifest_atomic(tmp_path: Path, monkeypatch):
    import gitlytics.core.vault_maintenance as vm

    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    f1 = vault / "traffic_2026-01.csv"
    f2 = vault / "traffic_2026-02.csv"
    orig1 = _write_csv(
        f1,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n"
        "owner/app,2026-01-01,10,5,1,1,10,1\n",
    )
    orig2 = _write_csv(
        f2,
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-02-01,12,6,2,1,11,1\n"
        "owner/app,2026-02-01,12,6,2,1,11,1\n",
    )
    plan = plan_repair(vault)

    replaced_targets: list[Path] = []
    real_replace = os.replace

    def _spy_replace(src, dst):
        replaced_targets.append(Path(dst))
        return real_replace(src, dst)

    def _boom(stage: str, target: Path) -> None:
        if stage == "replace" and target.name == "traffic_2026-02.csv":
            raise OSError("mid-replace failure")

    monkeypatch.setattr(vm.os, "replace", _spy_replace)
    with pytest.raises(OSError, match="mid-replace"):
        apply_repair(vault, plan["plan_digest"], backup, dry_run=False, _inject_failure=_boom)

    assert f1.read_bytes() == orig1
    assert f2.read_bytes() == orig2
    # manifest.json written via atomic replace and rollback of f1 via atomic replace.
    assert (backup.resolve() / "manifest.json") in replaced_targets
    assert replaced_targets.count(f1.resolve()) >= 2


def test_import_vault_guards_overlap_lock_order_and_overwrite_without_backup(tmp_path: Path):
    vault = tmp_path / "vault"
    source = tmp_path / "source"
    _write_csv(vault / "traffic_2026-01.csv", "repository,date,views\nowner/a,2026-01-01,1\n")
    _write_csv(source / "traffic_2026-01.csv", "repository,date,views\nowner/a,2026-01-01,99\n")

    # Refuse source == vault.
    with pytest.raises(ValueError, match="same|inside|enclos|overlap"):
        import_vault(vault, vault, dry_run=False)

    # Refuse overwriting existing CSV without backup.
    with pytest.raises(ValueError, match="backup"):
        import_vault(vault, source, dry_run=False)

    # Acquire lock BEFORE writing backup.
    lock_file = vault / ".gitlytics-vault.lock"
    lock_file.write_text("pid=12345\n", encoding="utf-8")
    bk = tmp_path / "imp-bk"
    try:
        with pytest.raises(RuntimeError, match="lock"):
            import_vault(vault, source, dry_run=False, backup=bk)
    finally:
        lock_file.unlink(missing_ok=True)
    assert not bk.exists()


def test_cli_vault_repair_apply_requires_explicit_plan_digest(tmp_path: Path):
    vault = tmp_path / "vault"
    backup = tmp_path / "backup"
    _write_csv(
        vault / "traffic_2026-05.csv",
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/app,2026-05-01,10,5,1,1,10,1\n"
        "owner/app,2026-05-01,10,5,1,1,10,1\n",
    )
    out = io.StringIO()
    err = io.StringIO()
    args = SimpleNamespace(
        vault_command="repair",
        data_dir=str(vault),
        source=None,
        destination=None,
        backup=str(backup),
        plan_digest=None,
        dry_run=False,
        apply=True,
        as_json=True,
    )
    assert handle_vault_command(args, out=out, err=err) == 1
    assert "--plan-digest" in err.getvalue()
    assert not backup.exists()

    plan = plan_repair(vault)
    args.plan_digest = plan["plan_digest"]
    err2 = io.StringIO()
    out2 = io.StringIO()
    assert handle_vault_command(args, out=out2, err=err2) == 0
    assert json.loads(out2.getvalue())["status"] == "applied"
