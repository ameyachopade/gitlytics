# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Disposable in-process diagnostics for the local stdio MCP server."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from gitlytics.mcp.server import (
    DEFAULT_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    LocalMcpServer,
    run_stdio_server,
)


def _new_disposable_server(
    *,
    data_dir: str | Path = "./data",
    allowed_root: str | Path | None = None,
    readonly: bool = True,
) -> LocalMcpServer:
    return LocalMcpServer(
        data_dir=str(data_dir),
        allowed_root=allowed_root,
        readonly=readonly,
    )


def run_mcp_check(
    *,
    data_dir: str | Path = "./data",
    allowed_root: str | Path | None = None,
) -> dict[str, Any]:
    """Exercise handshake, tool/prompt/resource discovery, and --readonly enforcement."""
    server = _new_disposable_server(data_dir=data_dir, allowed_root=allowed_root, readonly=True)
    init_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0]},
        }
    )
    tools_resp = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    prompts_resp = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "prompts/list"})
    resources_resp = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    ro_probe = server.call_tool("local_sync_archive", {})

    tools = (tools_resp or {}).get("result", {}).get("tools", [])
    prompts = (prompts_resp or {}).get("result", {}).get("prompts", [])
    resources = (resources_resp or {}).get("result", {}).get("resources", [])
    ro_blocked = bool(
        ro_probe.get("isError") is True
        and (ro_probe.get("structuredContent") or {}).get("code") == "readonly_blocked"
    )

    return {
        "ok": bool(init_resp and "result" in init_resp and len(tools) == 11 and ro_blocked),
        "protocol_version": (init_resp or {}).get("result", {}).get("protocolVersion", DEFAULT_PROTOCOL_VERSION),
        "tool_count": len(tools),
        "prompt_count": len(prompts),
        "resource_count": len(resources),
        "readonly_enforced": ro_blocked,
    }


def run_mcp_list_tools(
    *,
    data_dir: str | Path = "./data",
    allowed_root: str | Path | None = None,
    toolsets: str | None = None,
    exclude_tools: str | None = None,
) -> dict[str, Any]:
    """List canonical tools exposed by the local MCP server."""
    server = LocalMcpServer(
        data_dir=str(data_dir),
        allowed_root=allowed_root,
        toolsets=toolsets,
        exclude_tools=exclude_tools,
    )
    resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) or {}
    tools = resp.get("result", {}).get("tools", [])
    return {
        "count": len(tools),
        "tools": [
            {
                "name": t["name"],
                "title": t.get("title", ""),
                "readOnlyHint": bool((t.get("annotations") or {}).get("readOnlyHint", True)),
            }
            for t in tools
        ],
    }


def run_mcp_capabilities(
    *,
    data_dir: str | Path = "./data",
    allowed_root: str | Path | None = None,
) -> dict[str, Any]:
    """Inspect negotiated MCP capabilities and protocol versions."""
    server = _new_disposable_server(data_dir=data_dir, allowed_root=allowed_root, readonly=True)
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0]},
        }
    ) or {}
    result = resp.get("result") or {}
    return {
        "protocol_version": result.get("protocolVersion", DEFAULT_PROTOCOL_VERSION),
        "supported_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "capabilities": dict(result.get("capabilities") or {}),
        "server_info": dict(result.get("serverInfo") or {}),
    }


def run_mcp_diagnose(
    *,
    data_dir: str | Path = "./data",
    allowed_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run full stdio round-trip diagnosis confirming every stdout line is valid JSON-RPC."""
    check = run_mcp_check(data_dir=data_dir, allowed_root=allowed_root)
    caps = run_mcp_capabilities(data_dir=data_dir, allowed_root=allowed_root)

    frames_in = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        ]
    ) + "\n"
    out_buf = io.StringIO()
    run_stdio_server(
        data_dir=str(data_dir),
        allowed_root=allowed_root,
        readonly=True,
        stdin=io.StringIO(frames_in),
        stdout=out_buf,
    )
    raw_lines = [ln for ln in out_buf.getvalue().splitlines() if ln.strip()]
    parsed_ok = True
    for line in raw_lines:
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
                parsed_ok = False
        except json.JSONDecodeError:
            parsed_ok = False

    stdout_clean = parsed_ok and len(raw_lines) == 3
    return {
        "ok": bool(check["ok"] and stdout_clean),
        "stdout_clean": stdout_clean,
        "frames_verified": len(raw_lines),
        "check": check,
        "capabilities": caps["capabilities"],
    }


def handle_mcp_diagnostic_command(subcommand: str, args: Any) -> int:
    """CLI handler for `gitlytics mcp check|list-tools|capabilities|diagnose`."""
    data_dir = getattr(args, "data_dir", "./data") or "./data"
    allowed_root = getattr(args, "allowed_root", None)
    want_json = bool(getattr(args, "as_json", False))

    cmd = str(subcommand or "").strip().lower()
    if cmd == "check":
        payload = run_mcp_check(data_dir=data_dir, allowed_root=allowed_root)
    elif cmd == "list-tools":
        payload = run_mcp_list_tools(
            data_dir=data_dir,
            allowed_root=allowed_root,
            toolsets=getattr(args, "toolsets", None),
            exclude_tools=getattr(args, "exclude_tools", None),
        )
    elif cmd == "capabilities":
        payload = run_mcp_capabilities(data_dir=data_dir, allowed_root=allowed_root)
    elif cmd == "diagnose":
        payload = run_mcp_diagnose(data_dir=data_dir, allowed_root=allowed_root)
    else:
        raise ValueError(f"Unsupported mcp diagnostic subcommand: {subcommand!r}")

    if want_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"mcp {cmd}:")
        for key, value in payload.items():
            if isinstance(value, list):
                print(f"  {key} ({len(value)}):")
                for item in value:
                    if isinstance(item, dict) and "name" in item:
                        ro = "read-only" if item.get("readOnlyHint") else "mutating"
                        print(f"    - {item['name']} ({ro})")
                    else:
                        print(f"    - {item}")
            elif isinstance(value, dict):
                print(f"  {key}:")
                for sub_k, sub_v in value.items():
                    print(f"    {sub_k}: {sub_v}")
            else:
                print(f"  {key}: {value}")
    return 0 if payload.get("ok", True) else 1


__all__ = [
    "handle_mcp_diagnostic_command",
    "run_mcp_capabilities",
    "run_mcp_check",
    "run_mcp_diagnose",
    "run_mcp_list_tools",
]
