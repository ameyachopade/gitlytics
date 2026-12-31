# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Coding-agent MCP config adapters and safe atomic JSON config writer.

Verified config shapes (checked against each tool's official docs):
- Antigravity: ~/.gemini/config/mcp_config.json (project: .agents/mcp_config.json)
  {"mcpServers": {<key>: {"serverUrl": <url>} | {"command": <cmd>, "args": [...]}}}
- Cursor: ~/.cursor/mcp.json (project: .cursor/mcp.json)
  {"mcpServers": {<key>: {"url": <url>} | {"type": "stdio", "command": <cmd>, "args": [...]}}}
- OpenCode: ~/.config/opencode/opencode.json (project: opencode.json)
  {"mcp": {"servers": {<key>: {"type": "remote", "url": <url>} | {"type": "local", "command": [<cmd>, ...]}}}}
- Claude Code: CLI `claude mcp add --transport http --scope user|project <key> <url>`
  (project fallback writes .mcp.json with {"mcpServers": {<key>: {"type": "http", "url": <url>}}})
- OpenAI Codex: CLI `codex mcp add <key> --url <url>`
  (fallback prints TOML snippet `[mcp_servers.<key>]` for config.toml)
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

CLOUD_OAUTH_URL = "https://api.gitlytics.dev/mcp-oauth"
CLOUD_TOOLSETS = ("core", "security", "triage", "showcase", "docs")
ApplyStatus = Literal["added", "unchanged", "skipped", "removed", "manual"]


@dataclass(frozen=True)
class ServerEntry:
    """Normalized MCP server specification written to each coding agent."""

    key: str
    url: str | None
    command: list[str] | None


@dataclass
class ApplyResult:
    """Outcome returned by an adapter apply() or remove() call."""

    status: ApplyStatus
    detail: str
    path: Path | None = None


class AgentAdapter(Protocol):
    """Contract shared by every coding-agent adapter."""

    name: str

    def detect(self, *, home: Path | None = None, which: Callable[[str], str | None] = shutil.which) -> bool: ...

    def config_path(self, scope: str, *, home: Path | None = None, cwd: Path | None = None) -> Path | None: ...

    def render_snippet(self, entry: ServerEntry, scope: str) -> str: ...

    def apply(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult: ...

    def remove(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult: ...


def build_server_entry(
    *,
    mode: str = "cloud",
    toolset: str | None = None,
    data_dir: str | None = None,
) -> ServerEntry:
    """Construct the canonical Cloud or local stdio MCP ServerEntry."""
    if mode == "cloud":
        if toolset:
            if toolset not in CLOUD_TOOLSETS:
                raise ValueError(
                    f"Unknown toolset {toolset!r}. Expected one of: {', '.join(CLOUD_TOOLSETS)}."
                )
            url = f"https://api.gitlytics.dev/mcp/x/{toolset}"
        else:
            url = CLOUD_OAUTH_URL
        return ServerEntry(key="gitlytics", url=url, command=None)
    if mode == "local":
        resolved_dir = str(data_dir or "./data")
        cmd = [sys.executable, "-m", "gitlytics", "mcp", "--data-dir", resolved_dir]
        return ServerEntry(key="gitlytics-local", url=None, command=cmd)
    raise ValueError(f"Unknown mode {mode!r}. Expected 'cloud' or 'local'.")


def _atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically so interrupted runs never leave half-written configs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".gitlytics-setup-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _backup_once(path: Path) -> None:
    """Create a single `<name>.gitlytics.bak` backup before the first edit."""
    if not path.exists():
        return
    bak_path = path.with_name(f"{path.name}.gitlytics.bak")
    if bak_path.is_symlink():
        raise ValueError(f"Refusing to write backup through symlink: {bak_path}")
    if not bak_path.exists():
        shutil.copy2(path, bak_path)


def _has_jsonc_comments(raw: str) -> bool:
    """Detect line or block comments outside JSON string literals without stripping them."""
    in_string = False
    escaped = False
    idx = 0
    length = len(raw)
    while idx < length:
        ch = raw[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "/" and idx + 1 < length and raw[idx + 1] in ("/", "*"):
                return True
        idx += 1
    return False


def _read_json_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return {}, None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"Could not read {path}: {exc}"
    if not raw.strip():
        return {}, None
    if _has_jsonc_comments(raw):
        return None, f"Existing file {path} contains JSONC comments; leaving untouched."
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"Existing file {path} is not strict JSON ({exc.msg}); leaving untouched."
    if not isinstance(parsed, dict):
        return None, f"Existing file {path} does not contain a JSON object; leaving untouched."
    return parsed, None


def _ensure_nested_dict(root: dict[str, Any], path_keys: tuple[str, ...]) -> tuple[dict[str, Any] | None, str | None]:
    cur: dict[str, Any] = root
    for key in path_keys:
        nxt = cur.get(key)
        if nxt is None:
            nxt = {}
            cur[key] = nxt
        elif not isinstance(nxt, dict):
            return None, f"Key {key!r} is not a JSON object; leaving file untouched."
        cur = nxt
    return cur, None


def _get_nested_dict(root: dict[str, Any], path_keys: tuple[str, ...]) -> dict[str, Any] | None:
    cur: Any = root
    for key in path_keys:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur if isinstance(cur, dict) else None


def merge_json_server(
    path: Path,
    servers_path: tuple[str, ...],
    entry_key: str,
    value: dict[str, Any],
    *,
    dry_run: bool,
) -> ApplyResult:
    """Safely merge one MCP server entry into a strict JSON config file."""
    data, err = _read_json_object(path)
    if data is None:
        snippet = json.dumps({servers_path[-1]: {entry_key: value}}, indent=2)
        return ApplyResult(status="manual", detail=f"{err}\nAdd manually:\n{snippet}", path=path)

    container, err = _ensure_nested_dict(data, servers_path)
    if container is None:
        return ApplyResult(status="manual", detail=f"{err}", path=path)

    if container.get(entry_key) == value:
        return ApplyResult(status="unchanged", detail=f"{entry_key} is already configured in {path}", path=path)

    container[entry_key] = value
    if dry_run:
        return ApplyResult(status="added", detail=f"[dry-run] Would write {entry_key} to {path}", path=path)

    _backup_once(path)
    _atomic_write_text(path, json.dumps(data, indent=2) + "\n")
    return ApplyResult(status="added", detail=f"Configured {entry_key} in {path}", path=path)


def remove_json_server(
    path: Path,
    servers_path: tuple[str, ...],
    entry_key: str,
    expected_value: dict[str, Any],
    *,
    dry_run: bool,
) -> ApplyResult:
    """Remove an MCP entry only when it matches what `setup` writes."""
    if not path.exists():
        return ApplyResult(status="unchanged", detail=f"{path} does not exist", path=path)
    data, err = _read_json_object(path)
    if data is None:
        return ApplyResult(status="manual", detail=f"{err}", path=path)

    container = _get_nested_dict(data, servers_path)
    if container is None or entry_key not in container:
        return ApplyResult(status="unchanged", detail=f"{entry_key} not present in {path}", path=path)

    if container[entry_key] != expected_value:
        return ApplyResult(
            status="skipped",
            detail=f"Leaving customized {entry_key} entry in {path} untouched.",
            path=path,
        )

    if dry_run:
        return ApplyResult(status="removed", detail=f"[dry-run] Would remove {entry_key} from {path}", path=path)

    _backup_once(path)
    del container[entry_key]
    _atomic_write_text(path, json.dumps(data, indent=2) + "\n")
    return ApplyResult(status="removed", detail=f"Removed {entry_key} from {path}", path=path)


def _format_cmd_display(args: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in args)


class _JsonAgentAdapter:
    def __init__(
        self,
        name: str,
        *,
        detect_dir: str,
        detect_bins: tuple[str, ...],
        global_rel: tuple[str, ...],
        project_rel: tuple[str, ...],
        servers_path: tuple[str, ...],
        entry_builder: Callable[[ServerEntry], dict[str, Any]],
        check_jsonc_sibling: bool = False,
    ) -> None:
        self.name = name
        self._detect_dir = detect_dir
        self._detect_bins = detect_bins
        self._global_rel = global_rel
        self._project_rel = project_rel
        self._servers_path = servers_path
        self._entry_builder = entry_builder
        self._check_jsonc_sibling = check_jsonc_sibling

    def detect(self, *, home: Path | None = None, which: Callable[[str], str | None] = shutil.which) -> bool:
        resolved_home = home if home is not None else Path.home()
        if (resolved_home / self._detect_dir).exists():
            return True
        return any(which(binary) is not None for binary in self._detect_bins)

    def config_path(self, scope: str, *, home: Path | None = None, cwd: Path | None = None) -> Path:
        if scope == "project":
            base = cwd if cwd is not None else Path.cwd()
            return base.joinpath(*self._project_rel)
        base = home if home is not None else Path.home()
        return base.joinpath(*self._global_rel)

    def render_snippet(self, entry: ServerEntry, scope: str) -> str:
        payload: dict[str, Any] = {}
        cur = payload
        for key in self._servers_path:
            nxt: dict[str, Any] = {}
            cur[key] = nxt
            cur = nxt
        cur[entry.key] = self._entry_builder(entry)
        return json.dumps(payload, indent=2)

    def _jsonc_exists(self, path: Path) -> Path | None:
        if not self._check_jsonc_sibling:
            return None
        candidate = path.with_suffix(".jsonc")
        return candidate if candidate.exists() else None

    def apply(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        del which, runner
        path = self.config_path(scope, home=home, cwd=cwd)
        jsonc = self._jsonc_exists(path)
        if jsonc is not None:
            return ApplyResult(
                status="manual",
                detail=(
                    f"Found {jsonc}; refusing to rewrite JSONC comments automatically.\n"
                    f"Add manually:\n{self.render_snippet(entry, scope)}"
                ),
                path=jsonc,
            )
        return merge_json_server(path, self._servers_path, entry.key, self._entry_builder(entry), dry_run=dry_run)

    def remove(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        del which, runner
        path = self.config_path(scope, home=home, cwd=cwd)
        jsonc = self._jsonc_exists(path)
        if jsonc is not None:
            return ApplyResult(
                status="manual",
                detail=f"Found {jsonc}; remove {entry.key!r} manually to preserve comments.",
                path=jsonc,
            )
        return remove_json_server(path, self._servers_path, entry.key, self._entry_builder(entry), dry_run=dry_run)


class _ClaudeAdapter:
    name = "claude"

    def detect(self, *, home: Path | None = None, which: Callable[[str], str | None] = shutil.which) -> bool:
        resolved_home = home if home is not None else Path.home()
        return which("claude") is not None or (resolved_home / ".claude.json").exists() or (resolved_home / ".claude").exists()

    def config_path(self, scope: str, *, home: Path | None = None, cwd: Path | None = None) -> Path:
        if scope == "project":
            return (cwd if cwd is not None else Path.cwd()) / ".mcp.json"
        return (home if home is not None else Path.home()) / ".claude.json"

    @staticmethod
    def _json_value(entry: ServerEntry) -> dict[str, Any]:
        if entry.url is not None:
            return {"type": "http", "url": entry.url}
        cmd = _require_command(entry)
        return {"command": cmd[0], "args": cmd[1:]}

    @staticmethod
    def _add_args(entry: ServerEntry, scope: str) -> list[str]:
        cli_scope = "project" if scope == "project" else "user"
        if entry.url is not None:
            return ["claude", "mcp", "add", "--transport", "http", "--scope", cli_scope, entry.key, entry.url]
        return ["claude", "mcp", "add", "--scope", cli_scope, entry.key, "--", *(entry.command or [])]

    def render_snippet(self, entry: ServerEntry, scope: str) -> str:
        return _format_cmd_display(self._add_args(entry, scope))

    def apply(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        cmd = self._add_args(entry, scope)
        if which("claude") is not None:
            if dry_run:
                return ApplyResult(status="added", detail=f"[dry-run] Would run: {_format_cmd_display(cmd)}")
            proc = runner(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                return ApplyResult(status="added", detail=f"Registered {entry.key} with Claude Code ({scope}).")
            stderr = (proc.stderr or proc.stdout or "").strip()
            return ApplyResult(status="manual", detail=f"claude mcp add failed ({stderr}); run manually:\n{_format_cmd_display(cmd)}")
        if scope == "project":
            path = self.config_path(scope, home=home, cwd=cwd)
            return merge_json_server(path, ("mcpServers",), entry.key, self._json_value(entry), dry_run=dry_run)
        return ApplyResult(
            status="manual",
            detail=f"`claude` binary not found on PATH. Run manually:\n{_format_cmd_display(cmd)}",
            path=self.config_path(scope, home=home, cwd=cwd),
        )

    def remove(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        cli_scope = "project" if scope == "project" else "user"
        cmd = ["claude", "mcp", "remove", "--scope", cli_scope, entry.key]
        if which("claude") is not None:
            if dry_run:
                return ApplyResult(status="removed", detail=f"[dry-run] Would run: {_format_cmd_display(cmd)}")
            proc = runner(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                return ApplyResult(status="removed", detail=f"Removed {entry.key} from Claude Code ({scope}).")
            return ApplyResult(status="manual", detail=f"Run manually:\n{_format_cmd_display(cmd)}")
        if scope == "project":
            path = self.config_path(scope, home=home, cwd=cwd)
            return remove_json_server(path, ("mcpServers",), entry.key, self._json_value(entry), dry_run=dry_run)
        return ApplyResult(status="manual", detail=f"`claude` binary not found on PATH. Run manually:\n{_format_cmd_display(cmd)}")


class _CodexAdapter:
    name = "codex"

    def detect(self, *, home: Path | None = None, which: Callable[[str], str | None] = shutil.which) -> bool:
        resolved_home = home if home is not None else Path.home()
        return which("codex") is not None or (resolved_home / ".codex").exists()

    def config_path(self, scope: str, *, home: Path | None = None, cwd: Path | None = None) -> Path:
        if scope == "project":
            return (cwd if cwd is not None else Path.cwd()) / ".codex" / "config.toml"
        return (home if home is not None else Path.home()) / ".codex" / "config.toml"

    @staticmethod
    def _add_args(entry: ServerEntry) -> list[str]:
        if entry.url is not None:
            return ["codex", "mcp", "add", entry.key, "--url", entry.url]
        return ["codex", "mcp", "add", entry.key, "--", *(entry.command or [])]

    def render_snippet(self, entry: ServerEntry, scope: str) -> str:
        if scope == "project":
            if entry.url is not None:
                return f'[mcp_servers.{entry.key}]\nurl = "{entry.url}"'
            cmd = _require_command(entry)
            args_toml = ", ".join(json.dumps(part) for part in cmd[1:])
            return f'[mcp_servers.{entry.key}]\ncommand = {json.dumps(cmd[0])}\nargs = [{args_toml}]'
        return _format_cmd_display(self._add_args(entry))

    def apply(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        if scope == "project":
            path = self.config_path(scope, home=home, cwd=cwd)
            return ApplyResult(
                status="manual",
                detail=f"Add to {path}:\n{self.render_snippet(entry, scope)}",
                path=path,
            )
        cmd = self._add_args(entry)
        if which("codex") is None:
            return ApplyResult(
                status="manual",
                detail=f"`codex` binary not found on PATH. Run manually:\n{_format_cmd_display(cmd)}",
                path=self.config_path(scope, home=home, cwd=cwd),
            )
        if dry_run:
            return ApplyResult(status="added", detail=f"[dry-run] Would run: {_format_cmd_display(cmd)}")
        proc = runner(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return ApplyResult(status="added", detail=f"Registered {entry.key} with Codex.")
        stderr = (proc.stderr or proc.stdout or "").strip()
        return ApplyResult(status="manual", detail=f"codex mcp add failed ({stderr}); run manually:\n{_format_cmd_display(cmd)}")

    def remove(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        if scope == "project":
            path = self.config_path(scope, home=home, cwd=cwd)
            return ApplyResult(status="manual", detail=f"Remove [mcp_servers.{entry.key}] from {path}.", path=path)
        cmd = ["codex", "mcp", "remove", entry.key]
        if which("codex") is None:
            return ApplyResult(status="manual", detail=f"`codex` binary not found on PATH. Run manually:\n{_format_cmd_display(cmd)}")
        if dry_run:
            return ApplyResult(status="removed", detail=f"[dry-run] Would run: {_format_cmd_display(cmd)}")
        proc = runner(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return ApplyResult(status="removed", detail=f"Removed {entry.key} from Codex.")
        return ApplyResult(status="manual", detail=f"Run manually:\n{_format_cmd_display(cmd)}")


def _require_command(entry: ServerEntry) -> list[str]:
    cmd = entry.command or []
    if not cmd:
        raise ValueError(f"MCP server entry {entry.key!r} requires a non-empty command.")
    return cmd


def _antigravity_value(entry: ServerEntry) -> dict[str, Any]:
    if entry.url is not None:
        return {"serverUrl": entry.url}
    cmd = _require_command(entry)
    return {"command": cmd[0], "args": cmd[1:]}


def _cursor_value(entry: ServerEntry) -> dict[str, Any]:
    if entry.url is not None:
        return {"url": entry.url}
    cmd = _require_command(entry)
    return {"type": "stdio", "command": cmd[0], "args": cmd[1:]}


def _opencode_value(entry: ServerEntry) -> dict[str, Any]:
    if entry.url is not None:
        return {"type": "remote", "url": entry.url}
    return {"type": "local", "command": list(entry.command or [])}


def _vscode_value(entry: ServerEntry) -> dict[str, Any]:
    if entry.url is not None:
        return {"type": "http", "url": entry.url}
    cmd = _require_command(entry)
    return {"type": "stdio", "command": cmd[0], "args": cmd[1:]}


def _standard_mcp_value(entry: ServerEntry) -> dict[str, Any]:
    if entry.url is not None:
        return {"url": entry.url}
    cmd = _require_command(entry)
    return {"command": cmd[0], "args": cmd[1:]}


class _ManualHostAdapter:
    """Adapter for hosts whose config path is platform- or extension-managed."""

    def __init__(
        self,
        name: str,
        *,
        servers_path: tuple[str, ...],
        entry_builder: Callable[[ServerEntry], dict[str, Any]],
        hint: str,
        project_rel: tuple[str, ...] | None = None,
    ) -> None:
        self.name = name
        self._servers_path = servers_path
        self._entry_builder = entry_builder
        self._hint = hint
        self._project_rel = project_rel

    def detect(self, *, home: Path | None = None, which: Callable[[str], str | None] = shutil.which) -> bool:
        del home, which
        return False

    def config_path(self, scope: str, *, home: Path | None = None, cwd: Path | None = None) -> Path | None:
        del home
        if scope == "project" and self._project_rel is not None:
            return (cwd if cwd is not None else Path.cwd()).joinpath(*self._project_rel)
        return None

    def render_snippet(self, entry: ServerEntry, scope: str) -> str:
        del scope
        payload: dict[str, Any] = {}
        cur = payload
        for key in self._servers_path:
            nxt: dict[str, Any] = {}
            cur[key] = nxt
            cur = nxt
        cur[entry.key] = self._entry_builder(entry)
        return json.dumps(payload, indent=2)

    def apply(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        del which, runner
        if scope == "project" and self._project_rel is not None:
            path = self.config_path(scope, home=home, cwd=cwd)
            assert path is not None
            return merge_json_server(path, self._servers_path, entry.key, self._entry_builder(entry), dry_run=dry_run)
        return ApplyResult(
            status="manual",
            detail=f"{self._hint}\nAdd manually:\n{self.render_snippet(entry, scope)}",
            path=None,
        )

    def remove(
        self,
        entry: ServerEntry,
        scope: str,
        *,
        dry_run: bool,
        home: Path | None = None,
        cwd: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., Any] = subprocess.run,
    ) -> ApplyResult:
        del which, runner
        if scope == "project" and self._project_rel is not None:
            path = self.config_path(scope, home=home, cwd=cwd)
            assert path is not None
            return remove_json_server(path, self._servers_path, entry.key, self._entry_builder(entry), dry_run=dry_run)
        return ApplyResult(
            status="manual",
            detail=f"Remove {entry.key!r} manually from {self.name} MCP settings ({self._hint}).",
            path=None,
        )


ADAPTERS: dict[str, AgentAdapter] = {
    "antigravity": _JsonAgentAdapter(
        "antigravity",
        detect_dir=".gemini/config",
        detect_bins=("agy",),
        global_rel=(".gemini", "config", "mcp_config.json"),
        project_rel=(".agents", "mcp_config.json"),
        servers_path=("mcpServers",),
        entry_builder=_antigravity_value,
    ),
    "claude": _ClaudeAdapter(),
    "codex": _CodexAdapter(),
    "cursor": _JsonAgentAdapter(
        "cursor",
        detect_dir=".cursor",
        detect_bins=("cursor",),
        global_rel=(".cursor", "mcp.json"),
        project_rel=(".cursor", "mcp.json"),
        servers_path=("mcpServers",),
        entry_builder=_cursor_value,
    ),
    "opencode": _JsonAgentAdapter(
        "opencode",
        detect_dir=".config/opencode",
        detect_bins=("opencode",),
        global_rel=(".config", "opencode", "opencode.json"),
        project_rel=("opencode.json",),
        servers_path=("mcp", "servers"),
        entry_builder=_opencode_value,
        check_jsonc_sibling=True,
    ),
    "vscode": _ManualHostAdapter(
        "vscode",
        servers_path=("servers",),
        entry_builder=_vscode_value,
        hint="VS Code user MCP settings are managed in the VS Code user profile; project scope writes .vscode/mcp.json.",
        project_rel=(".vscode", "mcp.json"),
    ),
    "copilot": _ManualHostAdapter(
        "copilot",
        servers_path=("servers",),
        entry_builder=_vscode_value,
        hint="GitHub Copilot uses .vscode/mcp.json for project scope or VS Code user MCP settings.",
        project_rel=(".vscode", "mcp.json"),
    ),
    "windsurf": _JsonAgentAdapter(
        "windsurf",
        detect_dir=".codeium/windsurf",
        detect_bins=("windsurf",),
        global_rel=(".codeium", "windsurf", "mcp_config.json"),
        project_rel=(".windsurf", "mcp_config.json"),
        servers_path=("mcpServers",),
        entry_builder=_antigravity_value,
    ),
    "gemini-cli": _JsonAgentAdapter(
        "gemini-cli",
        detect_dir=".gemini",
        detect_bins=("gemini",),
        global_rel=(".gemini", "settings.json"),
        project_rel=(".gemini", "settings.json"),
        servers_path=("mcpServers",),
        entry_builder=_standard_mcp_value,
    ),
    "cline": _ManualHostAdapter(
        "cline",
        servers_path=("mcpServers",),
        entry_builder=_standard_mcp_value,
        hint="Cline stores cline_mcp_settings.json inside VS Code globalStorage; paste the snippet via Cline MCP Settings.",
        project_rel=None,
    ),
    "roo-code": _ManualHostAdapter(
        "roo-code",
        servers_path=("mcpServers",),
        entry_builder=_standard_mcp_value,
        hint="Roo Code uses .roo/mcp.json for project scope or VS Code globalStorage for user scope.",
        project_rel=(".roo", "mcp.json"),
    ),
}


HOST_CAPABILITIES: dict[str, dict[str, Any]] = {
    "opencode": {
        "agent": "opencode",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json",
        "servers_key": "mcp.servers",
        "hooks": {"pre_edit": False, "post_edit": False, "plugin_template": True},
    },
    "claude": {
        "agent": "claude",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json_or_cli",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": True, "post_edit": False, "event": "PreToolUse"},
    },
    "codex": {
        "agent": "codex",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "toml_or_cli",
        "servers_key": "mcp_servers",
        "hooks": {"pre_edit": True, "post_edit": False, "event": "PreToolUse"},
    },
    "cursor": {
        "agent": "cursor",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": True, "event": "afterFileEdit"},
    },
    "antigravity": {
        "agent": "antigravity",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "copilot": {
        "agent": "copilot",
        "capability_status": "supported",
        "scopes": ("project",),
        "config_format": "json",
        "servers_key": "servers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "vscode": {
        "agent": "vscode",
        "capability_status": "supported",
        "scopes": ("project",),
        "config_format": "json",
        "servers_key": "servers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "windsurf": {
        "agent": "windsurf",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "gemini-cli": {
        "agent": "gemini-cli",
        "capability_status": "supported",
        "scopes": ("project", "user"),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "cline": {
        "agent": "cline",
        "capability_status": "manual",
        "scopes": (),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
    "roo-code": {
        "agent": "roo-code",
        "capability_status": "supported",
        "scopes": ("project",),
        "config_format": "json",
        "servers_key": "mcpServers",
        "hooks": {"pre_edit": False, "post_edit": False},
    },
}


def get_host_capability(agent: str) -> dict[str, Any]:
    """Return verified capability metadata for a coding-agent host."""
    clean = str(agent or "").strip().lower()
    cap = HOST_CAPABILITIES.get(clean)
    if cap is not None:
        return dict(cap)
    return {
        "agent": clean,
        "capability_status": "unsupported",
        "scopes": (),
        "config_format": "unknown",
        "servers_key": "",
        "hooks": {"pre_edit": False, "post_edit": False},
    }
