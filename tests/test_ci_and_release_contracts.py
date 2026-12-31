"""Offline tests for release workflows, action SHA pinning, and version consistency."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
PUBLISH = WORKFLOWS_DIR / "publish.yml"
SHA = re.compile(r"^[0-9a-f]{40}$")
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", re.MULTILINE)


def _uses(path: Path) -> list[str]:
    return USES.findall(path.read_text(encoding="utf-8"))


def test_every_workflow_action_is_pinned_to_a_commit() -> None:
    workflows = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert workflows, "expected at least one workflow file"
    for workflow in workflows:
        for reference in _uses(workflow):
            if reference.startswith("./"):
                continue
            assert "@" in reference, reference
            _, revision = reference.rsplit("@", 1)
            assert SHA.fullmatch(revision), (
                f"{workflow.name}: {reference} must be pinned to a 40-character SHA"
            )


def test_publish_workflow_enables_attestations() -> None:
    text = PUBLISH.read_text(encoding="utf-8")

    assert "attestations: true" in text
    assert re.search(r"^\s*id-token:\s*write", text, re.MULTILINE)


def test_publish_workflow_has_concurrency_and_tests_the_released_commit() -> None:
    text = PUBLISH.read_text(encoding="utf-8")

    assert re.search(r"^concurrency:", text, re.MULTILINE)
    assert "group: pypi-${{ github.event.release.tag_name }}" in text
    assert "cancel-in-progress: false" in text
    assert re.search(r"^  pypi-publish:", text, re.MULTILINE)
    assert "needs: test" in text

    test_job = text.split("  test:", 1)[1].split("  pypi-publish:", 1)[0]
    assert "ref: ${{ github.event.release.tag_name }}" in test_job
    assert "pytest" in test_job

    publish_job = text.split("  pypi-publish:", 1)[1]
    assert "actions/download-artifact@" in publish_job
    assert "actions/checkout@" not in publish_job


def test_public_surfaces_use_the_live_slug() -> None:
    # `llms-full.txt` is a hosted-site document; the local library bundle
    # intentionally drops it, so only the README is checked here.
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    assert "gitlytics-action" not in text, readme
    assert "gitlytics-traffic-monitor-automation" not in text, readme


def test_ci01_release_is_built_from_the_declared_version() -> None:
    """Verify the release workflow rebuilds the declared version and matches static/index.html."""
    import re
    import tomllib

    import gitlytics

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = pyproject["project"]["version"]

    assert declared == gitlytics.__version__, (
        "pyproject.toml and gitlytics.__version__ disagree - the declared "
        "version is the single source of truth"
    )

    index_html = (ROOT / "src" / "gitlytics" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    match = re.search(r'"softwareVersion":\s*"([^"]+)"', index_html)
    assert match, "static/index.html has no softwareVersion"
    assert match.group(1) == declared, (
        "the shipped dashboard advertises a stale version"
    )

    text = PUBLISH.read_text(encoding="utf-8")
    assert "rm -rf build dist" in text
    assert "python -m build" in text
    assert "twine upload" not in text


def test_packaging_workflow_verifies_opencode_template_and_py_typed() -> None:
    packaging = WORKFLOWS_DIR / "packaging.yml"
    text = packaging.read_text(encoding="utf-8")
    assert "gitlytics/py.typed" in text
    assert "gitlytics/integrations/opencode/server.ts" in text
    assert "gitlytics/static/index.html" in text


def test_cli_wires_new_offline_commands_and_preserves_mcp_stdio_and_uninstall(tmp_path: Path) -> None:
    import json

    from gitlytics.cli.onboarding import apply_setup, compute_plan_digest, plan_setup
    from gitlytics.cli.parser import build_parser

    parser = build_parser()

    # Bare mcp + flags still parse without mcp_action
    a_mcp = parser.parse_args(["mcp", "--data-dir", "./data", "--readonly", "--lockdown"])
    assert a_mcp.command == "mcp"
    assert a_mcp.mcp_action is None
    assert a_mcp.readonly is True
    assert a_mcp.lockdown is True

    # Diagnostic mcp actions parse cleanly
    a_mcp_list = parser.parse_args(["mcp", "list-tools", "--json"])
    assert a_mcp_list.command == "mcp"
    assert a_mcp_list.mcp_action == "list-tools"

    # New CLI commands parse cleanly
    assert parser.parse_args(["init", "--agent", "cursor", "--scope", "project", "--dry-run"]).command == "init"
    assert parser.parse_args(["doctor", "--agents", "--mcp", "--hooks", "--offline", "--json"]).offline is True
    assert parser.parse_args(["context", "--staged", "--budget", "2000", "--json"]).command == "context"
    assert parser.parse_args(["explain-risk", "--json"]).command == "explain-risk"
    assert parser.parse_args(["changes", "--json"]).command == "changes"
    assert parser.parse_args(["hotspots", "--days", "30", "--json"]).command == "hotspots"
    assert parser.parse_args(["ownership", "--days", "30", "--json"]).command == "ownership"
    assert parser.parse_args(["coupling", "--days", "30", "--json"]).command == "coupling"
    assert parser.parse_args(["compare", "--json"]).command == "compare"
    assert parser.parse_args(["summary", "--json"]).command == "summary"
    assert parser.parse_args(["workspace", "list", "--json"]).workspace_action == "list"
    assert parser.parse_args(["vault", "status", "--data-dir", "./data", "--json"]).vault_command == "status"
    assert parser.parse_args(["dashboard", "--terminal", "--no-color"]).terminal is True

    # Uninstallation preserves unmanaged sibling settings
    proj = tmp_path / "proj"
    cfg = proj / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        json.dumps({"mcpServers": {"unmanaged": {"url": "https://example.org/mcp"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    p_add = plan_setup(root=proj, agent="cursor", scope="project", mode="local", data_dir="./data")
    apply_setup(p_add, expected_digest=compute_plan_digest(p_add), apply=True)
    p_rm = plan_setup(root=proj, agent="cursor", scope="project", mode="local", data_dir="./data", uninstall=True)
    apply_setup(p_rm, expected_digest=compute_plan_digest(p_rm), apply=True)
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after == {"mcpServers": {"unmanaged": {"url": "https://example.org/mcp"}}}
