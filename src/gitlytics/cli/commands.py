# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Command handlers and entrypoint for the Gitlytics CLI."""

from __future__ import annotations

import argparse
import importlib
import os
import sys

from gitlytics.exceptions import (
    GitHubAPIError,
    GitHubRateLimitError,
    NoTrafficDataError,
    StargazersRestrictedError,
    TokenExpiredError,
)

from .parser import _err, _result_is_empty, build_parser, parse_repo_names

_LAZY_HANDLERS: dict[str, tuple[str, str]] = {
    "fetch_traffic": ("gitlytics.sdk", "fetch_traffic"),
    "sync": ("gitlytics.sdk", "sync"),
    "serve_dashboard": ("gitlytics.sdk", "serve_dashboard"),
    "fetch_star_history": ("gitlytics.core.stars", "fetch_star_history"),
}


def __getattr__(name: str):
    """Lazily resolve SDK/core entrypoints for monkeypatching without eager startup imports."""
    target = _LAZY_HANDLERS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)


def _resolve_handler(name: str):
    """Return a test-patched handler if present in module globals, else import lazily."""
    patched = globals().get(name)
    if patched is not None:
        return patched
    module_name, attr_name = _LAZY_HANDLERS[name]
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)

# Ensure Unicode symbols render cleanly on Windows consoles (cp1252 / cmd / PowerShell).
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _resolve_repo_arg(repo_name: str | None, use_current: bool) -> str | None:
    """Resolve explicit --repo-name or infer 'owner/repo' from .git/config when --current is set."""
    if repo_name:
        return repo_name
    if not use_current:
        return None
    from gitlytics.core.git_config import detect_repo_from_git_config

    detected = detect_repo_from_git_config()
    if not detected:
        _err("❌ Error: --current specified, but no GitHub remote was found in .git/config.")
        sys.exit(2)
    return detected


def _cmd_fetch(args, token: str) -> None:
    """Execute the `gitlytics fetch` subcommand."""
    raw_repo = _resolve_repo_arg(args.repo_name, getattr(args, "current", False))
    try:
        repos = parse_repo_names(raw_repo)
    except argparse.ArgumentTypeError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(2)

    try:
        fetch_fn = _resolve_handler("fetch_traffic")
        result = fetch_fn(
            token=token,
            repo_name=repos,
            print_table=args.print_table,
            return_format=args.return_format,
            save_file=args.save_file,
            metrics=args.metrics,
        )
    except (TokenExpiredError, GitHubRateLimitError, GitHubAPIError) as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(1)
    except ImportError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(1)
    except ValueError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(2)

    # An explicit repo list returning no rows signals a bad token, scope, or repo name.
    if raw_repo and _result_is_empty(result):
        _err("❌ Error: no traffic data returned for the requested repository list.")
        sys.exit(1)

    if not args.print_table and not args.save_file:
        if isinstance(result, list):
            print(
                f"Fetch successful. {len(result)} record(s) returned. "
                "Use --save-file to save results."
            )
            return
        if isinstance(result, dict):
            print("Fetch successful. Use --print-table or --save-file to see results.")
            return
        try:
            import pandas as pd

            if isinstance(result, pd.DataFrame):
                repo_count = result["repository"].nunique() if not result.empty else 0
                print(
                    f"Fetch successful. {len(result)} row(s) across {repo_count} repo(s)."
                )
                print("First 5 rows:")
                print(result.head().to_string(index=False))
            else:
                print(
                    "Fetch successful. Use --print-table or --save-file to see results."
                )
        except Exception:
            print("Fetch successful. Use --print-table or --save-file to see results.")


def _cmd_sync(args, token: str) -> None:
    """Execute the `gitlytics sync` subcommand."""
    raw_repo = _resolve_repo_arg(args.repo_name, getattr(args, "current", False))
    try:
        repos = parse_repo_names(raw_repo)
    except argparse.ArgumentTypeError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(2)

    try:
        sync_fn = _resolve_handler("sync")
        rows = sync_fn(
            token=token,
            repo_name=repos,
            data_dir=args.data_dir,
            output_mode=args.output_mode,
            schedule_cron=args.schedule_cron,
            export_json=args.export_json,
            export_public_only=args.export_public_only,
            metrics=args.metrics,
            public_only=args.public_only,
        )
    except (
        TokenExpiredError,
        GitHubRateLimitError,
        GitHubAPIError,
        NoTrafficDataError,
    ) as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(1)
    except ValueError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(2)

    # Report zero synced rows as a failure so CI schedules never silently pass.
    if isinstance(rows, int) and rows == 0:
        _err("❌ Error: no traffic data returned; nothing was synced.")
        sys.exit(1)
    if isinstance(rows, int):
        print(f"Sync complete. {rows} row(s) synced.")


_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def _cmd_dashboard(args, token: str | None) -> None:
    """Execute the `gitlytics dashboard` subcommand."""
    if getattr(args, "terminal", False):
        from pathlib import Path

        from gitlytics.cli.terminal import run_terminal_dashboard

        root = Path(getattr(args, "path", ".") or ".")
        data_dir = Path(args.data_dir) if getattr(args, "data_dir", None) else None
        code = run_terminal_dashboard(
            root,
            data_dir=data_dir,
            interactive=bool(getattr(args, "interactive", False)),
            no_color=bool(getattr(args, "no_color", False)),
        )
        if code:
            sys.exit(code)
        return

    host = args.host
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback and not args.public_bind:
        _err(
            "❌ Error: Use --public-bind to listen on a non-loopback address (default is 127.0.0.1)."
        )
        sys.exit(2)
    if args.public_bind:
        if host == "127.0.0.1":
            host = "0.0.0.0"
        _err(
            f"⚠️  Warning: dashboard bound to non-loopback address {host} - "
            "use only behind a trusted network or reverse proxy."
        )

    print(f"\n[Gitlytics] Starting Gitlytics Dashboard on http://{host}:{args.port}\n")
    try:
        serve_fn = _resolve_handler("serve_dashboard")
        serve_fn(
            host=host,
            port=args.port,
            token=token,
            data_dir=args.data_dir,
            stream=sys.stderr,
            public_bind=bool(args.public_bind),
        )
    except ImportError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(1)


def _cmd_stars(args, token: str | None) -> None:
    """Execute the `gitlytics stars` subcommand."""
    target_repo = args.repo
    if not target_repo:
        from gitlytics.core.git_config import detect_repo_from_git_config

        target_repo = detect_repo_from_git_config()
    if not target_repo:
        _err("❌ Error: repo must be in 'owner/repo' form (or run inside a GitHub checkout).")
        sys.exit(2)

    owner, _, repo = target_repo.partition("/")
    if not owner or not repo:
        _err("❌ Error: repo must be in 'owner/repo' form.")
        sys.exit(2)

    try:
        stars_fn = _resolve_handler("fetch_star_history")
        points = stars_fn(owner, repo, token)
    except ValueError as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(2)
    except StargazersRestrictedError as exc:
        _err(f"❌ Restriction Error: {exc}")
        sys.exit(1)
    except Exception as exc:
        _err(f"❌ Error: {exc}")
        sys.exit(1)

    print(f"{'DATE':<12} {'TOTAL STARS':>12}")
    print("-" * 24)
    for point in points:
        print(f"{point['date']:<12} {point['total']:>12,}")
    print("-" * 24)
    print(f"{len(points)} sampled point(s)")


def _cmd_analyze(args) -> None:
    """Execute the `gitlytics analyze [path]` offline pure-Git analyzer."""
    import json
    from pathlib import Path

    from gitlytics.intelligence.local_git import analyze_local_repo, get_staged_files
    from gitlytics.intelligence.risk_gate import evaluate_change_risk, load_local_repo_rules
    from gitlytics.intelligence.scoring import calibrate_confidence

    bucket = getattr(args, "bucket", "source_code") or "source_code"
    raw_profile = getattr(args, "profile", "auto") or "auto"
    profile_override = None if raw_profile == "auto" else raw_profile
    explicit_files = list(getattr(args, "files", None) or [])
    use_staged = bool(getattr(args, "staged", False))
    risk_mode = bool(explicit_files or use_staged)

    try:
        report = analyze_local_repo(
            args.path,
            days=args.days,
            bucket_filter=bucket,
            profile_override=profile_override,
            include_diff_maintainability=not risk_mode,
        )
        if risk_mode:
            target_files = list(explicit_files)
            if use_staged:
                for staged_path in get_staged_files(report["path"]):
                    if staged_path not in target_files:
                        target_files.append(staged_path)
            rules = load_local_repo_rules(Path(report["path"]))
            coverage = report.get("coverage") or {}
            findings_list = report.get("engineering_findings") or []
            confidence = (
                float(findings_list[0]["confidence"])
                if findings_list and findings_list[0].get("confidence") is not None
                else calibrate_confidence(
                    sampled_items=int(coverage.get("sampled_items") or report.get("total_commits") or 0),
                    enriched_ratio=float(coverage.get("enriched_ratio", 1.0)),
                    truncated=bool(coverage.get("truncated", False)),
                )
            )
            risk_result = evaluate_change_risk(
                target_files,
                hotspots=report.get("hotspots") or [],
                coupling_pairs=report.get("temporal_coupling") or [],
                ownership=report.get("ownership") or {},
                repo_rules=rules,
                confidence=confidence,
                coverage=coverage,
            )
    except (ValueError, RuntimeError) as exc:
        _err(f"Error: {exc}")
        sys.exit(2)

    if risk_mode:
        risk_payload = {
            "repo_name": report["repo_name"],
            "branch": report["branch"],
            "profile_mode": report["profile_mode"],
            **risk_result.to_dict(),
        }
        if getattr(args, "as_json", False):
            print(json.dumps(risk_payload, indent=2))
            return
        print(
            f"\nGitlytics Pre-Edit Risk Gate - {report['repo_name']} ({report['branch']}) "
            f"[{risk_result.risk_level.upper()}]"
        )
        print(f"Target files ({len(risk_result.target_files)}): {', '.join(risk_result.target_files) or 'none'}")
        if risk_result.missing_cochange_files:
            print("\nMissing Co-Change Partners:")
            for item in risk_result.missing_cochange_files:
                print(
                    f"  - {item['file']} (coupled {round(item['coupling_ratio'] * 100)}% "
                    f"with {item['coupled_with']}, {item['shared_commits']} shared commits)"
                )
        if risk_result.matched_rules:
            print("\nMatched Repository Rules:")
            for rule in risk_result.matched_rules:
                print(f"  - [{rule['severity'].upper()}] {rule['id']} ({rule['pattern']}): {rule['message']}")
        if risk_result.suggested_reviewers:
            print("\nSuggested Reviewers:")
            for rev in risk_result.suggested_reviewers:
                print(f"  - {rev['author']} - {rev['reason']}")
        if risk_result.guardrail_checks:
            print("\nGuardrail Checks:")
            for check in risk_result.guardrail_checks:
                print(f"  - {check}")
        print("")
        return

    if getattr(args, "as_json", False):
        print(json.dumps(report, indent=2))
        return

    print(f"\nGitlytics Local Git Intelligence - {report['repo_name']} ({report['branch']})")
    if report.get("is_shallow"):
        print("Note: Shallow clone detected; commit velocity and bus factor reflect only available history.")
    score_info = report.get("health_score_breakdown") or {}
    score_str = (
        f"{score_info['score']}/100 ({score_info['label']})"
        if score_info.get("score") is not None
        else score_info.get("label", "Insufficient Data")
    )
    print(
        f"Mode: {report.get('profile_mode', 'solo_oss')} | Score: {score_str} | "
        f"Window: {report['days']}d | Commits: {report['total_commits']} "
        f"({report['commits_per_week']}/wk) | Authors: {report['active_authors']} | Bus Factor: {report['bus_factor']}"
    )
    if report["top_authors"]:
        print("\nTop Contributors:")
        for a in report["top_authors"][:5]:
            print(f"  - {a['author']}: {a['commits']} commits ({a['share_pct']}%)")
    if report.get("findings"):
        print("\nFiles Worth Reviewing:")
        for f in report["findings"][:5]:
            changes_str = f", {f['line_changes']} lines changed" if f.get("line_changes") is not None else ""
            top_contrib = ", ".join(
                f"{c['author']} {c['share_pct']}%" for c in (f.get("contributors") or [])[:2]
            )
            contrib_suffix = f" [{top_contrib}]" if top_contrib else ""
            print(f"  - {f['file']}: {f['touches']} touches{changes_str}{contrib_suffix}")
    elif report["hotspots"]:
        print("\nTop Churn Hotspots:")
        for h in report["hotspots"][:8]:
            print(f"  - {h['file']}: {h['touches']} touches")
    print(f"\nAgent Prompt:\n{report['agent_prompt']}\n")


def _cmd_doctor(args, token: str | None) -> None:
    """Execute the `gitlytics doctor` environment and vault diagnostics."""
    import json

    from gitlytics.core.diagnostics import run_doctor

    result = run_doctor(
        token=token,
        data_dir=args.data_dir,
        agents=bool(getattr(args, "agents", False)),
        mcp=bool(getattr(args, "mcp", False)),
        hooks=bool(getattr(args, "hooks", False)),
        offline=bool(getattr(args, "offline", False)),
    )
    if getattr(args, "as_json", False):
        print(json.dumps(result, indent=2))
    else:
        print(f"\nGitlytics Doctor v{result['version']} [{result['status'].upper()}]")
        print(f"  Git remote:  {result['detected_repo'] or 'not detected'}")
        tok = result["token"]
        if tok["configured"]:
            rest = tok.get("rest") or {}
            gql = tok.get("graphql") or {}
            scopes_str = ", ".join(tok.get("scopes") or []) or "none/fine-grained"
            print(f"  Token:       {tok['status']} (scopes: {scopes_str})")
            if rest:
                print(
                    f"  REST limit:  {rest.get('remaining', '?')}/{rest.get('limit', '?')} remaining"
                )
            if gql:
                print(
                    f"  GraphQL:     {gql.get('remaining', '?')}/{gql.get('limit', '?')} remaining"
                )
        else:
            print("  Token:       not configured")
        vault = result["vault"]
        print(
            f"  CSV Vault:   {vault['data_dir']} "
            f"({vault['file_count']} file(s), {vault['repository_count']} repo(s), {vault['total_rows']} rows)"
        )
        if vault["earliest_date"] and vault["latest_date"]:
            print(f"  Span:        {vault['earliest_date']} .. {vault['latest_date']}")
        if result["warnings"]:
            print("\nWarnings:")
            for w in result["warnings"]:
                print(f"  - {w}")
        if result["errors"]:
            print("\nErrors:")
            for e in result["errors"]:
                print(f"  - {e}")
        print("")

    if result["errors"]:
        sys.exit(1)


def _cmd_report(args) -> None:
    """Execute the `gitlytics report` maintainer digest command."""
    import json

    from gitlytics.core.diagnostics import (
        build_maintainer_report,
        render_markdown_report,
    )

    target_repo = args.repo
    if target_repo:
        try:
            parsed = parse_repo_names(target_repo)
            target_repo = parsed[0] if parsed else None
        except argparse.ArgumentTypeError as exc:
            _err(f"❌ Error: {exc}")
            sys.exit(2)

    report = build_maintainer_report(
        data_dir=args.data_dir,
        repo=target_repo,
        days=max(1, int(args.days)),
    )
    if args.output_format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown_report(report))


def _cmd_release_check(args) -> None:
    """Execute the `gitlytics release-check` offline readiness gate."""
    import json

    from gitlytics.intelligence.release_readiness import run_local_release_check

    since_tag = getattr(args, "since_tag", None)
    base_ref = getattr(args, "base", None)
    if since_tag and base_ref:
        _err("Release check error: --since-tag and --base cannot be used together.")
        sys.exit(2)

    try:
        result = run_local_release_check(
            repo_path=getattr(args, "path", ".") or ".",
            since_tag=since_tag,
            base=base_ref,
            head=getattr(args, "head", "HEAD") or "HEAD",
            expected_head_sha=getattr(args, "expected_head_sha", None),
            expected_base_sha=getattr(args, "expected_base_sha", None),
        )
        want_version = bool(getattr(args, "suggest_version", False))
        changelog_fmt = getattr(args, "changelog", None)
        if want_version or changelog_fmt:
            from gitlytics.intelligence.release_notes import (
                build_change_entries,
                build_release_notes,
                build_release_notes_json,
                suggest_version,
            )

            changes = build_change_entries(result)
            suggested_ver: str | None = None
            if want_version:
                version_info = suggest_version(
                    getattr(args, "current_version", None),
                    changes,
                    channel=getattr(args, "channel", None),
                )
                result["version_suggestion"] = version_info
                suggested_ver = version_info.get("version")
            if changelog_fmt:
                template = getattr(args, "template", "github") or "github"
                result["changelog_template"] = template
                if changelog_fmt == "json":
                    result["changelog"] = build_release_notes_json(
                        changes,
                        template=template,
                        coverage=result.get("coverage"),
                        version=suggested_ver,
                    )
                else:
                    result["changelog"] = build_release_notes(
                        changes,
                        template=template,
                        coverage=result.get("coverage"),
                        version=suggested_ver,
                    )
    except (ValueError, RuntimeError, OSError) as exc:
        _err(f"Release check error: {exc}")
        sys.exit(2)

    if getattr(args, "as_json", False) or changelog_fmt == "json":
        print(json.dumps(result, indent=2))
    else:
        evidence = result.get("evidence") or {}
        coverage = result.get("coverage") or {}
        if (
            result.get("verdict") in ("insufficient_evidence", "outdated")
            or coverage.get("status") == "partial"
            or evidence.get("state") in ("partial", "unavailable", "stale")
        ):
            reasons = list(coverage.get("reasons") or ())
            missing = list(evidence.get("required_missing") or result.get("missing_sources") or ())
            detail_parts = []
            if reasons:
                detail_parts.append(f"coverage={', '.join(reasons)}")
            if missing:
                detail_parts.append(f"missing={', '.join(missing)}")
            suffix = f" ({'; '.join(detail_parts)})" if detail_parts else ""
            print(f"Limited evidence: {result.get('verdict', 'unknown').upper()}{suffix}\n")

        if changelog_fmt:
            print(result["changelog"], end="")
        else:
            print(result["release_notes_markdown"], end="")

        if want_version:
            info = result["version_suggestion"]
            if info.get("ambiguous"):
                print(f"\nSuggested version: unavailable ({info['reason']})")
            else:
                print(f"\nSuggested version: {info['version']} ({info['bump']}) - {info['reason']}")

    if getattr(args, "require_ready", False):
        if result.get("verdict") != "ready":
            sys.exit(1)
    elif result.get("verdict") in ("hold", "outdated"):
        sys.exit(1)


def _cmd_coverage(args) -> None:
    """Execute `gitlytics coverage upload` using GITLYTICS_API_KEY."""
    import json
    import subprocess
    from pathlib import Path

    from gitlytics.intelligence.coverage import (
        parse_coverage_summary,
        upload_coverage_summary,
    )

    if getattr(args, "coverage_command", None) != "upload":
        _err("Error: expected 'gitlytics coverage upload <file> --repo OWNER/REPO'.")
        sys.exit(2)

    try:
        parsed_repos = parse_repo_names(args.repo)
    except argparse.ArgumentTypeError as exc:
        _err(f"Error: {exc}")
        sys.exit(2)
    if not parsed_repos or len(parsed_repos) != 1:
        _err("Error: --repo must specify a single 'owner/repo' repository.")
        sys.exit(2)
    repo_slug = parsed_repos[0]

    api_key = (os.environ.get("GITLYTICS_API_KEY") or "").strip()
    if not api_key:
        _err("Error: GITLYTICS_API_KEY environment variable is required to upload coverage.")
        sys.exit(1)

    sha = (getattr(args, "sha", None) or "").strip() or None
    repo_root: Path | None = None
    try:
        root_proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if root_proc.returncode == 0 and root_proc.stdout.strip():
            repo_root = Path(root_proc.stdout.strip()).resolve()
        if not sha:
            head_proc = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if head_proc.returncode == 0 and head_proc.stdout.strip():
                sha = head_proc.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    try:
        summary = parse_coverage_summary(Path(args.file), repo_root=repo_root)
        result = upload_coverage_summary(
            summary,
            repo=repo_slug,
            bearer_token=api_key,
            sha=sha,
            api_url=getattr(args, "api_url", "https://api.gitlytics.dev"),
        )
    except (FileNotFoundError, ValueError) as exc:
        _err(f"Coverage error: {exc}")
        sys.exit(2)
    except RuntimeError as exc:
        _err(f"Coverage upload error: {exc}")
        sys.exit(1)

    output = {
        "repo": repo_slug,
        "sha": sha,
        "format": summary["format"],
        "line_rate_pct": summary["line_rate_pct"],
        "files_count": len(summary.get("files") or {}),
        "bytes_sent": result["bytes_sent"],
        "status": result["status"],
    }
    if getattr(args, "as_json", False):
        print(json.dumps(output, indent=2))
    else:
        print(
            f"Uploaded {output['format']} coverage for {repo_slug}: "
            f"{output['line_rate_pct']:.2f}% across {output['files_count']} file(s) "
            f"({output['bytes_sent']} bytes)."
        )


def _cmd_hook(args) -> None:
    """Execute `gitlytics hook install|remove|check` subcommands."""
    import json

    from gitlytics.cli.hooks import install_hooks, remove_hooks, run_hook_check

    sub = getattr(args, "hook_command", None)
    if sub == "install":
        try:
            results = install_hooks(
                args.agent,
                scope=args.scope,
                dry_run=bool(getattr(args, "dry_run", False)),
                blocking=bool(getattr(args, "blocking", False)),
            )
        except (ValueError, OSError) as exc:
            _err(f"Hook install error: {exc}")
            sys.exit(2)
        if getattr(args, "as_json", False):
            print(json.dumps(results, indent=2))
        else:
            for item in results:
                print(f"[{item['status']}] {item['agent']}: {item['detail']}")
        return

    if sub == "remove":
        try:
            results = remove_hooks(
                args.agent,
                scope=args.scope,
                dry_run=bool(getattr(args, "dry_run", False)),
            )
        except (ValueError, OSError) as exc:
            _err(f"Hook remove error: {exc}")
            sys.exit(2)
        if getattr(args, "as_json", False):
            print(json.dumps(results, indent=2))
        else:
            for item in results:
                print(f"[{item['status']}] {item['agent']}: {item['detail']}")
        return

    if sub == "check":
        stdin_text: str | None = None
        if sys.stdin is not None and not sys.stdin.isatty():
            max_bytes = (256 * 1024) + 1
            try:
                buf = getattr(sys.stdin, "buffer", None)
                if buf is not None:
                    raw_bytes = buf.read(max_bytes)
                    if raw_bytes:
                        stdin_text = raw_bytes.decode("utf-8", errors="replace")
                else:
                    raw_chunk = sys.stdin.read(max_bytes)
                    if raw_chunk:
                        stdin_text = raw_chunk
            except (OSError, ValueError):
                stdin_text = None
        exit_code, payload = run_hook_check(
            path=getattr(args, "path", ".") or ".",
            files=getattr(args, "files", None),
            stdin_text=stdin_text,
            blocking=bool(getattr(args, "blocking", False)),
            budget_ms=float(getattr(args, "budget_ms", 250.0)),
        )
        print(json.dumps(payload))
        if exit_code:
            sys.exit(exit_code)
        return

    _err(f"Error: Unknown hook subcommand {sub!r}.")
    sys.exit(2)


def _cmd_test_impact(args) -> None:
    """Execute `gitlytics test-impact` using pure Git signals."""
    import json

    from gitlytics.intelligence.test_impact import compute_test_impact

    try:
        result = compute_test_impact(
            getattr(args, "path", ".") or ".",
            files=getattr(args, "files", None),
            staged=bool(getattr(args, "staged", False)),
            days=int(getattr(args, "days", 90)),
            max_tests=int(getattr(args, "max_tests", 50)),
        )
    except (ValueError, RuntimeError, OSError) as exc:
        _err(f"Test impact error: {exc}")
        sys.exit(2)

    if getattr(args, "as_json", False):
        print(json.dumps(result, indent=2))
        return

    impacted = result.get("impacted_tests") or ()
    guard = result.get("test_deletion_guard") or {}
    print(f"Test Impact Report - {result.get('repo_name', 'repository')}")
    print(f"Target files: {len(result.get('target_files') or ())} | Impacted tests: {len(impacted)}")
    for item in impacted:
        reasons = ", ".join(item.get("reasons") or ())
        print(f"- [{item.get('confidence', 'medium')}] {item.get('path')} ({reasons})")
    deleted_tests = list(guard.get("deleted_tests") or ())
    shrunk_tests = list(guard.get("shrunk_tests") or ())
    if deleted_tests or shrunk_tests:
        warn_msg = str(guard.get("warning") or "Test deletion guard triggered.").strip()
        print(f"Warning: {warn_msg}")
        for path_item in deleted_tests:
            print(f"  deleted: {path_item}")
        for path_item in shrunk_tests:
            if isinstance(path_item, dict):
                print(f"  shrunk: {path_item.get('path', path_item)}")
            else:
                print(f"  shrunk: {path_item}")
    suggested = result.get("suggested_commands") or ()
    if suggested:
        print("Suggested commands:")
        for cmd in suggested:
            print(f"  {cmd}")


def main(argv=None) -> None:
    """Parse CLI arguments and dispatch to the matching subcommand."""
    parser = build_parser()
    args = parser.parse_args(argv)

    # Exit cleanly after showing help when invoked with no subcommand.
    if not args.command:
        parser.print_help()
        sys.exit(0)

    # CLI --token flag takes priority over GITLYTICS_TOKEN and GITHUB_TOKEN.
    raw_token = getattr(args, "token", None)
    token = (
        raw_token
        or os.environ.get("GITLYTICS_TOKEN")
        or os.environ.get("GITHUB_TOKEN")
        or ""
    ).strip() or None

    if args.command in ("fetch", "sync") and not token:
        _err("❌ Error: No GitHub token provided. Use --token or set GITLYTICS_TOKEN.")
        sys.exit(1)

    if args.command == "fetch":
        _cmd_fetch(args, token)
    elif args.command == "sync":
        _cmd_sync(args, token)
    elif args.command == "dashboard":
        # Pass only an explicit --token flag so ambient GITHUB_TOKEN is not silently promoted.
        explicit_token = (raw_token or "").strip() or None
        _cmd_dashboard(args, explicit_token)
    elif args.command == "stars":
        _cmd_stars(args, token)
    elif args.command == "doctor":
        _cmd_doctor(args, token)
    elif args.command == "report":
        _cmd_report(args)
    elif args.command == "analyze":
        _cmd_analyze(args)
    elif args.command == "audit":
        from .audit import run_audit

        try:
            status = run_audit(args)
        except (ValueError, RuntimeError, OSError) as exc:
            _err(f"Audit error: {exc}")
            sys.exit(2)
        if status:
            sys.exit(status)
    elif args.command == "gate":
        from .gate import run_gate

        try:
            status = run_gate(args)
        except (ValueError, RuntimeError, OSError) as exc:
            _err(f"Gate error: {exc}")
            sys.exit(2)
        if status:
            sys.exit(status)
    elif args.command == "release-check":
        _cmd_release_check(args)
    elif args.command == "hook":
        _cmd_hook(args)
    elif args.command == "test-impact":
        _cmd_test_impact(args)
    elif args.command == "coverage":
        _cmd_coverage(args)
    elif args.command in ("setup", "install-mcp"):
        from .agent_setup import run_setup

        sys.exit(run_setup(args))
    elif args.command == "init":
        from .onboarding import handle_init_command

        code = handle_init_command(args)
        if code:
            sys.exit(code)
    elif args.command in (
        "context",
        "explain-risk",
        "changes",
        "hotspots",
        "ownership",
        "coupling",
        "compare",
        "summary",
    ):
        from . import local_views

        handler_map = {
            "context": local_views.handle_context_command,
            "explain-risk": local_views.handle_explain_risk_command,
            "changes": local_views.handle_changes_command,
            "hotspots": local_views.handle_hotspots_command,
            "ownership": local_views.handle_ownership_command,
            "coupling": local_views.handle_coupling_command,
            "compare": local_views.handle_compare_command,
            "summary": local_views.handle_summary_command,
        }
        try:
            code = handler_map[args.command](args)
        except (ValueError, RuntimeError, OSError) as exc:
            _err(f"Error: {exc}")
            sys.exit(2)
        if code:
            sys.exit(code)
    elif args.command == "workspace":
        from .workspace import handle_workspace_command

        try:
            code = handle_workspace_command(args)
        except (ValueError, RuntimeError, OSError) as exc:
            _err(f"Workspace error: {exc}")
            sys.exit(2)
        if code:
            sys.exit(code)
    elif args.command == "vault":
        from .vault import handle_vault_command

        code = handle_vault_command(args)
        if code:
            sys.exit(code)
    elif args.command == "mcp":
        mcp_action = getattr(args, "mcp_action", None)
        if mcp_action:
            from gitlytics.mcp.diagnostics import handle_mcp_diagnostic_command

            code = handle_mcp_diagnostic_command(mcp_action, args)
            if code:
                sys.exit(code)
            return

        from gitlytics.mcp.server import run_stdio_server

        try:
            run_stdio_server(
                data_dir=args.data_dir,
                api_base=args.api_base,
                readonly=bool(getattr(args, "readonly", False)),
                lockdown=bool(getattr(args, "lockdown", False)),
                toolsets=getattr(args, "toolsets", None),
                exclude_tools=getattr(args, "exclude_tools", None),
            )
        except ValueError as exc:
            _err(f"Error: {exc}")
            sys.exit(2)

    if args.command not in ("mcp", "setup", "install-mcp", "init", "hook"):
        from .agent_setup import maybe_print_hint

        maybe_print_hint(
            args.command,
            json_output=bool(getattr(args, "json", False) or getattr(args, "as_json", False)),
        )
