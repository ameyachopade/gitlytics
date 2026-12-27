# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Interactive `gitlytics setup` command and one-time stderr hint."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

from .agent_adapters import ADAPTERS, ApplyResult, ServerEntry, build_server_entry

_HINT_SILENCED_COMMANDS = frozenset({"mcp", "setup", "install-mcp"})
_CI_ENV_VARS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "JENKINS_URL")


def _parse_targets(raw: str | None) -> tuple[list[str], str | None]:
    if not raw:
        return [], None
    names = [part.strip().lower() for part in raw.split(",") if part.strip()]
    unknown = [name for name in names if name not in ADAPTERS]
    if unknown:
        allowed = ", ".join(sorted(ADAPTERS))
        return [], f"Unknown target(s): {', '.join(unknown)}. Allowed: {allowed}."
    # Preserve caller order while dropping duplicates.
    deduped = list(dict.fromkeys(names))
    return deduped, None


def _print_snippets(targets: list[str], entry: ServerEntry, scope: str, out: TextIO) -> None:
    for name in targets:
        adapter = ADAPTERS[name]
        out.write(f"\n[{name}] ({scope})\n{adapter.render_snippet(entry, scope)}\n")


def _prompt_targets(detected: list[str], stdin: TextIO, out: TextIO) -> list[str]:
    out.write("Detected coding agents:\n")
    out.writelines(f"  {idx}. {name}\n" for idx, name in enumerate(detected, start=1))
    out.write("Select agents by number/name (comma-separated, 'all', or Enter to cancel): ")
    out.flush()
    answer = stdin.readline().strip().lower()
    if not answer:
        return []
    if answer == "all":
        return list(detected)
    selected: list[str] = []
    for token in (p.strip() for p in answer.split(",") if p.strip()):
        if token.isdigit():
            pos = int(token)
            if 1 <= pos <= len(detected):
                selected.append(detected[pos - 1])
        elif token in detected:
            selected.append(token)
    return list(dict.fromkeys(selected))


def run_setup(
    args: Any,
    *,
    stdin_is_tty: bool | None = None,
    stdin: TextIO = sys.stdin,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
    home: Path | None = None,
    cwd: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    """Detect coding agents and configure Gitlytics MCP safely.

    Exit codes: 0 = success, 1 = invalid arguments, 2 = confirmation or manual step required.
    """
    is_tty = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    resolved_home = home if home is not None else Path.home()
    resolved_cwd = cwd if cwd is not None else Path.cwd()
    scope = str(getattr(args, "scope", "global") or "global")
    mode = str(getattr(args, "mode", "cloud") or "cloud")
    toolset = getattr(args, "toolset", None)
    data_dir = getattr(args, "data_dir", None)
    dry_run = bool(getattr(args, "dry_run", False))
    print_config = bool(getattr(args, "print_config", False))
    uninstall = bool(getattr(args, "uninstall", False))
    yes = bool(getattr(args, "yes", False))

    try:
        entry = build_server_entry(mode=mode, toolset=toolset, data_dir=data_dir)
    except ValueError as exc:
        err.write(f"Error: {exc}\n")
        return 1

    explicit_targets, target_err = _parse_targets(getattr(args, "target", None))
    if target_err:
        err.write(f"Error: {target_err}\n")
        return 1

    targets = explicit_targets or [
        name for name, adapter in ADAPTERS.items() if adapter.detect(home=resolved_home, which=which)
    ]

    if print_config:
        show_targets = targets or list(ADAPTERS.keys())
        _print_snippets(show_targets, entry, scope, out)
        return 0

    if not targets:
        err.write("No supported coding agents detected. Pass --target or --print-config.\n")
        _print_snippets(list(ADAPTERS.keys()), entry, scope, out)
        return 2

    if not yes and not dry_run:
        if not is_tty:
            err.write("Non-interactive session without --yes; printing config snippets without writing files.\n")
            _print_snippets(targets, entry, scope, out)
            return 2
        if not explicit_targets:
            targets = _prompt_targets(targets, stdin, out)
            if not targets:
                err.write("Setup cancelled; no files were modified.\n")
                return 0
        else:
            verb = "Remove" if uninstall else "Configure"
            out.write(f"{verb} Gitlytics MCP ({entry.key}, {scope}) for: {', '.join(targets)}? [y/N]: ")
            out.flush()
            if stdin.readline().strip().lower() not in ("y", "yes"):
                err.write("Setup cancelled; no files were modified.\n")
                return 0

    results: list[tuple[str, ApplyResult]] = []
    needs_manual = False
    for name in targets:
        adapter = ADAPTERS[name]
        if uninstall:
            res = adapter.remove(
                entry,
                scope,
                dry_run=dry_run,
                home=resolved_home,
                cwd=resolved_cwd,
                which=which,
                runner=runner,
            )
        else:
            res = adapter.apply(
                entry,
                scope,
                dry_run=dry_run,
                home=resolved_home,
                cwd=resolved_cwd,
                which=which,
                runner=runner,
            )
        results.append((name, res))
        if res.status == "manual":
            needs_manual = True

    for name, res in results:
        out.write(f"[{name}] {res.status}: {res.detail}\n")
    return 2 if needs_manual else 0


def maybe_print_hint(
    command: str | None,
    *,
    err: TextIO = sys.stderr,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    is_tty: bool | None = None,
    json_output: bool = False,
) -> bool:
    """Print a one-time stderr hint suggesting `gitlytics setup` on interactive runs."""
    environ = os.environ if env is None else env
    if not command or command in _HINT_SILENCED_COMMANDS:
        return False
    if json_output:
        return False
    if environ.get("GITLYTICS_NO_HINTS", "").strip().lower() in ("1", "true", "yes"):
        return False
    if any(environ.get(var, "").strip() for var in _CI_ENV_VARS):
        return False
    tty = sys.stderr.isatty() if is_tty is None else is_tty
    if not tty:
        return False

    resolved_home = home if home is not None else Path.home()
    marker = resolved_home / ".gitlytics" / "hint-shown"
    if marker.exists():
        return False
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1\n", encoding="utf-8")
    except OSError:
        return False

    err.write("Tip: run `gitlytics setup` to connect Gitlytics MCP to your coding agents (set GITLYTICS_NO_HINTS=1 to silence).\n")
    return True
