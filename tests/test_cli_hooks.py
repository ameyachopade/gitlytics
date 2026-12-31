# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit and contract tests for coding-agent hooks and pre-commit hook definitions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Dev"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "dev@example.com"], check=True)


def _commit_file(repo_dir: Path, rel_path: str, content: str, message: str = "update") -> None:
    target = repo_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "--", rel_path], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", message], check=True)


def test_install_hooks_all_agents_project_and_user_idempotent_and_preserves_existing(tmp_path: Path):
    from gitlytics.cli.hooks import HOOK_MARKER, install_hooks

    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()

    # Seed existing user hooks and extra keys in Claude config.
    claude_cfg = project / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    claude_cfg.write_text(
        json.dumps(
            {
                "theme": "warm",
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "echo existing"}],
                        }
                    ]
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Dry-run writes nothing.
    dry = install_hooks("all", scope="project", dry_run=True, cwd=project, home=home)
    assert [r["agent"] for r in dry] == ["claude", "codex", "cursor"]
    assert all(r["status"] == "added" for r in dry)
    assert not (project / ".codex" / "hooks.json").exists()
    assert not (project / ".cursor" / "hooks.json").exists()
    assert HOOK_MARKER not in claude_cfg.read_text(encoding="utf-8")

    # Install for real across all 3 agents.
    installed = install_hooks("all", scope="project", cwd=project, home=home)
    assert all(r["status"] == "added" for r in installed)

    # Backup created for pre-existing Claude file.
    assert (project / ".claude" / "settings.json.gitlytics.bak").exists()

    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "warm"
    assert len(claude_data["hooks"]["PreToolUse"]) == 2
    assert claude_data["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
    assert claude_data["hooks"]["PreToolUse"][1]["matcher"] == "Edit|Write|MultiEdit"
    assert claude_data["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == "gitlytics hook check"

    codex_data = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert codex_data["hooks"]["PreToolUse"][0]["matcher"] == "Edit|Write"
    assert codex_data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "gitlytics hook check"

    cursor_data = json.loads((project / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert cursor_data["version"] == 1
    assert cursor_data["hooks"]["afterFileEdit"][0]["command"] == "gitlytics hook check"

    # Re-running install is idempotent -> unchanged.
    again = install_hooks("all", scope="project", cwd=project, home=home)
    assert all(r["status"] == "unchanged" for r in again)

    # Toggling blocking flag updates command in-place without duplicating entries.
    updated = install_hooks("all", scope="project", blocking=True, cwd=project, home=home)
    assert all(r["status"] == "updated" for r in updated)
    claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert len(claude_after["hooks"]["PreToolUse"]) == 2
    assert claude_after["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == "gitlytics hook check --blocking"

    # User scope writes under home directory.
    user_res = install_hooks("claude", scope="user", cwd=project, home=home)
    assert user_res[0]["status"] == "added"
    assert (home / ".claude" / "settings.json").exists()


def test_remove_hooks_removes_only_gitlytics_entries(tmp_path: Path):
    from gitlytics.cli.hooks import install_hooks, remove_hooks

    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()

    install_hooks("all", scope="project", cwd=project, home=home)

    # Add a custom Cursor hook alongside ours.
    cursor_cfg = project / ".cursor" / "hooks.json"
    cursor_data = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    cursor_data["hooks"]["afterFileEdit"].append({"command": "echo keep-me"})
    cursor_cfg.write_text(json.dumps(cursor_data, indent=2), encoding="utf-8")

    # Dry-run leaves file untouched.
    dry = remove_hooks("cursor", scope="project", dry_run=True, cwd=project, home=home)
    assert dry[0]["status"] == "removed"
    assert len(json.loads(cursor_cfg.read_text(encoding="utf-8"))["hooks"]["afterFileEdit"]) == 2

    # Actual remove deletes only Gitlytics entry.
    res = remove_hooks("cursor", scope="project", cwd=project, home=home)
    assert res[0]["status"] == "removed"
    after = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert after["hooks"]["afterFileEdit"] == [{"command": "echo keep-me"}]

    # Second remove is unchanged.
    assert remove_hooks("cursor", scope="project", cwd=project, home=home)[0]["status"] == "unchanged"


def test_install_and_remove_refuse_symlink_escape(tmp_path: Path):
    from gitlytics.cli.hooks import install_hooks, remove_hooks

    project = tmp_path / "proj"
    outside = tmp_path / "outside.json"
    outside.write_text('{"keep": true}\n', encoding="utf-8")

    claude_dir = project / ".claude"
    claude_dir.mkdir(parents=True)
    link_path = claude_dir / "settings.json"
    try:
        os.symlink(outside, link_path)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks require elevated privileges on this Windows environment")

    res_install = install_hooks("claude", scope="project", cwd=project, home=tmp_path / "home")
    assert res_install[0]["status"] == "skipped"
    assert json.loads(outside.read_text(encoding="utf-8")) == {"keep": True}

    res_remove = remove_hooks("claude", scope="project", cwd=project, home=tmp_path / "home")
    assert res_remove[0]["status"] == "skipped"
    assert json.loads(outside.read_text(encoding="utf-8")) == {"keep": True}


def test_run_hook_check_advisory_blocking_stdin_and_worktree(tmp_path: Path):
    from gitlytics.cli.hooks import run_hook_check

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitlytics.yml").write_text(
        "rules:\n"
        "  - id: protect-auth\n"
        "    pattern: 'src/auth/**'\n"
        "    severity: high\n"
        "    message: 'Auth changes require careful review.'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", ".gitlytics.yml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add policy"], check=True)
    _commit_file(repo, "src/auth/login.py", "def login():\n    return True\n", "add auth")

    # 1. Claude-style tool_input JSON stdin: advisory mode returns exit 0 even on high risk.
    claude_stdin = json.dumps({"tool_input": {"file_path": "src/auth/login.py"}})
    code_adv, payload_adv = run_hook_check(path=str(repo), stdin_text=claude_stdin, blocking=False)
    assert code_adv == 0
    assert payload_adv["advisory"] is True
    assert payload_adv["blocking"] is False
    assert payload_adv["risk_level"] == "high"
    assert payload_adv["files"] == ["src/auth/login.py"]
    assert payload_adv["warnings"]
    # Strictly JSON serializable.
    json.dumps(payload_adv)

    # 2. Blocking mode returns exit 2 on high risk.
    code_blk, payload_blk = run_hook_check(path=str(repo), stdin_text=claude_stdin, blocking=True)
    assert code_blk == 2
    assert payload_blk["exit_code"] == 2
    assert payload_blk["blocking"] is True

    # 3. Cursor-style files[] JSON stdin on clean file exits 0 even in blocking mode.
    _commit_file(repo, "src/ui/button.py", "LABEL = 'ok'\n", "add ui")
    cursor_stdin = json.dumps({"files": ["src/ui/button.py"]})
    code_ok, payload_ok = run_hook_check(path=str(repo), stdin_text=cursor_stdin, blocking=True)
    assert code_ok == 0
    assert payload_ok["risk_level"] == "low"

    # 4. Oversized stdin (>256 KB) is safely ignored without crashing.
    huge_stdin = json.dumps({"padding": "x" * (300 * 1024)})
    code_big, payload_big = run_hook_check(path=str(repo), stdin_text=huge_stdin, blocking=False)
    assert code_big == 0
    assert payload_big["status"] == "ok"

    # 5. Path traversal and leading-dash inputs are rejected safely.
    code_trav, payload_trav = run_hook_check(
        path=str(repo),
        files=["../../etc/passwd", "--exec=bad", "bad\x00path.py"],
        blocking=False,
    )
    assert code_trav == 0
    assert payload_trav["files"] == []

    # 6. Git worktree (.git file instead of directory) is supported.
    worktree = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "wt-branch", str(worktree)], check=True)
    assert (worktree / ".git").is_file()
    code_wt, payload_wt = run_hook_check(
        path=str(worktree),
        files=["src/auth/login.py"],
        blocking=True,
    )
    assert code_wt == 2
    assert payload_wt["risk_level"] == "high"

    # 7. Staged deletion of a test file triggers high risk warning.
    _commit_file(repo, "tests/test_login.py", "def test_ok():\n    assert True\n", "add test")
    subprocess.run(["git", "-C", str(repo), "rm", "-q", "tests/test_login.py"], check=True)
    code_del, payload_del = run_hook_check(path=str(repo), blocking=True)
    assert code_del == 2
    assert any("test" in str(w.get("message", "")).lower() for w in payload_del["warnings"])


def test_run_hook_check_fails_open_outside_git_repo(tmp_path: Path):
    from gitlytics.cli.hooks import run_hook_check

    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    code, payload = run_hook_check(path=str(plain), files=["a.py"], blocking=True)
    assert code == 0
    assert payload["exit_code"] == 0


def test_pre_commit_hooks_yaml_contract():
    yaml_path = ROOT / ".pre-commit-hooks.yaml"
    assert yaml_path.is_file()
    text = yaml_path.read_text(encoding="utf-8")
    assert "id: gitlytics-gate" in text
    assert "entry: gitlytics gate --staged" in text
    assert "id: gitlytics-hook-check" in text
    assert "entry: gitlytics hook check" in text
    assert "language: python" in text
    assert text.count("pass_filenames: false") >= 2
    assert "\u2014" not in text and "\u2013" not in text


def test_hooks_module_does_not_eagerly_import_pandas():
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
                "import gitlytics.cli.hooks; "
                "import gitlytics.cli.parser; "
                "import gitlytics.cli.commands; "
                "assert 'pandas' not in sys.modules, 'pandas eagerly imported'"
            ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr


def test_cli_hook_test_impact_and_audit_flags_wiring(tmp_path: Path, monkeypatch, capsys):
    from gitlytics.cli.commands import main
    from gitlytics.cli.parser import build_parser

    parser = build_parser()
    parsed_install = parser.parse_args(
        ["hook", "install", "--agent", "claude", "--scope", "project", "--dry-run", "--json"]
    )
    assert parsed_install.command == "hook"
    assert parsed_install.hook_command == "install"
    assert parsed_install.agent == "claude"
    assert parsed_install.as_json is True

    parsed_remove = parser.parse_args(
        ["hook", "remove", "--agent", "claude", "--scope", "project", "--dry-run", "--json"]
    )
    assert parsed_remove.hook_command == "remove"

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _commit_file(repo, "src/calc.py", "def add(a, b):\n    return a + b\n", "add calc")
    _commit_file(
        repo,
        "tests/test_calc.py",
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        "add calc test",
    )
    monkeypatch.chdir(repo)

    # 1. hook install/remove via main()
    main(["hook", "install", "--agent", "claude", "--scope", "project", "--dry-run", "--json"])
    install_out = json.loads(capsys.readouterr().out)
    assert install_out[0]["agent"] == "claude"
    assert install_out[0]["status"] == "added"

    main(["hook", "remove", "--agent", "claude", "--scope", "project", "--dry-run", "--json"])
    remove_out = json.loads(capsys.readouterr().out)
    assert remove_out[0]["agent"] == "claude"
    assert remove_out[0]["status"] == "unchanged"

    # 2. hook check emits strict JSON only on stdout and exits 0 in advisory mode.
    main(["hook", "check", "--path", str(repo), "--files", "src/calc.py"])
    hook_io = capsys.readouterr()
    hook_payload = json.loads(hook_io.out)
    assert hook_payload["advisory"] is True
    assert hook_payload["exit_code"] == 0
    assert hook_payload["files"] == ["src/calc.py"]

    # 3. test-impact via main()
    main(["test-impact", str(repo), "--files", "src/calc.py", "--json"])
    impact_payload = json.loads(capsys.readouterr().out)
    assert impact_payload["impacted_count"] >= 1
    assert any(item["path"] == "tests/test_calc.py" for item in impact_payload["impacted_tests"])

    # 4. audit --baseline <json> --json
    main(["audit", str(repo), "--json"])
    baseline_raw = capsys.readouterr().out
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(baseline_raw, encoding="utf-8")

    main(["audit", str(repo), "--baseline", str(baseline_path), "--json"])
    delta_payload = json.loads(capsys.readouterr().out)
    assert "baseline_delta" in delta_payload
    assert delta_payload["baseline_delta"]["readiness_score_delta"] == 0

    # 5. audit --workspace <dir> --json
    ws_dir = tmp_path / "ws"
    repo_a = ws_dir / "repo-a"
    _init_git_repo(repo_a)
    _commit_file(repo_a, "README.md", "# Repo A\n", "init a")
    main(["audit", "--workspace", str(ws_dir), "--json"])
    ws_payload = json.loads(capsys.readouterr().out)
    assert ws_payload["repos_audited"] == 1


def test_hooks_remediation_guards_and_edge_cases(tmp_path: Path, monkeypatch, capsys):
    from gitlytics.cli import agent_adapters, commands, hooks

    # 1. Dangling .bak symlink guard in _backup_once and _is_safe_config_target.
    project = tmp_path / "proj"
    cfg_dir = project / ".claude"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "settings.json"
    cfg_file.write_text("{}\n", encoding="utf-8")
    bak_file = cfg_dir / "settings.json.gitlytics.bak"
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self == bak_file,
    )
    with pytest.raises(ValueError, match="symlink"):
        agent_adapters._backup_once(cfg_file)
    ok_bak, reason_bak = hooks._is_safe_config_target(project, cfg_file)
    assert ok_bak is False
    assert "symlink" in (reason_bak or "").lower()

    # 2. Unconditional rejection of symlinked parent directory (even inside root).
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self == cfg_dir,
    )
    ok_parent, _ = hooks._is_safe_config_target(project, cfg_file)
    assert ok_parent is False
    monkeypatch.undo()

    # 3. _sanitize_repo_file canonicalizes relative paths via resolve(strict=False)
    # and rejects non-existent paths under an escaping parent.
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _commit_file(repo, "src/ok.py", "x = 1\n", "init")
    assert hooks._sanitize_repo_file("src/new_file.py", repo.resolve()) == "src/new_file.py"
    assert hooks._sanitize_repo_file(str(tmp_path / "outside.py"), repo.resolve()) is None

    # 4. Cursor version: 2 stays untouched and idempotent, and duplicate entries are deduped.
    cursor_cfg = project / ".cursor" / "hooks.json"
    cursor_cfg.parent.mkdir(parents=True, exist_ok=True)
    cursor_cfg.write_text(
        json.dumps(
            {
                "version": 2,
                "hooks": {
                    "afterFileEdit": [
                        {"command": "gitlytics hook check"},
                        {"command": "echo user gitlytics hook check custom"},
                        {"command": "gitlytics hook check --blocking"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    dedup_res = hooks.install_hooks("cursor", scope="project", cwd=project, home=tmp_path / "home")
    assert dedup_res[0]["status"] == "updated"
    cursor_after = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert cursor_after["version"] == 2
    assert cursor_after["hooks"]["afterFileEdit"] == [
        {"command": "gitlytics hook check"},
        {"command": "echo user gitlytics hook check custom"},
    ]
    # Exact canonical matching leaves custom command untouched and re-install is unchanged.
    assert hooks.install_hooks("cursor", scope="project", cwd=project, home=tmp_path / "home")[0]["status"] == "unchanged"
    assert hooks.remove_hooks("cursor", scope="project", cwd=project, home=tmp_path / "home")[0]["status"] == "removed"
    assert json.loads(cursor_cfg.read_text(encoding="utf-8"))["hooks"]["afterFileEdit"] == [
        {"command": "echo user gitlytics hook check custom"}
    ]

    # 5. Deeply nested JSON stdin never raises RecursionError.
    deep_json = ("[" * 2000) + ("]" * 2000)
    assert hooks._extract_files_from_stdin(deep_json) == []

    # 6. Non-ASCII staged test deletion filename is caught via -z and core.quotepath=false.
    non_ascii_test = "tests/test_caf\u00e9.py"
    _commit_file(repo, non_ascii_test, "def test_cafe():\n    assert True\n", "add unicode test")
    subprocess.run(["git", "-C", str(repo), "rm", "-q", non_ascii_test], check=True)
    code_uni, payload_uni = hooks.run_hook_check(path=str(repo), blocking=True)
    assert code_uni == 2
    assert any(non_ascii_test in w.get("files", []) for w in payload_uni["warnings"])

    # 7. Blocking mode fails closed when staged test-deletion check fails/times out.
    real_run_git = hooks._run_git

    def _timeout_on_diff(cwd, args, *, timeout_s):
        if "diff" in args and "--diff-filter=D" in args:
            return None
        return real_run_git(cwd, args, timeout_s=timeout_s)

    monkeypatch.setattr(hooks, "_run_git", _timeout_on_diff)
    code_inc, payload_inc = hooks.run_hook_check(path=str(repo), files=["src/ok.py"], blocking=True)
    assert code_inc == 2
    assert payload_inc["status"] == "incomplete"
    assert payload_inc["risk_level"] == "high"
    monkeypatch.setattr(hooks, "_run_git", real_run_git)

    # 8. Human-readable test-impact deletion guard prints clean warning + paths (no raw dict dump).
    monkeypatch.setattr(
        "gitlytics.intelligence.test_impact.compute_test_impact",
        lambda *_a, **_kw: {
            "repo_name": "demo",
            "target_files": ["src/a.py"],
            "impacted_tests": [],
            "test_deletion_guard": {
                "warning": "Deleted test file(s) detected.",
                "deleted_tests": ["tests/test_a.py"],
                "shrunk_tests": [{"path": "tests/test_b.py"}],
            },
            "suggested_commands": [],
        },
    )
    commands.main(["test-impact", str(repo), "--files", "src/a.py"])
    out_txt = capsys.readouterr().out
    assert "Warning: Deleted test file(s) detected." in out_txt
    assert "deleted: tests/test_a.py" in out_txt
    assert "shrunk: tests/test_b.py" in out_txt
    assert "{'warning'" not in out_txt


def test_hook_check_reasoned_skip_respects_mandatory_policies_and_preserves_manual_chains(tmp_path: Path):
    from gitlytics.cli.hooks import install_hooks, run_hook_check

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitlytics.yml").write_text(
        "rules:\n"
        "  - id: advisory-docs\n"
        "    pattern: 'docs/**'\n"
        "    severity: high\n"
        "    message: 'Docs change flagged.'\n"
        "  - id: mandatory-secrets\n"
        "    pattern: 'secrets/**'\n"
        "    severity: critical\n"
        "    message: 'Critical secrets policy cannot be skipped.'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", ".gitlytics.yml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add policy"], check=True)
    _commit_file(repo, "docs/guide.md", "# guide\n", "add docs")
    _commit_file(repo, "secrets/key.txt", "dummy\n", "add secret file")

    # Non-mandatory high rule honors reasoned skip even in blocking mode.
    code_skip, payload_skip = run_hook_check(
        path=str(repo),
        files=["docs/guide.md"],
        blocking=True,
        skip_reason="emergency docs hotfix approved",
    )
    assert code_skip == 0
    assert payload_skip["status"] == "skipped_with_reason"
    assert payload_skip["skip_reason"] == "emergency docs hotfix approved"
    assert payload_skip["skip_denied"] is False

    # Mandatory (critical) policy CANNOT be bypassed by skip_reason.
    code_mand, payload_mand = run_hook_check(
        path=str(repo),
        files=["secrets/key.txt"],
        blocking=True,
        skip_reason="trying to bypass critical policy",
    )
    assert code_mand == 2
    assert payload_mand["skip_denied"] is True

    # JSONC comments in hook config are never overwritten.
    claude_cfg = repo / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    raw_jsonc = '{\n  // user comment\n  "hooks": {}\n}\n'
    claude_cfg.write_text(raw_jsonc, encoding="utf-8")
    res = install_hooks("claude", scope="project", cwd=repo, home=tmp_path / "home")
    assert res[0]["status"] == "manual"
    assert claude_cfg.read_text(encoding="utf-8") == raw_jsonc


def test_hook_check_incomplete_denies_skip_in_blocking_and_marks_advisory_incomplete(tmp_path: Path, monkeypatch):
    from gitlytics.cli import hooks

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _commit_file(repo, "src/app.py", "X = 1\n", "init")

    real_run_git = hooks._run_git

    def _timeout_on_diff(cwd, args, *, timeout_s):
        if "diff" in args and "--diff-filter=D" in args:
            return None
        return real_run_git(cwd, args, timeout_s=timeout_s)

    monkeypatch.setattr(hooks, "_run_git", _timeout_on_diff)

    # Blocking mode denies skip_reason when staged test-deletion check did not complete.
    code_blk, payload_blk = hooks.run_hook_check(
        path=str(repo),
        files=["src/app.py"],
        blocking=True,
        skip_reason="trying to skip incomplete check",
    )
    assert code_blk == 2
    assert payload_blk["incomplete"] is True
    assert payload_blk["status"] == "incomplete"
    assert payload_blk["skip_denied"] is True

    # Advisory mode also marks incomplete=True and status="incomplete".
    code_adv, payload_adv = hooks.run_hook_check(
        path=str(repo),
        files=["src/app.py"],
        blocking=False,
    )
    assert code_adv == 0
    assert payload_adv["incomplete"] is True
    assert payload_adv["status"] == "incomplete"
