# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Exercise Git snapshots, portable diagnostics, and the composite Action offline."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "gate" / "run_gate.py"
MARKER = "<!-- gitlytics:pr-risk-gate -->"
POLICY = """\
deny_new_cycles: true
rules:
  - id: sensitive
    pattern: 'private/**'
    severity: high
    message: Review carefully
"""


def git(*args, data=None):
    return subprocess.run(
        ["git", *args], check=True, input=data.encode() if data else None, capture_output=True
    ).stdout.decode().strip()


def snapshot(parent=None):
    # Build fixtures only in pytest's disposable repository, without running hooks.
    tree = git("write-tree")
    parents = [f"parent {parent}\n"] if parent else []
    who = "Dev <dev@example.org> 1609459200 +0000\n"
    raw = f"tree {tree}\n{''.join(parents)}author {who}committer {who}\nfixture\n"
    return git("hash-object", "-w", "-t", "commit", "--stdin", data=raw)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    git("init", "--template=")
    Path(".gitlytics.yml").write_text(POLICY)
    Path("a.py").write_text("import b\n")
    Path("b.py").write_text("pass\n")
    git("add", ".")
    base = snapshot()
    git("update-ref", "HEAD", base)
    return base


def gate(*args):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); from gitlytics.cli import main; main()",
         "gate", *args],
        capture_output=True, text=True, encoding="utf-8",
    )


def test_sarif_locations_and_levels_cover_all_findings():
    from gitlytics.intelligence.sarif import build_sarif_report

    report = build_sarif_report({
        "hotspot_matches": [{"file": "src/hot #1.py", "touches": 9}],
        "missing_cochange_files": [{"file": "partner.py", "coupled_with": "edit.py"}],
        "matched_rules": [{"id": "critical", "severity": "high", "matched_files": ["a.py", "b.py"]}],
        "new_cycles": [["x.py", "y.py", "x.py"]],
    }, tool_version="1.2.3")
    assert report["version"] == "2.1.0"
    run, = report["runs"]
    driver = run["tool"]["driver"]
    assert (driver["name"], driver["version"]) == ("Gitlytics", "1.2.3")
    assert {r["ruleId"] for r in run["results"]} <= {r["id"] for r in driver["rules"]}
    levels = {}
    for result in run["results"]:
        assert result["message"]["text"]
        location = result["locations"][0]["physicalLocation"]
        levels[location["artifactLocation"]["uri"]] = result["level"]
    assert levels == {
        "src/hot%20%231.py": "warning", "edit.py": "warning",
        "a.py": "error", "b.py": "error", "x.py": "error",
    }


def test_staged_uses_index_for_rules_and_paths_and_appends_even_when_blocking(repo):
    Path("private").mkdir()
    Path("private/a b.py").write_text("pass\n")
    git("add", "private")
    Path(".gitlytics.yml").write_text("")
    Path("a.py").write_text("import os\n")
    summary = Path("summary.md")
    summary.write_text("Prior step\n")
    for mode, expected in (("advisory", 0), ("blocking", 1)):
        run = gate("--staged", "--mode", mode, "--json", "--step-summary", str(summary),
                   "--sarif-out", "report.sarif")
        assert run.returncode == expected, run.stderr
        risk = json.loads(run.stdout)
        assert risk["target_files"] == ["private/a b.py"]
        assert risk["risk_level"] == "high"
        assert "private/a%20b.py" in Path("report.sarif").read_text()
    assert summary.read_text().startswith("Prior step\n")
    assert summary.read_text().count("## Gitlytics") == 2
    assert "Review carefully" in summary.read_text()


def test_staged_cycle_ignores_unstaged_edits_and_never_imports_source(repo):
    Path("b.py").write_text("import a\nopen('executed', 'w').close()\n")
    git("add", "b.py")
    Path("b.py").write_text("pass\n")
    run = gate("--staged", "--mode", "blocking", "--json")
    assert run.returncode == 1, run.stderr
    assert json.loads(run.stdout)["new_cycles"] == [["a.py", "b.py", "a.py"]]
    assert not Path("executed").exists()


def test_ref_range_reads_unchecked_out_commits_and_excludes_baseline_cycles(repo):
    Path("b.py").write_text("import a\n")
    git("add", "b.py")
    head = snapshot(repo)
    Path("notes.md").write_text("changed")
    git("add", "notes.md")
    next_head = snapshot(head)
    Path(".gitlytics.yml").write_text("")
    Path("b.py").write_text("pass\n")
    blocked = gate("--base-ref", repo, "--head-ref", head, "--mode", "blocking", "--json")
    assert blocked.returncode == 1, blocked.stderr
    assert json.loads(blocked.stdout)["target_files"] == ["b.py"]
    clean = gate("--base-ref", head, "--head-ref", next_head, "--mode", "blocking", "--json")
    assert clean.returncode == 0, clean.stderr
    risk = json.loads(clean.stdout)
    assert risk["target_files"] == ["notes.md"]
    assert not risk["new_cycles"]


def test_files_and_bad_refs_do_not_silently_fall_back_to_head(repo):
    run = gate("--files", "private/new.py", "public.py", "--json", "--mode", "blocking")
    assert run.returncode == 1, run.stderr
    assert json.loads(run.stdout)["target_files"] == ["private/new.py", "public.py"]
    bad = gate("--base-ref=--help")
    assert bad.returncode == 2 and "ref" in bad.stderr.lower()
    assert "Traceback" not in bad.stderr


def test_hook_and_action_are_zero_secret():
    yaml = pytest.importorskip("yaml")
    action = yaml.safe_load((ROOT / "gate/action.yml").read_text())
    assert action["runs"]["using"] == "composite"
    inputs = action["inputs"]
    assert not any(v.get("required") for v in inputs.values())
    assert {k: inputs[k]["default"] for k in ("mode", "post-comment", "upload-sarif")} == {
        "mode": "", "post-comment": "true", "upload-sarif": "false",
    }
    assert {"coverage-file", "base-ref"} <= inputs.keys()
    assert "secrets." not in json.dumps(action)
    upload, = [step for step in action["runs"]["steps"] if "upload-sarif@" in step.get("uses", "")]
    assert "upload-sarif" in upload["if"] and "always()" in upload["if"]
    hooks = yaml.safe_load((ROOT / ".pre-commit-hooks.yaml").read_text())
    assert isinstance(hooks, list) and len(hooks) >= 1
    assert "secrets." not in json.dumps(hooks)
    by_id = {entry["id"]: entry for entry in hooks}
    assert "gitlytics-risk-gate" in by_id
    hook = by_id["gitlytics-risk-gate"]
    assert not hook["pass_filenames"]
    assert hook["entry"] == "gitlytics gate --staged --mode advisory"
    for entry in hooks:
        assert not entry.get("pass_filenames", False)
        assert entry.get("language") == "python"


def test_action_on_fork_preserves_summary_and_exit_code_without_workspace_imports(repo, tmp_path):
    Path("private").mkdir()
    Path("private/key.py").write_text("pass\n")
    git("add", "private")
    head = snapshot(repo)
    Path("gitlytics.py").write_text("raise RuntimeError('workspace import')\n")
    Path("event.json").write_text(json.dumps({"number": 12, "pull_request": {
        "base": {"sha": repo, "repo": {"full_name": "org/base"}},
        "head": {"sha": head, "repo": {"full_name": "fork/base", "fork": True}},
    }}))
    env = dict(os.environ, GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH="event.json",
               GITHUB_REPOSITORY="org/base", GITHUB_STEP_SUMMARY="summary.md",
               GITHUB_OUTPUT="outputs", RUNNER_TEMP=str(tmp_path), INPUT_MODE="blocking",
               INPUT_POST_COMMENT="true", INPUT_UPLOAD_SARIF="true", GITHUB_TOKEN="")
    run = subprocess.run([sys.executable, "-I", "-S", str(RUNNER)], env=env, capture_output=True)
    assert run.returncode == 1, run.stderr
    assert "Review carefully" in Path("summary.md").read_text()
    assert not Path("outputs").exists() or not Path("outputs").read_text()


def test_comment_updates_only_own_marker_and_fails_open_on_permissions():
    runner = runpy.run_path(str(RUNNER))
    calls = []
    old = {"id": 7, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nold"}

    def request(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET":
            if "page=1" in path.split("&")[-1]:
                return [dict(old, user={"login": "contributor"})] * 100
            return [old]
        old["body"] = body
        return {}

    runner["post_comment"](request, 4, "new")
    runner["post_comment"](request, 4, "new")
    assert [c for c in calls if c[0] != "GET"] == [
        ("PATCH", "issues/comments/7", MARKER + "\nnew")
    ]

    def denied(*args):
        raise PermissionError("403")

    runner["post_comment"](denied, 4, "no access")
    calls.clear()
    runner["post_comment"](lambda *args: calls.append(args) or [], 4, "first")
    assert calls[-1] == ("POST", "issues/4/comments", MARKER + "\nfirst")
