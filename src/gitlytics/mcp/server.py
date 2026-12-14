# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Zero-dependency local MCP 2025-03-26 stdio server (`gitlytics mcp`).

Security invariants:
- No tool schema exposes a `token` or credential argument so secrets never
  enter LLM chat transcripts. GitHub tokens are read exclusively from
  GITLYTICS_TOKEN or GITHUB_TOKEN environment variables.
- All logging and accidental prints during tool execution are routed to
  sys.stderr so sys.stdout carries only newline-delimited JSON-RPC 2.0 frames.
- CSV vault queries read only `traffic_*.csv` files directly inside the
  configured `data_dir`.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional, TextIO

from gitlytics._version import __version__
from gitlytics.io.rows import safe_int

from .intelligence_tools import local_analyze_repo
from .schemas import (
    LOCAL_PROMPT_DEFINITIONS,
    LOCAL_RESOURCE_DEFINITIONS,
    LOCAL_TOOL_ALLOWED_ARGS,
    LOCAL_TOOL_BY_NAME,
    LOCAL_TOOL_DEFINITIONS,
    MAX_LOCAL_WIDGET_BATCH_SIZE,
)
from .vault_tools import (
    aggregate_weekly_rows as _aggregate_weekly_rows,
    csv_archive_may_overlap_cutoff as _csv_archive_may_overlap_cutoff,
    list_vault_files,
    query_csv_vault,
    read_vault_csv_cached as _read_vault_csv_cached,
)
from .widget_tools import (
    build_widget_batch,
    build_widget_embed,
    validate_color as _validate_color,
    validate_href as _validate_href,
    validate_safe_text as _validate_safe_text,
)

logger = logging.getLogger(__name__)

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

_LAZY_MCP_DEPS: dict[str, tuple[str, str]] = {
    "fetch_traffic": ("gitlytics.sdk", "fetch_traffic"),
    "sync": ("gitlytics.sdk", "sync"),
    "fetch_star_history": ("gitlytics.core.stars", "fetch_star_history"),
    "validate_owner_repo": ("gitlytics.core.validation", "validate_owner_repo"),
}


def __getattr__(name: str):
    """Lazily resolve SDK/core helpers so `gitlytics mcp` never eagerly imports pandas."""
    target = _LAZY_MCP_DEPS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    return getattr(importlib.import_module(mod_name), attr_name)


def _resolve_dep(name: str):
    """Return a monkeypatched callable from module globals if present, else import lazily."""
    patched = globals().get(name)
    if patched is not None:
        return patched
    mod_name, attr_name = _LAZY_MCP_DEPS[name]
    return getattr(importlib.import_module(mod_name), attr_name)


def _resolve_env_token() -> Optional[str]:
    raw = os.environ.get("GITLYTICS_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    cleaned = raw.strip()
    return cleaned or None


def _require_env_token() -> str:
    token = _resolve_env_token()
    if not token:
        raise ValueError(
            "No GitHub token found in environment. Set GITLYTICS_TOKEN or GITHUB_TOKEN "
            "in your MCP client env config (never paste tokens into chat)."
        )
    return token


def _tool_result(
    payload: Any,
    *,
    is_error: bool = False,
    text_override: Optional[str] = None,
) -> dict[str, Any]:
    if text_override is not None:
        text = text_override
    elif isinstance(payload, str):
        text = payload
    else:
        text = json.dumps(payload, separators=(",", ":"), default=str)
    out: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if isinstance(payload, dict):
        out["structuredContent"] = payload
    return out


class LocalMcpServer:
    """In-process JSON-RPC 2.0 dispatcher for local stdio `gitlytics mcp`."""

    def __init__(self, data_dir: str = "./data", api_base: str = "https://api.gitlytics.dev"):
        self.data_dir = Path(data_dir).expanduser().resolve()
        cleaned_base = (api_base or "https://api.gitlytics.dev").strip().rstrip("/")
        if not cleaned_base.startswith(("https://", "http://")):
            raise ValueError("api_base must start with https:// or http://")
        self.api_base = cleaned_base

    def _list_vault_files(self) -> list[dict[str, Any]]:
        return list_vault_files(self.data_dir)

    def _query_csv_vault(
        self,
        repo_name: Optional[str] = None,
        days: int = 90,
        granularity: str = "daily",
    ) -> dict[str, Any]:
        return query_csv_vault(
            self.data_dir,
            repo_name=repo_name,
            days=days,
            granularity=granularity,
            validate_owner_repo_fn=_resolve_dep("validate_owner_repo"),
        )

    def _build_widget_embed(self, **kwargs: Any) -> dict[str, Any]:
        return build_widget_embed(
            api_base=self.api_base,
            validate_owner_repo_fn=_resolve_dep("validate_owner_repo"),
            **kwargs,
        )

    def _build_widget_batch(
        self,
        *,
        items: list[dict[str, Any]],
        defaults: Optional[dict[str, Any]] = None,
        format: str = "markdown",
        layout: str = "none",
        on_error: str = "partial",
        include_items: bool = True,
    ) -> dict[str, Any]:
        return build_widget_batch(
            api_base=self.api_base,
            items=items,
            defaults=defaults,
            format=format,
            layout=layout,
            on_error=on_error,
            include_items=include_items,
            validate_owner_repo_fn=_resolve_dep("validate_owner_repo"),
        )

    def _read_resource(self, uri: str) -> Optional[dict[str, Any]]:
        if uri == "gitlytics://local/vault-summary":
            data = self._query_csv_vault(days=90, granularity="summary")
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(data, separators=(",", ":")),
                    }
                ]
            }
        if uri == "gitlytics://local/files":
            data = {"data_dir": str(self.data_dir), "files": self._list_vault_files()}
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(data, separators=(",", ":")),
                    }
                ]
            }
        return None

    def _get_prompt(self, name: str, arguments: dict[str, Any]) -> Optional[dict[str, Any]]:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "audit_local_vault":
            days = int(args.get("days") or 90)
            text = (
                f"Audit the local Gitlytics CSV vault over the last {days} days.\n"
                f"1. Call local_vault_summary(days={days}) to inspect tracked repos and date coverage.\n"
                f"2. Call local_query_csv_vault(days={days}, granularity='weekly') for trend velocity.\n"
                "3. Summarize views, clones, clone-to-visitor ratio, and any missing archive days."
            )
            return {
                "description": LOCAL_PROMPT_DEFINITIONS[0]["description"],
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "create_badge_row":
            owner_raw = str(args.get("owner") or "").strip()
            repo_raw = str(args.get("repo") or "").strip()
            if not owner_raw or not repo_raw:
                raise ValueError("owner and repo are required for prompt 'create_badge_row'.")
            owner, repo = _resolve_dep("validate_owner_repo")(owner_raw, repo_raw)
            from gitlytics.mcp.widget_tools import _validate_slug

            theme = _validate_slug("theme", args.get("theme") or "gitlytics-dark")
            text = (
                f"Build a unified Gitlytics badge row for {owner}/{repo}.\n"
                f"Call local_build_widget_batch once with defaults={{owner: '{owner}', repo: '{repo}', theme: '{theme}', variant: 'clay'}}, "
                "layout='inline_markdown', and items for live_badge (views, clones, stars) plus stack tech_badges."
            )
            return {
                "description": LOCAL_PROMPT_DEFINITIONS[1]["description"],
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        return None

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            return _tool_result({"error": "Tool arguments must be a JSON object."}, is_error=True)

        canonical_name = "analyze_local_repo" if name == "local_analyze_repo" else name
        allowed = LOCAL_TOOL_ALLOWED_ARGS.get(canonical_name)
        if allowed is not None:
            unknown = sorted(set(arguments.keys()) - allowed)
            if unknown:
                return _tool_result(
                    {"error": f"Unsupported argument(s) for {name}: {unknown}."},
                    is_error=True,
                )

        # Route any incidental prints inside SDK calls to stderr so stdout stays pure JSON-RPC.
        with contextlib.redirect_stdout(sys.stderr):
            try:
                if canonical_name == "local_vault_summary":
                    summary_data = self._query_csv_vault(
                        days=arguments.get("days", 90),
                        granularity="summary",
                    )
                    summary_data["files"] = self._list_vault_files()
                    return _tool_result(summary_data)
                if canonical_name == "local_query_csv_vault":
                    return _tool_result(
                        self._query_csv_vault(
                            repo_name=arguments.get("repo_name"),
                            days=arguments.get("days", 90),
                            granularity=arguments.get("granularity", "daily"),
                        )
                    )
                if canonical_name == "local_fetch_traffic":
                    token = _require_env_token()
                    repo_name = arguments.get("repo_name")
                    if repo_name:
                        validate_owner_repo_fn = _resolve_dep("validate_owner_repo")
                        owner, _, repo = str(repo_name).partition("/")
                        co, cr = validate_owner_repo_fn(owner, repo)
                        repo_name = f"{co}/{cr}"
                    fetch_traffic_fn = _resolve_dep("fetch_traffic")
                    payload = fetch_traffic_fn(
                        token=token,
                        repo_name=repo_name,
                        print_table=False,
                        return_format="summary",
                        metrics=arguments.get("metrics"),
                        export_public_only=not bool(arguments.get("include_private", False)),
                    )
                    if isinstance(payload, dict) and "meta" not in payload:
                        payload = {
                            **payload,
                            "meta": {
                                "source": "github_live_api",
                                "window_days": 14,
                                "truncated": False,
                            },
                        }
                    return _tool_result(payload)
                if canonical_name == "local_sync_archive":
                    token = _require_env_token()
                    repo_name = arguments.get("repo_name")
                    if repo_name:
                        validate_owner_repo_fn = _resolve_dep("validate_owner_repo")
                        owner, _, repo = str(repo_name).partition("/")
                        co, cr = validate_owner_repo_fn(owner, repo)
                        repo_name = f"{co}/{cr}"
                    sync_fn = _resolve_dep("sync")
                    rows = sync_fn(
                        token=token,
                        repo_name=repo_name,
                        data_dir=str(self.data_dir),
                        output_mode=str(arguments.get("output_mode") or "monthly"),
                        public_only=bool(arguments.get("public_only", True)),
                    )
                    return _tool_result(
                        {
                            "synced_rows": rows,
                            "data_dir": str(self.data_dir),
                            "meta": {
                                "source": "local_csv_vault",
                                "window_days": 14,
                                "truncated": False,
                            },
                        }
                    )
                if canonical_name == "local_star_history":
                    validate_owner_repo_fn = _resolve_dep("validate_owner_repo")
                    owner, repo = validate_owner_repo_fn(
                        str(arguments.get("owner") or ""),
                        str(arguments.get("repo") or ""),
                    )
                    fetch_stars_fn = _resolve_dep("fetch_star_history")
                    points = list(fetch_stars_fn(owner, repo, token=_resolve_env_token()) or [])
                    last_pt = points[-1] if points else {}
                    current_stars = safe_int(last_pt.get("stars", last_pt.get("total", 0)))
                    milestones = [10, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000]
                    next_milestone = next((m for m in milestones if m > current_stars), current_stars + 10000)
                    return _tool_result(
                        {
                            "repo": f"{owner}/{repo}",
                            "current_stars": current_stars,
                            "next_milestone": next_milestone,
                            "stars_to_next_milestone": max(0, next_milestone - current_stars),
                            "point_count": len(points),
                            "points": points[-120:],
                            "meta": {
                                "source": "github_star_history",
                                "point_count": len(points),
                                "truncated": len(points) > 120,
                            },
                        }
                    )
                if canonical_name == "analyze_local_repo":
                    return _tool_result(
                        local_analyze_repo(
                            path=arguments.get("path") or ".",
                            days=int(arguments.get("days", 90)),
                            files=arguments.get("files"),
                            staged=bool(arguments.get("staged", False)),
                            bucket_filter=str(arguments.get("bucket_filter") or "source_code"),
                            profile_mode=str(arguments.get("profile_mode") or "auto"),
                            response_format=str(arguments.get("response_format") or "concise"),
                        )
                    )
                if canonical_name == "local_build_widget_embed":
                    return _tool_result(self._build_widget_embed(**arguments))
                if canonical_name == "local_build_widget_batch":
                    batch_res = self._build_widget_batch(**arguments)
                    text_override: Optional[str] = None
                    if batch_res.get("combined_snippet"):
                        lines = [
                            f"Built {batch_res['succeeded']}/{batch_res['requested']} widgets.",
                            batch_res["combined_snippet"],
                        ]
                        if batch_res.get("errors"):
                            lines.append(
                                "Errors: " + json.dumps(batch_res["errors"], separators=(",", ":"))
                            )
                        text_override = "\n".join(lines)
                    return _tool_result(batch_res, text_override=text_override)
            except Exception as exc:
                return _tool_result({"error": str(exc)}, is_error=True)

        return _tool_result({"error": f"Unknown tool: {name}"}, is_error=True)

    def handle_message(self, msg: Any) -> Optional[dict[str, Any]]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        req_id = msg.get("id")
        method = str(msg.get("method"))
        params = msg.get("params") or {}

        if req_id is None:
            return None

        if method == "initialize":
            req_ver = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
            negotiated = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {"name": "gitlytics", "version": __version__},
                    "instructions": (
                        "Local Gitlytics MCP server: query offline CSV vaults with local_vault_summary "
                        "or local_query_csv_vault, analyze local Git checkouts or run pre-edit risk checks "
                        "offline with analyze_local_repo, and generate multiple README badges in 1 call "
                        "via local_build_widget_batch."
                    ),
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": LOCAL_TOOL_DEFINITIONS}}
        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            if tool_name not in LOCAL_TOOL_BY_NAME and tool_name != "local_analyze_repo":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": self.call_tool(tool_name, tool_args)}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": LOCAL_RESOURCE_DEFINITIONS}}
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            res = self._read_resource(uri)
            if res is None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": LOCAL_PROMPT_DEFINITIONS}}
        if method == "prompts/get":
            prompt_name = str(params.get("name") or "")
            try:
                prompt_res = self._get_prompt(prompt_name, params.get("arguments") or {})
            except ValueError as exc:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(exc)}}
            if prompt_res is None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown prompt: {prompt_name}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": prompt_res}

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio_server(
    data_dir: str = "./data",
    api_base: str = "https://api.gitlytics.dev",
    *,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
) -> None:
    """Run the local Gitlytics MCP server over newline-delimited JSON-RPC stdio."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    server = LocalMcpServer(data_dir=data_dir, api_base=api_base)

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
            continue

        if isinstance(msg, list):
            if not msg or len(msg) > 20:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Batch must contain 1 to 20 requests"},
                }
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
                continue
            responses = []
            for item in msg:
                r = server.handle_message(item)
                if r is not None:
                    responses.append(r)
            if responses:
                out_stream.write(json.dumps(responses, default=str) + "\n")
                out_stream.flush()
            continue

        response = server.handle_message(msg)
        if response is not None:
            out_stream.write(json.dumps(response, default=str) + "\n")
            out_stream.flush()


__all__ = [
    "DEFAULT_PROTOCOL_VERSION",
    "LOCAL_PROMPT_DEFINITIONS",
    "LOCAL_RESOURCE_DEFINITIONS",
    "LOCAL_TOOL_ALLOWED_ARGS",
    "LOCAL_TOOL_BY_NAME",
    "LOCAL_TOOL_DEFINITIONS",
    "MAX_LOCAL_WIDGET_BATCH_SIZE",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "LocalMcpServer",
    "_aggregate_weekly_rows",
    "_csv_archive_may_overlap_cutoff",
    "_read_vault_csv_cached",
    "_resolve_dep",
    "_validate_color",
    "_validate_href",
    "_validate_safe_text",
    "run_stdio_server",
]
