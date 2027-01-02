# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Argument parser and small CLI formatting helpers for Gitlytics."""

from __future__ import annotations

import argparse
import sys

from gitlytics._version import __version__


def _err(message: str) -> None:
    """Write diagnostics to stderr so stdout stays safe for piped payloads."""
    print(message, file=sys.stderr)


def _result_is_empty(result) -> bool:
    """Return True when a fetch yielded no rows for an explicit repo list."""
    if isinstance(result, dict):
        return not result.get("repositories")
    if isinstance(result, list):
        return len(result) == 0
    try:
        import pandas as pd

        if isinstance(result, pd.DataFrame):
            return result.empty
    except Exception:
        pass
    return False


def parse_repo_names(repo_arg: str):
    """Parse a comma-separated 'owner/repo' string into validated repo names."""
    if not repo_arg:
        return None
    from gitlytics.core.validation import validate_owner_repo

    names = [r.strip() for r in repo_arg.split(",")]
    cleaned = []
    for name in names:
        if "/" not in name or name.count("/") != 1:
            raise argparse.ArgumentTypeError(
                f"Invalid repo name {name!r}: expected 'owner/repo' format."
            )
        owner, _, repo = name.partition("/")
        try:
            clean_owner, clean_repo = validate_owner_repo(owner, repo)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc
        cleaned.append(f"{clean_owner}/{clean_repo}")
    return cleaned


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser with fetch, sync, dashboard, and stars commands."""
    # Pin prog so `python -m gitlytics --help` prints "gitlytics" instead of "__main__.py".
    parser = argparse.ArgumentParser(
        prog="gitlytics",
        description="Gitlytics - Git Intelligence for Teams & AI Agents",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"gitlytics {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    gate = subparsers.add_parser("gate", help="Check local change risk without a token.")
    gate.add_argument("--base-ref", help="Compare against this revision (default: head's parent).")
    gate.add_argument("--head-ref", help="Revision to inspect (default: HEAD).")
    gate.add_argument("--files", nargs="+", help="Explicit repository-relative target paths.")
    gate.add_argument("--staged", action="store_true", help="Compare the index with HEAD.")
    gate.add_argument(
        "--mode",
        choices=("advisory", "blocking"),
        default=None,
        help="Gate mode override (defaults to code_guard.pr_gate.mode in .gitlytics.yml, else advisory).",
    )
    gate.add_argument("--sarif-out", metavar="PATH", help="Write SARIF 2.1.0 findings.")
    gate.add_argument("--step-summary", metavar="PATH", help="Append Markdown diagnostics.")
    gate.add_argument("--json", dest="as_json", action="store_true", help="Print risk as JSON.")

    # Fetch subcommand for ad-hoc traffic queries.
    fetch_parser = subparsers.add_parser(
        "fetch", help="Fetch traffic for one or all repositories."
    )
    fetch_parser.add_argument("-t", "--token", help="GitHub Personal Access Token.")
    fetch_parser.add_argument(
        "--repo-name", help="Specific repository or comma-separated list."
    )
    fetch_parser.add_argument(
        "--current",
        action="store_true",
        default=False,
        help="Auto-detect owner/repo from the current directory's .git/config.",
    )
    fetch_parser.add_argument(
        "--print-table", action="store_true", help="Print the ASCII traffic table."
    )
    fetch_parser.add_argument(
        "--return-format",
        choices=["dataframe", "timeseries", "summary", "records"],
        default="dataframe",
        help="Data shape to return.",
    )
    fetch_parser.add_argument(
        "--save-file", help="Path to save the output (.csv or .json)."
    )
    fetch_parser.add_argument(
        "-m",
        "--metrics",
        nargs="*",
        default=None,
        help="Specific metrics to fetch (e.g. views clones).",
    )

    # Sync subcommand for incremental CSV archival and optional cron scheduling.
    sync_parser = subparsers.add_parser(
        "sync", help="Append traffic data to a local CSV database."
    )
    sync_parser.add_argument("-t", "--token", help="GitHub Personal Access Token.")
    sync_parser.add_argument(
        "--repo-name", help="Specific repository or comma-separated list."
    )
    sync_parser.add_argument(
        "--current",
        action="store_true",
        default=False,
        help="Auto-detect owner/repo from the current directory's .git/config.",
    )
    sync_parser.add_argument(
        "--data-dir", default="./data", help="Directory to store CSVs."
    )
    sync_parser.add_argument(
        "--output-mode",
        choices=["monthly", "yearly"],
        default="monthly",
        help="Chunking strategy for CSV files.",
    )
    sync_parser.add_argument(
        "--schedule-cron", help="Cron expression for background daemon mode."
    )
    sync_parser.add_argument(
        "--export-json", help="Path to export the merged historical database as JSON."
    )
    # Private repos are stripped from exported JSON by default unless explicitly opted in.
    sync_parser.add_argument(
        "--no-export-public-only",
        dest="export_public_only",
        action="store_false",
        default=True,
        help=(
            "Include private repositories in the exported JSON. "
            "By default they are stripped for security."
        ),
    )
    sync_parser.add_argument(
        "-m",
        "--metrics",
        nargs="*",
        default=None,
        help="Specific metrics to sync (e.g. views clones).",
    )
    sync_parser.add_argument(
        "--public-only",
        action="store_true",
        default=False,
        help=(
            "When syncing all repositories, skip private ones so their names "
            "and traffic never enter the CSV vault."
        ),
    )

    # Dashboard subcommand for serving the bundled local React UI or offline terminal view.
    dash_parser = subparsers.add_parser(
        "dashboard", help="Serve the local React dashboard or render the offline terminal view."
    )
    dash_parser.add_argument(
        "--host", default="127.0.0.1", help="Host IP (default 127.0.0.1)."
    )
    dash_parser.add_argument(
        "--public-bind",
        action="store_true",
        help="Allow binding to 0.0.0.0 (insecure without reverse-proxy auth).",
    )
    dash_parser.add_argument("--port", type=int, default=8000, help="Port to bind.")
    dash_parser.add_argument(
        "-t", "--token", help="GitHub token for headless TV display."
    )
    dash_parser.add_argument("--data-dir", help="Inject historical CSV database.")
    dash_parser.add_argument(
        "--path",
        default=".",
        help="Repository path for --terminal mode (default current directory).",
    )
    dash_parser.add_argument(
        "--terminal",
        action="store_true",
        default=False,
        help="Render an offline terminal dashboard instead of starting the web server.",
    )
    dash_parser.add_argument(
        "--interactive",
        action="store_true",
        default=False,
        help="Enable optional interactive terminal UI when --terminal is used in a TTY.",
    )
    dash_parser.add_argument(
        "--no-color",
        action="store_true",
        default=False,
        help="Disable ANSI color output in --terminal mode.",
    )

    # Stars subcommand for sampled cumulative star history.
    stars_parser = subparsers.add_parser(
        "stars",
        help="Fetch sampled star history for a repo (auto-detects .git/config if omitted).",
    )
    stars_parser.add_argument(
        "repo",
        nargs="?",
        default=None,
        help="Repository in 'owner/repo' form (optional inside a GitHub checkout).",
    )
    stars_parser.add_argument("-t", "--token", help="GitHub Personal Access Token.")

    # Doctor subcommand for token, scope, rate-limit, agent, MCP, hook, and CSV archive diagnostics.
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Diagnose GitHub token scopes, rate-limit headroom, coding-agent setup, and CSV vault health.",
    )
    doctor_parser.add_argument("-t", "--token", help="GitHub Personal Access Token.")
    doctor_parser.add_argument(
        "--data-dir",
        default="./data",
        help="Directory containing local traffic_*.csv archives (default ./data).",
    )
    doctor_parser.add_argument(
        "--agents",
        action="store_true",
        default=False,
        help="Include coding-agent MCP configuration diagnostics.",
    )
    doctor_parser.add_argument(
        "--mcp",
        action="store_true",
        default=False,
        help="Include local stdio MCP handshake diagnostics.",
    )
    doctor_parser.add_argument(
        "--hooks",
        action="store_true",
        default=False,
        help="Include coding-agent hook installation diagnostics.",
    )
    doctor_parser.add_argument(
        "--offline",
        action="store_true",
        default=False,
        help="Run strictly offline without contacting the GitHub API.",
    )
    doctor_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Report subcommand for CI step summaries and agent-ready maintainer digests.
    report_parser = subparsers.add_parser(
        "report",
        help="Generate a Markdown or JSON maintainer digest from local CSV traffic archives.",
    )
    report_parser.add_argument(
        "repo",
        nargs="?",
        default=None,
        help="Optional 'owner/repo' filter (auto-detects .git/config if archived, else all repos).",
    )
    report_parser.add_argument(
        "--data-dir",
        default="./data",
        help="Directory containing local traffic_*.csv archives (default ./data).",
    )
    report_parser.add_argument(
        "--days",
        type=int,
        default=14,
        help="Rolling lookback window in days (default 14).",
    )
    report_parser.add_argument(
        "--format",
        dest="output_format",
        choices=["md", "json"],
        default="md",
        help="Output format: 'md' (Markdown) or 'json' (default md).",
    )

    # Local pure-Git offline analyzer (zero API tokens or network calls required).
    analyze_parser = subparsers.add_parser(
        "analyze",
        help="Analyze a local Git checkout offline (velocity, bus factor, churn hotspots).",
    )
    analyze_parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Path to the local Git repository (default current directory).",
    )
    analyze_parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Lookback window in days (default 90).",
    )
    analyze_parser.add_argument(
        "--files",
        nargs="+",
        default=None,
        help="Evaluate specific target file paths with the pre-edit behavioral risk gate.",
    )
    analyze_parser.add_argument(
        "--staged",
        action="store_true",
        default=False,
        help="Evaluate currently staged Git files with the pre-edit behavioral risk gate.",
    )
    analyze_parser.add_argument(
        "--bucket",
        choices=["source_code", "tests", "docs", "config_manifest", "all"],
        default="source_code",
        help="File classification bucket filter for hotspots and coupling (default source_code).",
    )
    analyze_parser.add_argument(
        "--profile",
        choices=["auto", "solo_oss", "team"],
        default="auto",
        help="Scoring profile mode override: auto, solo_oss, or team (default auto).",
    )
    analyze_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Local pure-Git offline repository audit combining public intelligence modules.
    audit_parser = subparsers.add_parser(
        "audit",
        help="Run a pure-Git repository audit (agent readiness, CODEOWNERS drift, god modules, package graph, AI durability).",
    )
    audit_parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Path to the local Git repository (default current directory).",
    )
    audit_parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Lookback window in days (default 90).",
    )
    audit_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    audit_parser.add_argument(
        "--mermaid",
        action="store_true",
        help="Emit a Mermaid architecture/package dependency graph.",
    )
    audit_parser.add_argument(
        "--baseline",
        default=None,
        help="Path to a previous audit JSON file to compute baseline deltas.",
    )
    audit_parser.add_argument(
        "--workspace",
        default=None,
        help="Directory containing multiple Git repositories to audit together.",
    )

    # Native coding-agent hook installer and fast offline pre-edit risk check.
    hook_parser = subparsers.add_parser(
        "hook",
        help="Install, remove, or run coding-agent pre-edit risk hooks.",
    )
    hook_sub = hook_parser.add_subparsers(
        dest="hook_command",
        required=True,
        help="Hook actions",
    )
    hook_install = hook_sub.add_parser(
        "install",
        help="Install Gitlytics hooks into coding-agent config files.",
    )
    hook_install.add_argument(
        "--agent",
        choices=("claude", "codex", "cursor", "all"),
        required=True,
        help="Target coding agent (claude, codex, cursor, or all).",
    )
    hook_install.add_argument(
        "--scope",
        choices=("project", "user"),
        default="project",
        help="Install in project config or user home config (default: project).",
    )
    hook_install.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned changes without modifying files.",
    )
    hook_install.add_argument(
        "--blocking",
        action="store_true",
        help="Configure hook command to exit 2 on high/critical risk.",
    )
    hook_install.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    hook_remove = hook_sub.add_parser(
        "remove",
        help="Remove Gitlytics hooks from coding-agent config files.",
    )
    hook_remove.add_argument(
        "--agent",
        choices=("claude", "codex", "cursor", "all"),
        required=True,
        help="Target coding agent (claude, codex, cursor, or all).",
    )
    hook_remove.add_argument(
        "--scope",
        choices=("project", "user"),
        default="project",
        help="Remove from project config or user home config (default: project).",
    )
    hook_remove.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned removals without modifying files.",
    )
    hook_remove.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    hook_check = hook_sub.add_parser(
        "check",
        help="Run a fast offline pre-edit risk check and print JSON to stdout.",
    )
    hook_check.add_argument(
        "--path",
        default=".",
        help="Path to the local Git repository (default current directory).",
    )
    hook_check.add_argument(
        "--files",
        nargs="*",
        default=None,
        help="Optional explicit repository-relative target file paths.",
    )
    hook_check.add_argument(
        "--blocking",
        action="store_true",
        help="Exit with code 2 when high/critical risk or staged test deletion is detected.",
    )
    hook_check.add_argument(
        "--budget-ms",
        type=float,
        default=250.0,
        help="Soft latency budget in milliseconds (default: 250.0).",
    )

    # Pure-Git test impact mapper and test-deletion guard.
    test_impact_parser = subparsers.add_parser(
        "test-impact",
        help="Map changed or specified source files to impacted tests using pure Git signals.",
    )
    test_impact_parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Path to the local Git repository (default current directory).",
    )
    test_impact_parser.add_argument(
        "--files",
        nargs="*",
        default=None,
        help="Optional explicit repository-relative target file paths.",
    )
    test_impact_parser.add_argument(
        "--staged",
        action="store_true",
        default=False,
        help="Include currently staged Git files.",
    )
    test_impact_parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Lookback window in days for co-change history (default: 90).",
    )
    test_impact_parser.add_argument(
        "--max-tests",
        type=int,
        default=50,
        help="Maximum number of impacted tests to return (default: 50).",
    )
    test_impact_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Local stdio MCP server subcommand (privacy-first offline CSV vault + SDK).
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Start the local Gitlytics MCP server over stdio or run offline MCP diagnostics.",
    )
    mcp_parser.add_argument(
        "mcp_action",
        nargs="?",
        choices=("check", "list-tools", "capabilities", "diagnose"),
        default=None,
        help="Optional diagnostic action (omit to launch the stdio MCP server).",
    )
    mcp_parser.add_argument(
        "--data-dir",
        default="./data",
        help="Directory containing local traffic_*.csv archives (default ./data).",
    )
    mcp_parser.add_argument(
        "--allowed-root",
        default=None,
        help="Optional canonical workspace root for local MCP file/Git operations.",
    )
    mcp_parser.add_argument(
        "--api-base",
        default="https://api.gitlytics.dev",
        help="Hosted Gitlytics API base URL for widget embed generation.",
    )
    mcp_parser.add_argument(
        "--readonly",
        action="store_true",
        default=False,
        help="Disable mutating MCP tools such as local_sync_archive.",
    )
    mcp_parser.add_argument(
        "--lockdown",
        action="store_true",
        default=False,
        help="Redact untrusted commit messages, branch names, author names, and policy free-text from MCP outputs.",
    )
    mcp_parser.add_argument(
        "--toolsets",
        default=None,
        help=(
            "Comma-separated MCP toolsets to expose: all, vault, git, widgets "
            "(overrides GITLYTICS_MCP_TOOLSETS; default: all)."
        ),
    )
    mcp_parser.add_argument(
        "--exclude-tools",
        default=None,
        help=(
            "Comma-separated MCP tool names to disable "
            "(overrides GITLYTICS_MCP_EXCLUDE_TOOLS; wins over --toolsets)."
        ),
    )
    mcp_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output for diagnostic actions.",
    )

    # Pre-release readiness gate and exported-symbol breaking-change check.
    release_parser = subparsers.add_parser(
        "release-check",
        help="Evaluate local pre-release readiness and exported symbol breaking changes.",
    )
    release_parser.add_argument(
        "--since-tag",
        default=None,
        help="Base Git tag or ref to diff against HEAD (auto-detects latest tag if omitted).",
    )
    release_parser.add_argument(
        "--base",
        default=None,
        help="Base Git tag, branch, or commit ref to compare against --head (cannot be combined with --since-tag).",
    )
    release_parser.add_argument(
        "--head",
        default="HEAD",
        help="Head Git tag, branch, or commit ref to inspect (default HEAD).",
    )
    release_parser.add_argument(
        "--expected-head-sha",
        default=None,
        help="Previously reviewed head commit SHA; marks output outdated if resolved head differs.",
    )
    release_parser.add_argument(
        "--expected-base-sha",
        default=None,
        help="Previously reviewed base commit SHA; marks output outdated if resolved base differs.",
    )
    release_parser.add_argument(
        "--require-ready",
        action="store_true",
        default=False,
        help="Exit with code 1 for any non-ready verdict (caution, hold, insufficient_evidence, or outdated).",
    )
    release_parser.add_argument(
        "--suggest-version",
        action="store_true",
        default=False,
        help="Suggest next SemVer version from detected changes without modifying files.",
    )
    release_parser.add_argument(
        "--current-version",
        default=None,
        help="Current SemVer version string used with --suggest-version.",
    )
    release_parser.add_argument(
        "--channel",
        choices=("alpha", "beta", "rc"),
        default=None,
        help="Optional prerelease channel for --suggest-version.",
    )
    release_parser.add_argument(
        "--changelog",
        nargs="?",
        const="md",
        choices=("md", "markdown", "json"),
        default=None,
        help="Render redacted release notes draft in Markdown (default) or JSON.",
    )
    release_parser.add_argument(
        "--template",
        choices=("developer", "end_user", "github", "security", "engineering", "migration"),
        default="github",
        help="Template used with --changelog (default github).",
    )
    release_parser.add_argument(
        "--path",
        default=".",
        help="Path to the local Git repository (default current directory).",
    )
    release_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Compact coverage parsing and zero-bloat upload subcommands.
    coverage_parser = subparsers.add_parser(
        "coverage",
        help="Parse and upload compact LCOV or Cobertura coverage summaries.",
    )
    coverage_sub = coverage_parser.add_subparsers(
        dest="coverage_command", help="Coverage actions"
    )
    cov_upload = coverage_sub.add_parser(
        "upload",
        help="Parse a coverage file locally and upload a compact <= 50 KB summary.",
    )
    cov_upload.add_argument(
        "file",
        help="Path to LCOV (lcov.info) or Cobertura XML (coverage.xml) report.",
    )
    cov_upload.add_argument(
        "--repo",
        required=True,
        help="Target repository in 'owner/repo' format.",
    )
    cov_upload.add_argument(
        "--sha",
        default=None,
        help="Commit SHA for the coverage snapshot (auto-detects git HEAD if omitted).",
    )
    cov_upload.add_argument(
        "--api-url",
        default="https://api.gitlytics.dev",
        help="Gitlytics API base URL (default https://api.gitlytics.dev).",
    )
    cov_upload.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Interactive coding-agent MCP configuration helper.
    setup_parser = subparsers.add_parser(
        "setup",
        aliases=["install-mcp"],
        help="Detect coding agents and configure Gitlytics MCP safely.",
    )
    setup_parser.add_argument(
        "--target",
        default=None,
        help="Comma-separated agent names (antigravity, claude, codex, cursor, opencode).",
    )
    setup_parser.add_argument(
        "--scope",
        choices=("global", "project"),
        default="global",
        help="Write global user config or project-local config (default: global).",
    )
    setup_parser.add_argument(
        "--mode",
        choices=("cloud", "local"),
        default="cloud",
        help="Configure hosted Cloud MCP (OAuth 2.1) or local stdio MCP (default: cloud).",
    )
    setup_parser.add_argument(
        "--toolset",
        choices=("core", "security", "triage", "showcase", "docs"),
        default=None,
        help="Optional Cloud MCP toolset endpoint (/mcp/x/<toolset>).",
    )
    setup_parser.add_argument(
        "--data-dir",
        default="./data",
        help="Data directory for --mode local (default: ./data).",
    )
    setup_parser.add_argument(
        "--yes",
        action="store_true",
        help="Apply changes without interactive confirmation prompts.",
    )
    setup_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned changes without modifying any files.",
    )
    setup_parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print MCP config snippets without touching files.",
    )
    setup_parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove exact Gitlytics MCP entries created by setup.",
    )

    # Reversible digest-verified coding-agent onboarding (`gitlytics init`).
    init_parser = subparsers.add_parser(
        "init",
        help="Preview and apply reversible, digest-verified coding-agent MCP setup.",
    )
    init_parser.add_argument(
        "--agent",
        default="cursor",
        help="Target coding agent name (or comma-separated list, or 'all').",
    )
    init_parser.add_argument(
        "--scope",
        choices=("project", "user"),
        default="project",
        help="Write project-local config or user home config (default: project).",
    )
    init_parser.add_argument(
        "--mode",
        choices=("local", "cloud"),
        default="local",
        help="Configure local stdio MCP or hosted Cloud MCP (default: local).",
    )
    init_parser.add_argument(
        "--data-dir",
        default="./data",
        help="Data directory for --mode local (default: ./data).",
    )
    init_parser.add_argument(
        "--toolset",
        choices=("core", "security", "triage", "showcase", "docs"),
        default=None,
        help="Optional Cloud MCP toolset endpoint.",
    )
    init_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview setup diff without modifying any files.",
    )
    init_parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Never prompt for confirmation (requires --apply to write files).",
    )
    init_parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the verified setup plan atomically.",
    )
    init_parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove exact managed Gitlytics entries instead of adding them.",
    )
    init_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    # Offline pure-Git summary, context, and focused local views.
    # Each command only accepts the flags it actually uses so unused options fail fast.
    def _add_view_output_flags(vp: argparse.ArgumentParser) -> None:
        vp.add_argument("--path", default=".", help="Path to the local Git repository (default .).")
        vp.add_argument(
            "--output",
            choices=("text", "markdown", "json"),
            default="text",
            help="Output format (default text).",
        )
        vp.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output.")

    def _add_context_flags(vp: argparse.ArgumentParser) -> None:
        vp.add_argument("--staged", action="store_true", default=False, help="Inspect staged changes.")
        vp.add_argument("--base-ref", default=None, help="Base Git revision for comparison.")
        vp.add_argument("--file", "--files", dest="files", nargs="+", default=None, help="Explicit target file paths.")
        vp.add_argument("--budget", type=int, default=4000, help="Estimated token budget cap (default 4000).")

    def _add_days_flag(vp: argparse.ArgumentParser) -> None:
        vp.add_argument("--days", type=int, default=90, help="Lookback window in days (default 90).")

    for view_name, view_help, extra in (
        ("context", "Build a bounded offline context packet for changed or specified files.", "context"),
        ("explain-risk", "Explain offline risk signals, blockers, and suggested tests.", "context"),
        ("changes", "Summarize changed files and impacted tests offline.", "context"),
        ("hotspots", "List high-churn source hotspots offline.", "days"),
        ("ownership", "Report bus factor and file ownership distribution offline.", "days"),
        ("coupling", "Report temporally coupled file pairs offline.", "days"),
        ("compare", "Compare revisions for release readiness and breaking symbols offline.", "compare"),
        ("summary", "Render a concise offline repository intelligence summary.", "days"),
    ):
        vp = subparsers.add_parser(view_name, help=view_help)
        _add_view_output_flags(vp)
        if extra == "context":
            _add_context_flags(vp)
        elif extra == "days":
            _add_days_flag(vp)
        else:
            vp.add_argument("--base-ref", default=None, help="Base Git revision for comparison.")
            vp.add_argument("--head-ref", default="HEAD", help="Head Git revision for comparison.")

    # Explicit multi-repository workspace registry and offline analysis.
    ws_parser = subparsers.add_parser(
        "workspace",
        help="Register and analyze explicit local repository roots offline.",
    )
    ws_sub = ws_parser.add_subparsers(dest="workspace_action", required=True, help="Workspace actions")
    for ws_act, ws_help in (
        ("init", "Preview or write a workspace registry file with explicit repository roots."),
        ("list", "List registered repository roots."),
        ("analyze", "Analyze registered repository roots offline."),
        ("report", "Generate an offline multi-repository summary report."),
    ):
        wp = ws_sub.add_parser(ws_act, help=ws_help)
        wp.add_argument("--config", default=".gitlytics-workspace.json", help="Workspace config file path.")
        wp.add_argument("--root", "--roots", "--repos", dest="repos", nargs="+", default=None, help="Explicit repository roots.")
        wp.add_argument("--days", type=int, default=30, help="Lookback window in days (default 30).")
        wp.add_argument("--data-dir", default=None, help="Optional CSV traffic vault directory.")
        wp.add_argument("--dry-run", action="store_true", default=False, help="Preview without writing.")
        wp.add_argument("--apply", action="store_true", default=False, help="Write workspace config.")
        wp.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output.")

    # Offline CSV vault inspection, backup, restore, repair, and migration.
    vault_parser = subparsers.add_parser(
        "vault",
        help="Inspect, back up, restore, import, export, repair, or migrate local CSV traffic vaults.",
    )
    vault_sub = vault_parser.add_subparsers(dest="vault_command", required=True, help="Vault actions")
    for v_act, v_help in (
        ("status", "Inspect vault files, schemas, missing dates, duplicates, and conflicts."),
        ("verify", "Verify vault integrity and exit 2 if attention is needed."),
        ("backup", "Create a checksum-verified backup of the CSV vault (preview by default)."),
        ("restore", "Restore a CSV vault from a manifest-verified backup (preview by default)."),
        ("import", "Import CSV archives from an explicit source directory (preview by default)."),
        ("export", "Export verified CSV archives to an explicit destination (preview by default)."),
        ("repair", "Plan or apply safe duplicate/schema repair with pre-mutation backup."),
        ("migrate", "Upgrade legacy CSV headers to canonical headers (preview by default)."),
    ):
        vsub = vault_sub.add_parser(v_act, help=v_help)
        vsub.add_argument("--data-dir", default="./data", help="CSV vault directory (default ./data).")
        vsub.add_argument("--source", default=None, help="Explicit source directory.")
        vsub.add_argument("--dest", "--destination", dest="destination", default=None, help="Explicit destination directory.")
        vsub.add_argument("--backup", default=None, help="Explicit backup directory.")
        vsub.add_argument("--plan-digest", default=None, help="Verified plan digest for `vault repair --apply`.")
        vsub.add_argument("--dry-run", action="store_true", default=False, help="Preview without mutating files.")
        vsub.add_argument("--apply", action="store_true", default=False, help="Apply mutating operation.")
        vsub.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output.")

    return parser
