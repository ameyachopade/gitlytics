# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tests for size-bounded Git blob reading, CSV row guards, and `gitlytics audit`."""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path

import pytest


def _git(repo_dir: Path, *args: str, data: bytes | str | None = None) -> str:
    payload = data.encode("utf-8") if isinstance(data, str) else data
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        check=True,
        input=payload,
        capture_output=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _init_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init")
    _git(repo_dir, "config", "user.name", "Alice Dev")
    _git(repo_dir, "config", "user.email", "alice@example.org")


def _commit_all(
    repo_dir: Path,
    message: str,
    *,
    author_name: str = "Alice Dev",
    author_email: str = "alice@example.org",
    timestamp: int = 1770000000,
) -> str:
    _git(repo_dir, "add", "-A")
    tree = _git(repo_dir, "write-tree")
    parent_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--verify", "--quiet", "HEAD"],
        capture_output=True,
    )
    parents = ""
    if parent_proc.returncode == 0 and parent_proc.stdout.strip():
        parents = f"parent {parent_proc.stdout.decode('ascii').strip()}\n"
    who = f"{author_name} <{author_email}> {timestamp} +0000\n"
    raw = f"tree {tree}\n{parents}author {who}committer {who}\n{message}\n"
    sha = _git(repo_dir, "hash-object", "-w", "-t", "commit", "--stdin", data=raw)
    _git(repo_dir, "update-ref", "HEAD", sha)
    return sha


def test_read_blobs_size_bounded_skips_oversized_blobs_before_cat_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "src").mkdir()
    (repo / "src" / "small.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "my file.py").write_text("VALUE = 42\n", encoding="utf-8")
    (repo / "src" / "huge.py").write_text("x = '" + ("A" * 5000) + "'\n", encoding="utf-8")

    # Stage a git symlink mode (120000) directly in the index so this works on all OSes.
    link_sha = _git(repo, "hash-object", "-w", "--stdin", data="src/small.py")
    _git(repo, "add", "-A")
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{link_sha},src/link.py")
    tree = _git(repo, "write-tree")
    who = "Alice Dev <alice@example.org> 1770000000 +0000\n"
    raw = f"tree {tree}\nauthor {who}committer {who}\ninitial\n"
    head_sha = _git(repo, "hash-object", "-w", "-t", "commit", "--stdin", data=raw)
    _git(repo, "update-ref", "HEAD", head_sha)

    huge_sha = _git(repo, "rev-parse", "HEAD:src/huge.py")
    small_sha = _git(repo, "rev-parse", "HEAD:src/small.py")

    recorded_calls: list[tuple[list[str], bytes | None]] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        recorded_calls.append((list(cmd), kwargs.get("input")))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)

    blobs = _git_runner.read_blobs_size_bounded(
        repo,
        "HEAD",
        ["src/small.py", "src/huge.py", "src/my file.py", "src/link.py"],
        max_blob_bytes=2048,
    )

    assert set(blobs.keys()) == {"src/small.py", "src/my file.py"}
    assert "return 1" in blobs["src/small.py"]
    assert "VALUE = 42" in blobs["src/my file.py"]

    ls_tree_calls = [cmd for cmd, _ in recorded_calls if "ls-tree" in cmd]
    assert ls_tree_calls, "Expected git ls-tree call to inspect blob sizes first."
    assert "-l" in ls_tree_calls[0]
    assert "-z" in ls_tree_calls[0]

    cat_calls = [(cmd, stdin_data) for cmd, stdin_data in recorded_calls if "cat-file" in cmd]
    assert len(cat_calls) == 1
    cat_stdin = (cat_calls[0][1] or b"").decode("ascii", errors="replace")
    assert small_sha in cat_stdin
    assert huge_sha not in cat_stdin
    assert link_sha not in cat_stdin


def test_read_blobs_size_bounded_skips_cat_file_when_all_blobs_exceed_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "big.py").write_text("DATA = '" + ("B" * 4096) + "'\n", encoding="utf-8")
    _commit_all(repo, "add big file")

    cat_called = False
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        nonlocal cat_called
        if "cat-file" in cmd:
            cat_called = True
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)

    blobs = _git_runner.read_blobs_size_bounded(repo, "HEAD", ["big.py"], max_blob_bytes=512)
    assert blobs == {}
    assert cat_called is False


def test_read_blobs_size_bounded_enforces_max_files_cap(tmp_path: Path):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    for idx in range(5):
        (repo / f"mod_{idx}.py").write_text(f"X = {idx}\n", encoding="utf-8")
    _commit_all(repo, "add five files")

    blobs = _git_runner.read_blobs_size_bounded(
        repo,
        "HEAD",
        [f"mod_{idx}.py" for idx in range(5)],
        max_files=2,
    )
    assert len(blobs) == 2
    assert sorted(blobs.keys()) == ["mod_0.py", "mod_1.py"]


@pytest.mark.parametrize(
    ("ref", "paths"),
    [
        ("--upload-pack=evil", ["a.py"]),
        ("", ["a.py"]),
        ("HEAD --extra", ["a.py"]),
        ("HEAD", ["../secret.py"]),
        ("HEAD", ["src/../../secret.py"]),
        ("HEAD", ["/etc/passwd"]),
        ("HEAD", ["C:\\Windows\\win.ini"]),
        ("HEAD", ["bad\x00name.py"]),
    ],
)
def test_read_blobs_size_bounded_rejects_invalid_refs_and_escaping_paths(
    tmp_path: Path, ref: str, paths: list[str]
):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(repo, "init")

    with pytest.raises(ValueError):
        _git_runner.read_blobs_size_bounded(repo, ref, paths)


def test_gate_and_release_readiness_prefilter_oversized_blobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.cli import gate
    from gitlytics.intelligence import _git_runner, release_readiness

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "src").mkdir()
    (repo / "src" / "normal.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (repo / "src" / "generated.py").write_text(
        "BLOB = '" + ("Z" * (600 * 1024)) + "'\n",
        encoding="utf-8",
    )
    head_sha = _commit_all(repo, "feat: add normal and oversized generated module")
    huge_sha = _git(repo, "rev-parse", "HEAD:src/generated.py")

    cat_inputs: list[str] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if "cat-file" in cmd:
            cat_inputs.append((kwargs.get("input") or b"").decode("ascii", errors="replace"))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)

    gate_sources = gate._read_sources_from_commit(repo, head_sha)
    rel_sources = release_readiness._read_blobs_for_paths(
        repo, head_sha, ["src/normal.py", "src/generated.py"]
    )

    assert "src/normal.py" in gate_sources
    assert "src/generated.py" not in gate_sources
    assert "src/normal.py" in rel_sources
    assert "src/generated.py" not in rel_sources
    assert cat_inputs, "Expected cat-file --batch to read the normal blob."
    assert all(huge_sha not in payload for payload in cat_inputs)


def _create_monorepo_fixture(repo: Path) -> None:
    _init_repo(repo)
    (repo / "AGENTS.md").write_text("# Agent Guide\n- Run pytest.\n", encoding="utf-8")
    (repo / ".gitlytics.yml").write_text("version: 1\n", encoding="utf-8")
    (repo / ".github").mkdir(parents=True, exist_ok=True)
    (repo / ".github" / "CODEOWNERS").write_text("packages/core/ @alice\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"name": "demo-mono", "workspaces": ["packages/*"]}),
        encoding="utf-8",
    )
    (repo / "packages" / "core").mkdir(parents=True, exist_ok=True)
    (repo / "packages" / "app").mkdir(parents=True, exist_ok=True)
    (repo / "packages" / "core" / "package.json").write_text('{"name":"@demo/core"}', encoding="utf-8")
    (repo / "packages" / "app" / "package.json").write_text('{"name":"@demo/app"}', encoding="utf-8")
    (repo / "packages" / "core" / "index.ts").write_text(
        "export function coreHelper(): number { return 1; }\n", encoding="utf-8"
    )
    (repo / "packages" / "app" / "index.ts").write_text(
        "import { coreHelper } from '../core/index';\nexport const run = () => coreHelper();\n",
        encoding="utf-8",
    )
    _commit_all(repo, "feat: bootstrap monorepo packages", timestamp=1770000100)

    # Add a few more commits on packages/core/index.ts to create hotspot + AI co-authored commit.
    for idx in range(3):
        (repo / "packages" / "core" / "index.ts").write_text(
            f"export function coreHelper(): number {{ return {idx + 2}; }}\n",
            encoding="utf-8",
        )
        msg = (
            f"feat: refine core helper v{idx + 2}\n\n"
            "Co-Authored-By: Claude <noreply@anthropic.com>"
            if idx % 2 == 0
            else f"fix: tighten core helper v{idx + 2}"
        )
        _commit_all(repo, msg, timestamp=1770000200 + idx * 3600)


def test_run_repo_audit_returns_all_five_intelligence_sections(tmp_path: Path):
    from gitlytics.cli.audit import run_repo_audit

    repo = tmp_path / "monorepo"
    _create_monorepo_fixture(repo)

    result = run_repo_audit(repo, days=3650, include_mermaid=True)

    assert result["repo_name"] == "monorepo"
    assert isinstance(result["agent_readiness"], dict)
    assert "score" in result["agent_readiness"]
    assert "grade" in result["agent_readiness"]
    assert isinstance(result["codeowners_drift"], dict)
    assert "unowned_hotspots" in result["codeowners_drift"]
    assert isinstance(result["god_modules"], list)
    assert isinstance(result["monorepo_package_graph"], dict)
    assert set(result["monorepo_package_graph"]["nodes"]) == {"packages/app", "packages/core"}
    assert result["monorepo_package_graph"]["edges"] == [
        {"source": "packages/app", "target": "packages/core", "count": 1}
    ]
    assert isinstance(result["ai_durability"], dict)
    assert "status" in result["ai_durability"]
    assert "ai_assisted" in result["ai_durability"]
    assert "human_only" in result["ai_durability"]
    assert isinstance(result["mermaid"], str)
    assert result["mermaid"].startswith("flowchart LR")


def test_cli_audit_json_mermaid_and_markdown_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from gitlytics.cli import main

    repo = tmp_path / "monorepo"
    _create_monorepo_fixture(repo)

    main(["audit", str(repo), "--days", "3650", "--json"])
    json_out = capsys.readouterr().out
    payload = json.loads(json_out)
    for key in (
        "agent_readiness",
        "codeowners_drift",
        "god_modules",
        "monorepo_package_graph",
        "ai_durability",
    ):
        assert key in payload

    main(["audit", str(repo), "--days", "3650", "--mermaid"])
    mermaid_out = capsys.readouterr().out.strip()
    assert mermaid_out.startswith("flowchart LR")
    assert "packages/app" in mermaid_out
    assert "packages/core" in mermaid_out

    main(["audit", str(repo), "--days", "3650"])
    md_out = capsys.readouterr().out
    assert "Agent Readiness" in md_out
    assert "CODEOWNERS" in md_out
    assert "God Modules" in md_out
    assert "Package Graph" in md_out
    assert "AI Durability" in md_out


def test_audit_handles_small_non_monorepo_gracefully_without_pandas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.cli.audit import run_repo_audit

    repo = tmp_path / "tiny"
    _init_repo(repo)
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    _commit_all(repo, "initial commit")

    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.setitem(sys.modules, "numpy", None)

    result = run_repo_audit(repo, days=90, include_mermaid=True)
    assert result["monorepo_package_graph"]["nodes"] == []
    assert result["god_modules"] == []
    assert result["mermaid"].startswith("flowchart LR")


def test_read_csv_rows_rejects_oversized_file_before_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.io.rows import MAX_CSV_FILE_BYTES, MAX_CSV_ROWS, read_csv_rows

    assert MAX_CSV_FILE_BYTES == 50 * 1024 * 1024
    assert MAX_CSV_ROWS == 250_000

    csv_path = tmp_path / "big.csv"
    csv_path.write_text("repository,date,views\nowner/repo,2026-01-01,10\n" * 5, encoding="utf-8")

    open_called = False
    real_open = builtins.open

    def spy_open(file, *args, **kwargs):
        nonlocal open_called
        if Path(file) == csv_path:
            open_called = True
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy_open)

    with pytest.raises(ValueError, match="exceeds maximum allowed size"):
        read_csv_rows(csv_path, max_file_bytes=32)

    assert open_called is False


def test_read_csv_rows_rejects_excessive_row_count_for_single_and_duplicate_headers(
    tmp_path: Path,
):
    from gitlytics.io.rows import read_csv_rows

    single_csv = tmp_path / "single.csv"
    single_csv.write_text(
        "repository,date,views\n"
        "o/r,2026-01-01,1\n"
        "o/r,2026-01-02,2\n"
        "o/r,2026-01-03,3\n"
        "o/r,2026-01-04,4\n",
        encoding="utf-8",
    )

    _, ok_rows = read_csv_rows(single_csv, max_rows=4)
    assert len(ok_rows) == 4

    with pytest.raises(ValueError, match="exceeds maximum allowed row count"):
        read_csv_rows(single_csv, max_rows=3)

    dup_csv = tmp_path / "dup.csv"
    dup_csv.write_text(
        "repository,repo_name,views\n"
        "o/r,,1\n"
        "o/r,,2\n"
        "o/r,,3\n"
        "o/r,,4\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="exceeds maximum allowed row count"):
        read_csv_rows(dup_csv, max_rows=3)


def test_read_blobs_size_bounded_ignores_directory_expansion_under_wanted_paths(
    tmp_path: Path,
):
    from gitlytics.cli import gate
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / ".gitlytics.yml").write_text(
        "version: 1\n"
        "rules:\n"
        "  - id: block-secrets\n"
        "    pattern: 'secrets/**'\n"
        "    severity: high\n"
        "    blocking: true\n",
        encoding="utf-8",
    )
    # Decoy directory named `.gitlytics.yaml` whose children sort before `.gitlytics.yml`.
    decoy_dir = repo / ".gitlytics.yaml"
    decoy_dir.mkdir()
    (decoy_dir / "01.txt").write_text("decoy 1\n", encoding="utf-8")
    (decoy_dir / "02.txt").write_text("decoy 2\n", encoding="utf-8")
    (decoy_dir / "03.txt").write_text("decoy 3\n", encoding="utf-8")
    head_sha = _commit_all(repo, "add policy and decoy directory")

    blobs = _git_runner.read_blobs_size_bounded(
        repo,
        head_sha,
        (".gitlytics.yml", ".gitlytics.yaml"),
        max_files=2,
    )
    assert set(blobs.keys()) == {".gitlytics.yml"}
    assert "block-secrets" in blobs[".gitlytics.yml"]

    policy = gate._read_policy_from_commit(repo, head_sha)
    assert [r.id for r in policy["repo_rules"]] == ["block-secrets"]


def test_read_blobs_size_bounded_enforces_aggregate_total_bytes_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.intelligence import _git_runner

    assert _git_runner.DEFAULT_MAX_TOTAL_BYTES == 32 * 1024 * 1024

    repo = tmp_path / "repo"
    _init_repo(repo)
    for name in ("a.py", "b.py", "c.py", "d.py"):
        (repo / name).write_text(f"# {name}\nX = '" + ("K" * 600) + "'\n", encoding="utf-8")
    _commit_all(repo, "add four 600-byte files")

    sha_c = _git(repo, "rev-parse", "HEAD:c.py")
    sha_d = _git(repo, "rev-parse", "HEAD:d.py")
    cat_inputs: list[str] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if "cat-file" in cmd and "--batch" in cmd and "--batch-check" not in cmd:
            cat_inputs.append((kwargs.get("input") or b"").decode("ascii", errors="replace"))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)

    blobs = _git_runner.read_blobs_size_bounded(
        repo,
        "HEAD",
        ["a.py", "b.py", "c.py", "d.py"],
        max_blob_bytes=2000,
        max_total_bytes=1300,
    )
    assert sorted(blobs.keys()) == ["a.py", "b.py"]
    assert len(cat_inputs) == 1
    assert sha_c not in cat_inputs[0]
    assert sha_d not in cat_inputs[0]

    # Verify the SHA-based index reader enforces the same cumulative byte cap.
    entries = [(name, _git(repo, "rev-parse", f"HEAD:{name}")) for name in ("a.py", "b.py", "c.py")]
    idx_blobs = _git_runner.read_blobs_by_sha_size_bounded(
        repo,
        entries,
        max_blob_bytes=2000,
        max_total_bytes=1300,
    )
    assert sorted(idx_blobs.keys()) == ["a.py", "b.py"]


def test_read_blobs_by_sha_rejects_trailing_newline_without_desync(tmp_path: Path):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("B = 2\n", encoding="utf-8")
    _commit_all(repo, "add a and b")

    sha_a = _git(repo, "rev-parse", "HEAD:a.py")
    sha_b = _git(repo, "rev-parse", "HEAD:b.py")

    blobs = _git_runner.read_blobs_by_sha_size_bounded(
        repo,
        [("a.py", sha_a + "\n"), ("b.py", sha_b)],
    )
    assert blobs == {"b.py": "B = 2\n"}


def test_read_blobs_size_bounded_chunks_long_paths_and_does_not_misreport_winerror_206(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.intelligence import _git_runner

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "ok.py").write_text("OK = True\n", encoding="utf-8")
    _commit_all(repo, "add ok")

    long_paths = ["ok.py"] + [
        f"packages/service_{i:04d}/nested/module/subcomponent/{'x' * 55}.py"
        for i in range(400)
    ]

    ls_tree_cmd_lengths: list[int] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if "ls-tree" in cmd:
            ls_tree_cmd_lengths.append(sum(len(str(part)) + 1 for part in cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_git_runner.subprocess, "run", spy_run)

    blobs = _git_runner.read_blobs_size_bounded(repo, "HEAD", long_paths)
    assert blobs == {"ok.py": "OK = True\n"}
    assert len(ls_tree_cmd_lengths) >= 2
    assert all(length <= 20_000 for length in ls_tree_cmd_lengths)

    # Simulate Windows CreateProcess WinError 206 (filename or extension is too long).
    def fake_winerror_206(*args, **kwargs):
        err = FileNotFoundError(2, "The filename or extension is too long")
        err.winerror = 206
        raise err

    monkeypatch.setattr(_git_runner.subprocess, "run", fake_winerror_206)
    with pytest.raises(RuntimeError) as exc_info:
        _git_runner.run_git_bytes(repo, ["status"])
    assert "not found on PATH" not in str(exc_info.value)


def test_read_csv_rows_rejects_non_regular_file_and_post_open_fstat_toctou(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os
    import stat

    from gitlytics.io import rows as rows_mod

    # Directory is not a regular file; must fail before open().
    with pytest.raises(ValueError, match="regular file"):
        rows_mod.read_csv_rows(tmp_path)

    # Simulate TOCTOU race where file grows beyond max_file_bytes between stat() and open().
    csv_path = tmp_path / "race.csv"
    csv_path.write_text("repository,date,views\no/r,2026-01-01,5\n", encoding="utf-8")
    real_fstat = os.fstat

    class _FakeStat:
        def __init__(self, real_st, override_size: int):
            self.st_mode = real_st.st_mode
            self.st_size = override_size

    def fake_fstat(fd: int):
        real_st = real_fstat(fd)
        return _FakeStat(real_st, 1024)

    monkeypatch.setattr(rows_mod.os, "fstat", fake_fstat)
    with pytest.raises(ValueError, match="exceeds maximum allowed size"):
        rows_mod.read_csv_rows(csv_path, max_file_bytes=256)

    # Simulate TOCTOU race where opened fd is no longer a regular file (e.g. FIFO).
    class _FakeFifoStat:
        st_mode = stat.S_IFIFO | 0o600
        st_size = 10

    monkeypatch.setattr(rows_mod.os, "fstat", lambda fd: _FakeFifoStat())
    with pytest.raises(ValueError, match="regular file"):
        rows_mod.read_csv_rows(csv_path, max_file_bytes=1024)


def test_diagnostics_scan_csv_vault_skips_oversized_csv_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.core import diagnostics
    from gitlytics.io import rows as rows_mod

    good_csv = tmp_path / "traffic_2026-01.csv"
    good_csv.write_text(
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        "owner/good,2026-01-10,12,5,3,2,10,1\n",
        encoding="utf-8",
    )
    bad_csv = tmp_path / "traffic_2026-02.csv"
    bad_csv.write_text(
        "repository,date,views,unique_visitors,clones,unique_cloners,stars,forks\n"
        + ("owner/huge,2026-02-10,1,1,1,1,1,1\n" * 20),
        encoding="utf-8",
    )

    real_read_csv_rows = rows_mod.read_csv_rows

    def bounded_read(path, *args, **kwargs):
        return real_read_csv_rows(path, max_file_bytes=200)

    monkeypatch.setattr(diagnostics, "read_csv_rows", bounded_read)

    summary = diagnostics._scan_csv_vault(tmp_path)
    assert summary["exists"] is True
    assert "owner/good" in summary["repositories"]
    assert "owner/huge" not in summary["repositories"]
    assert summary["total_rows"] == 1


def test_run_repo_audit_wires_line_changes_into_god_modules(tmp_path: Path):
    from gitlytics.cli.audit import run_repo_audit

    repo = tmp_path / "godrepo"
    _init_repo(repo)
    (repo / "src").mkdir()
    (repo / "src" / "leaf.py").write_text("LEAF = 1\n", encoding="utf-8")
    (repo / "src" / "caller.py").write_text("from src import hub\nVAL = hub.run()\n", encoding="utf-8")
    # Write a 120-line hub module so total line_changes >= 100 with only 2 touches (< 3).
    hub_lines = ["from src import leaf", "def run():", "    total = leaf.LEAF"]
    hub_lines.extend(f"    total += {i}" for i in range(115))
    hub_lines.append("    return total")
    (repo / "src" / "hub.py").write_text("\n".join(hub_lines) + "\n", encoding="utf-8")
    _commit_all(repo, "feat: add hub module", timestamp=1770000100)

    (repo / "src" / "hub.py").write_text("\n".join(hub_lines) + "\n# second touch\n", encoding="utf-8")
    _commit_all(repo, "fix: refine hub module", timestamp=1770000200)

    result = run_repo_audit(repo, days=3650)
    god_modules = result["god_modules"]
    assert len(god_modules) == 1
    assert god_modules[0]["file"] == "src/hub.py"
    assert god_modules[0]["changes"] >= 100


def test_cli_audit_days_zero_clamps_to_one_instead_of_default_ninety(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from gitlytics.cli import main

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(repo, "init")

    main(["audit", str(repo), "--days", "0", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["days"] == 1


def test_run_repo_audit_ignores_malformed_control_char_tracked_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from gitlytics.cli import audit

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(repo, "init")

    monkeypatch.setattr(
        audit,
        "_list_tracked_paths",
        lambda _root: [
            "app.py",
            "bad\x07dir/package.json",
            ".github/instructions/weird\x01.instructions.md",
        ],
    )

    result = audit.run_repo_audit(repo, days=90)
    assert result["repo_name"] == "repo"
    assert isinstance(result["monorepo_package_graph"], dict)
    assert isinstance(result["agent_readiness"], dict)

