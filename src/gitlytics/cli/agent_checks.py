# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Offline-first coding-agent diagnostics (`diagnose_agents`)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from gitlytics.cli.agent_adapters import (
    ADAPTERS,
    HOST_CAPABILITIES,
    _get_nested_dict,
    _has_jsonc_comments,
    _read_json_object,
)
from gitlytics.cli.hooks import _AGENT_SPECS, _entry_contains_marker


def _run_local_mcp_handshake() -> dict[str, Any]:
    """Exercise an in-process local stdio MCP initialize + tools/list handshake."""
    try:
        from gitlytics.mcp.server import LocalMcpServer

        server = LocalMcpServer()
        init_resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "gitlytics-doctor", "version": "1.0"},
                },
            }
        )
        list_resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            }
        )
        tools = (list_resp or {}).get("result", {}).get("tools", [])
        ok = bool(init_resp and "result" in init_resp and isinstance(tools, list))
        return {
            "ok": ok,
            "tool_count": len(tools) if isinstance(tools, list) else 0,
            "error": None if ok else "Local MCP handshake did not return expected capabilities.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "tool_count": 0,
            "error": str(exc),
        }


def _inspect_agent_config(
    agent_name: str,
    *,
    root: Path,
    home: Path,
) -> tuple[str, str | None, list[str]]:
    """Inspect project and user config files for an agent without mutating anything."""
    adapter = ADAPTERS.get(agent_name)
    if adapter is None:
        return "unsupported", None, []

    servers_path: tuple[str, ...] = getattr(adapter, "_servers_path", ("mcpServers",))
    if agent_name == "claude":
        servers_path = ("mcpServers",)

    candidates: list[Path] = []
    proj_path = adapter.config_path("project", home=home, cwd=root)
    if proj_path is not None:
        candidates.append(proj_path)
    user_path = adapter.config_path("global", home=home, cwd=root)
    if user_path is not None and user_path not in candidates:
        candidates.append(user_path)

    for cfg_path in candidates:
        jsonc_sibling = cfg_path.with_suffix(".jsonc")
        if getattr(adapter, "_check_jsonc_sibling", False) and jsonc_sibling.exists():
            return "jsonc_manual", str(jsonc_sibling), [
                f"Detected JSONC config at {jsonc_sibling}; verify gitlytics entry manually."
            ]
        if not cfg_path.exists():
            continue
        if cfg_path.suffix.lower() == ".toml":
            try:
                raw_toml = cfg_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return "unreadable", str(cfg_path), [f"Could not read {cfg_path}."]
            has_gitlytics_toml = any(
                not line.lstrip().startswith("#") and "[mcp_servers.gitlytics" in line
                for line in raw_toml.splitlines()
            )
            if has_gitlytics_toml:
                return "configured", str(cfg_path), []
            return "not_configured", str(cfg_path), [
                f"Run `gitlytics init --agent {agent_name}` to configure MCP."
            ]
        try:
            raw_text = cfg_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "unreadable", str(cfg_path), [f"Could not read {cfg_path}."]
        if _has_jsonc_comments(raw_text):
            return "jsonc_manual", str(cfg_path), [
                f"Config {cfg_path} contains JSONC comments; update manually."
            ]
        data, err = _read_json_object(cfg_path)
        if data is None:
            return "invalid_json", str(cfg_path), [err or f"Invalid JSON in {cfg_path}."]
        container = _get_nested_dict(data, servers_path)
        if container and any(k in container for k in ("gitlytics", "gitlytics-local")):
            return "configured", str(cfg_path), []
        return "not_configured", str(cfg_path), [
            f"Run `gitlytics init --agent {agent_name}` to add Gitlytics MCP."
        ]

    return "not_configured", str(candidates[0]) if candidates else None, []


def _inspect_agent_hooks(agent_name: str, *, root: Path, home: Path) -> str:
    spec = _AGENT_SPECS.get(agent_name)
    if spec is None:
        return "unsupported"
    rel = spec["rel_path"]
    event_key = spec["event"]
    for base in (root, home):
        cfg_path = base / rel
        if not cfg_path.exists():
            continue
        try:
            raw_text = cfg_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "unreadable"
        if _has_jsonc_comments(raw_text):
            return "jsonc_manual"
        data, _ = _read_json_object(cfg_path)
        if not isinstance(data, dict):
            return "invalid_json"
        hooks_obj = data.get("hooks")
        if isinstance(hooks_obj, dict) and isinstance(hooks_obj.get(event_key), list):
            if any(_entry_contains_marker(entry) for entry in hooks_obj[event_key]):
                return "installed"
    return "not_installed"


def diagnose_agents(
    *,
    root: Path,
    offline: bool = True,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    include_mcp: bool = True,
    include_hooks: bool = True,
) -> list[dict[str, Any]]:
    """Inspect coding-agent configs, hooks, and local MCP handshake without network calls.

    Cloud checks are skipped unless ``offline=False`` is explicitly selected, and
    no ambient credentials are ever read or transmitted.
    """
    resolved_root = Path(root).expanduser().resolve()
    resolved_home = Path(home).expanduser().resolve() if home is not None else Path.home()
    handshake = _run_local_mcp_handshake() if include_mcp else None

    diagnostics: list[dict[str, Any]] = []
    for agent_name, cap in HOST_CAPABILITIES.items():
        adapter = ADAPTERS.get(agent_name)
        detected = (
            bool(adapter.detect(home=resolved_home, which=which))
            if adapter is not None
            else False
        )
        config_status, config_path, suggestions = _inspect_agent_config(
            agent_name,
            root=resolved_root,
            home=resolved_home,
        )
        hook_status = (
            _inspect_agent_hooks(agent_name, root=resolved_root, home=resolved_home)
            if include_hooks
            else "skipped"
        )
        cloud_status = "skipped_offline" if offline else "online_ready_unauthenticated"

        diagnostics.append(
            {
                "agent": agent_name,
                "detected": detected,
                "capability_status": cap["capability_status"],
                "config_status": config_status,
                "config_path": config_path,
                "hook_status": hook_status,
                "hook_capabilities": dict(cap.get("hooks", {})),
                "local_mcp_handshake": handshake,
                "cloud_check_status": cloud_status,
                "suggestions": suggestions,
            }
        )

    return diagnostics


__all__ = ["diagnose_agents"]
