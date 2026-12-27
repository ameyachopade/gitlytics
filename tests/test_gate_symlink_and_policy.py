# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for gate symlink boundary handling, action mode inheritance, code_guard rules, and drive-root containment."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gitlytics.cli.gate import _assert_no_symlink_components, execute_gate
from gitlytics.intelligence.local_git import _resolve_repo_root
from gitlytics.intelligence.models import TemporalCouplingPair
from gitlytics.intelligence.risk_gate import evaluate_change_risk

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "gate" / "run_gate.py"


def _git(repo_dir: Path, *args: str, data: str | None = None) -> str:
    return (
        subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            check=True,
            input=data.encode("utf-8") if data is not None else None,
            capture_output=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _snapshot(repo_dir: Path, parent: str | None = None) -> str:
    tree = _git(repo_dir, "write-tree")
    parents = [f"parent {parent}\n"] if parent else []
    who = "Dev <dev@example.org> 1609459200 +0000\n"
    raw = f"tree {tree}\n{''.join(parents)}author {who}committer {who}\nfixture\n"
    return _git(repo_dir, "hash-object", "-w", "-t", "commit", "--stdin", data=raw)


def test_assert_no_symlink_components_allows_os_symlink_ancestor_above_base_root(
    tmp_path: Path, monkeypatch
):
    # Simulate a macOS-style OS ancestor symlink (/var -> /private/var) above the trusted base.
    os_var_ancestor = tmp_path / "var"
    base_dir = os_var_ancestor / "folders" / "workspace"
    out_dir = base_dir / "reports"
    out_dir.mkdir(parents=True)
    target = out_dir / "gate.sarif"

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == os_var_ancestor:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    # Explicit base_root below the symlinked OS ancestor must succeed.
    _assert_no_symlink_components(target, "SARIF report", str(target), base_root=base_dir)

    # Relative path under cwd below the symlinked OS ancestor must succeed.
    monkeypatch.chdir(base_dir)
    _assert_no_symlink_components(Path("reports/gate.sarif"), "SARIF report", "reports/gate.sarif")

    # Absolute path inside RUNNER_TEMP below the symlinked OS ancestor must succeed.
    monkeypatch.setenv("RUNNER_TEMP", str(base_dir))
    _assert_no_symlink_components(target, "SARIF report", str(target))


def test_assert_no_symlink_components_rejects_symlink_leaf_and_subdir_inside_base(
    tmp_path: Path, monkeypatch
):
    os_var_ancestor = tmp_path / "var"
    base_dir = os_var_ancestor / "folders" / "workspace"
    evil_sub = base_dir / "evil_sub"
    evil_sub.mkdir(parents=True)
    target_in_evil_sub = evil_sub / "gate.sarif"
    leaf_symlink = base_dir / "leaf.sarif"

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self in (os_var_ancestor, evil_sub, leaf_symlink):
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    with pytest.raises(ValueError, match="symlinked directory"):
        _assert_no_symlink_components(
            target_in_evil_sub,
            "SARIF report",
            str(target_in_evil_sub),
            base_root=base_dir,
        )

    with pytest.raises(ValueError, match="through symlink"):
        _assert_no_symlink_components(
            leaf_symlink,
            "SARIF report",
            str(leaf_symlink),
            base_root=base_dir,
        )


def test_assert_no_symlink_components_anchors_relative_target_to_cwd_not_base_root(
    tmp_path: Path, monkeypatch
):
    repo_root = tmp_path / "repo"
    sub_dir = repo_root / "sub"
    evil_dir = sub_dir / "evil_dir"
    evil_dir.mkdir(parents=True)

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == evil_dir:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.chdir(sub_dir)

    # Relative path opens relative to cwd (repo/sub/evil_dir/out.sarif), not base_root (repo/evil_dir/out.sarif).
    with pytest.raises(ValueError, match="symlinked directory"):
        _assert_no_symlink_components(
            Path("evil_dir/out.sarif"),
            "SARIF report",
            "evil_dir/out.sarif",
            base_root=repo_root,
        )

    from gitlytics.cli.gate import _write_sarif

    with pytest.raises(ValueError, match="symlinked directory"):
        _write_sarif(
            "evil_dir/out.sarif",
            {"target_files": [], "matched_rules": [], "hotspot_matches": [], "missing_cochange_files": []},
            base_root=repo_root,
        )


def test_assert_no_symlink_components_rejects_non_os_symlink_pointing_to_trusted_base(
    tmp_path: Path, monkeypatch
):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    other_dir = tmp_path / "other"
    evil_link = other_dir / "evil_link"
    evil_link.mkdir(parents=True)
    target = evil_link / "report.sarif"

    orig_is_symlink = Path.is_symlink
    orig_resolve = Path.resolve

    def fake_is_symlink(self: Path) -> bool:
        if self == evil_link:
            return True
        return orig_is_symlink(self)

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == evil_link:
            return orig_resolve(repo_root, strict=strict)
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(Path, "resolve", fake_resolve)
    monkeypatch.setenv("RUNNER_TEMP", str(repo_root))

    # A non-OS symlink directory pointing to base_root / RUNNER_TEMP must be rejected.
    with pytest.raises(ValueError, match="symlinked directory"):
        _assert_no_symlink_components(
            target,
            "SARIF report",
            str(target),
            base_root=repo_root,
        )


def test_gate_action_yml_leaves_mode_default_empty():
    yaml = pytest.importorskip("yaml")
    action = yaml.safe_load((ROOT / "gate" / "action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["mode"]["default"] == ""


def test_run_gate_inherits_blocking_mode_from_repo_config_when_input_mode_empty(
    tmp_path: Path, monkeypatch
):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    monkeypatch.chdir(repo_dir)
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(var, raising=False)

    _git(repo_dir, "init", "--template=")
    (repo_dir / ".gitlytics.yml").write_text(
        "version: 1\n"
        "code_guard:\n"
        "  pr_gate:\n"
        "    mode: blocking\n"
        "  rules:\n"
        "    block_new_cycles: true\n",
        encoding="utf-8",
    )
    (repo_dir / "a.py").write_text("import b\n", encoding="utf-8")
    (repo_dir / "b.py").write_text("pass\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    base = _snapshot(repo_dir)
    _git(repo_dir, "update-ref", "HEAD", base)

    (repo_dir / "b.py").write_text("import a\n", encoding="utf-8")
    _git(repo_dir, "add", "b.py")
    head = _snapshot(repo_dir, base)

    event_file = tmp_path / "event.json"
    event_file.write_text(
        json.dumps(
            {
                "number": 5,
                "pull_request": {
                    "base": {"sha": base, "repo": {"full_name": "acme/demo"}},
                    "head": {"sha": head, "repo": {"full_name": "acme/demo", "fork": False}},
                },
            }
        ),
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        GITHUB_EVENT_NAME="pull_request",
        GITHUB_EVENT_PATH=str(event_file),
        GITHUB_REPOSITORY="acme/demo",
        INPUT_MODE="",
        INPUT_POST_COMMENT="false",
        INPUT_UPLOAD_SARIF="false",
        GITHUB_TOKEN="",
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(RUNNER)],
        cwd=repo_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 1, proc.stderr


def test_evaluate_change_risk_respects_code_guard_min_coupling_pct():
    coupling_55 = [
        TemporalCouplingPair(
            file_a="src/orders.py",
            file_b="src/invoices.py",
            shared_commits=5,
            commits_a=9,
            commits_b=9,
            coupling_ratio=0.55,
        )
    ]
    default_res = evaluate_change_risk(
        ["src/orders.py"],
        hotspots=[],
        coupling_pairs=coupling_55,
        ownership={},
    )
    assert default_res.risk_level == "medium"

    lowered_int_res = evaluate_change_risk(
        ["src/orders.py"],
        hotspots=[],
        coupling_pairs=coupling_55,
        ownership={},
        code_guard={"rules": {"min_coupling_pct": 50}},
    )
    assert lowered_int_res.risk_level == "high"

    lowered_float_res = evaluate_change_risk(
        ["src/orders.py"],
        hotspots=[],
        coupling_pairs=coupling_55,
        ownership={},
        code_guard={"rules": {"min_coupling_pct": 0.5}},
    )
    assert lowered_float_res.risk_level == "high"

    coupling_75 = [
        TemporalCouplingPair(
            file_a="src/orders.py",
            file_b="src/invoices.py",
            shared_commits=6,
            commits_a=8,
            commits_b=8,
            coupling_ratio=0.75,
        )
    ]
    raised_res = evaluate_change_risk(
        ["src/orders.py"],
        hotspots=[],
        coupling_pairs=coupling_75,
        ownership={},
        code_guard={"rules": {"min_coupling_pct": 85}},
    )
    assert raised_res.risk_level == "medium"


def test_evaluate_change_risk_enforces_require_codeowners_on_hotspots():
    hotspots = [
        {"file": "src/payments.py", "file_bucket": "source_code", "touches": 8, "rework_14d_pct": 10.0}
    ]
    ownership = {
        "contributors": [
            {"author": "Alice", "commits": 10, "share_pct": 100.0, "inactive_days": 2, "is_active": True}
        ],
        "file_ownership": [
            {
                "file": "src/payments.py",
                "primary_author": "Alice",
                "primary_share_pct": 100.0,
                "active_share_pct": 100.0,
                "primary_author_inactive": False,
            }
        ],
    }

    without_rule = evaluate_change_risk(
        ["src/payments.py"],
        hotspots=hotspots,
        coupling_pairs=[],
        ownership=ownership,
    )
    assert without_rule.risk_level == "medium"
    assert without_rule.matched_rules == ()

    unowned_res = evaluate_change_risk(
        ["src/payments.py"],
        hotspots=hotspots,
        coupling_pairs=[],
        ownership=ownership,
        code_guard={"rules": {"require_codeowners_on_hotspots": True}},
    )
    assert unowned_res.risk_level == "high"
    assert any(
        r["id"] == "require_codeowners_on_hotspots" and r.get("blocking") is True
        for r in unowned_res.matched_rules
    )

    owned_res = evaluate_change_risk(
        ["src/payments.py"],
        hotspots=hotspots,
        coupling_pairs=[],
        ownership=ownership,
        code_guard={"rules": {"require_codeowners_on_hotspots": True}},
        codeowners_content="src/payments.py @payments-team\n",
    )
    assert owned_res.risk_level == "medium"
    assert not any(r["id"] == "require_codeowners_on_hotspots" for r in owned_res.matched_rules)


def test_execute_gate_wires_code_guard_rules_into_risk_evaluation(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _git(repo_dir, "init", "--template=")
    _git(repo_dir, "config", "user.name", "Alice")
    _git(repo_dir, "config", "user.email", "alice@example.com")

    def _commit_days_ago(days_ago: int, message: str) -> None:
        stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
            "%Y-%m-%dT12:00:00+00:00"
        )
        env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-q", "-m", message],
            check=True,
            env=env,
            capture_output=True,
        )

    (repo_dir / ".gitlytics.yml").write_text(
        "version: 1\n"
        "code_guard:\n"
        "  pr_gate:\n"
        "    mode: blocking\n"
        "  rules:\n"
        "    require_codeowners_on_hotspots: true\n",
        encoding="utf-8",
    )
    # Space commits > 14 days apart so 14-day rework stays 0% and CODEOWNERS is the sole gate trigger.
    (repo_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _commit_days_ago(80, "Commit 1")

    for idx, days_ago in enumerate((60, 40, 20), start=2):
        (repo_dir / "app.py").write_text(f"x = {idx}\n", encoding="utf-8")
        _git(repo_dir, "add", "app.py")
        _commit_days_ago(days_ago, f"Commit {idx}")

    base = _git(repo_dir, "rev-parse", "HEAD")
    (repo_dir / "app.py").write_text("x = 5\n", encoding="utf-8")
    _git(repo_dir, "add", "app.py")
    _commit_days_ago(1, "Commit 5")
    head = _git(repo_dir, "rev-parse", "HEAD")

    # No CODEOWNERS yet -> blocking gate fails on unowned hotspot.
    exit_code, payload, _ = execute_gate(repo_dir=repo_dir, base_ref=base, head_ref=head)
    assert exit_code == 1
    assert any(r["id"] == "require_codeowners_on_hotspots" for r in payload["matched_rules"])

    # Add CODEOWNERS covering app.py -> blocking gate passes.
    (repo_dir / ".github").mkdir()
    (repo_dir / ".github" / "CODEOWNERS").write_text("app.py @alice\n", encoding="utf-8")
    _git(repo_dir, "add", ".github/CODEOWNERS")
    _commit_days_ago(1, "Add CODEOWNERS")
    base_owned = _git(repo_dir, "rev-parse", "HEAD")

    (repo_dir / "app.py").write_text("x = 6\n", encoding="utf-8")
    _git(repo_dir, "add", "app.py")
    _commit_days_ago(0, "Commit 6")
    head_owned = _git(repo_dir, "rev-parse", "HEAD")

    exit_owned, payload_owned, _ = execute_gate(
        repo_dir=repo_dir, base_ref=base_owned, head_ref=head_owned
    )
    assert exit_owned == 0
    assert not any(
        r["id"] == "require_codeowners_on_hotspots" for r in payload_owned["matched_rules"]
    )


def test_resolve_repo_root_accepts_filesystem_or_drive_root_and_rejects_sibling_prefix(
    tmp_path: Path,
):
    repo_dir = tmp_path / "workspace" / "demo"
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)

    # Filesystem / drive root (e.g. "D:\\" on Windows or "/" on POSIX) must not fail due to double separators.
    fs_root = Path(repo_dir.resolve().anchor)
    resolved = _resolve_repo_root(repo_dir, allowed_root=fs_root)
    assert resolved == repo_dir.resolve()

    # Sibling directory sharing a string prefix must still be rejected.
    sibling_repo = tmp_path / "workspace_other"
    sibling_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(sibling_repo)], check=True)
    with pytest.raises(ValueError, match="outside the allowed local workspace"):
        _resolve_repo_root(sibling_repo, allowed_root=tmp_path / "workspace")
