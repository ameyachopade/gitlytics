# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Zero-dependency local MCP 2026-07-28 stdio server with 2025-06-18 default (`gitlytics mcp`).

Security invariants:
- No tool schema exposes a `token` or credential argument so secrets never
  enter LLM chat transcripts. GitHub tokens are read exclusively from
  GITLYTICS_TOKEN or GITHUB_TOKEN environment variables.
- All logging and accidental prints during tool execution are routed to
  sys.stderr so sys.stdout carries only newline-delimited JSON-RPC 2.0 frames.
- CSV vault queries read only `traffic_*.csv` files directly inside the
  configured `data_dir`.
- `--readonly` blocks mutating tools before touching disk or network.
- `--lockdown` recursively redacts untrusted commit messages, branch names,
  author/committer identities, and repository policy free-text across tool
  results and resource reads.
"""

from __future__ import annotations

import contextlib
import difflib
import importlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, TextIO
from urllib.parse import parse_qs, urlsplit

from gitlytics._version import __version__
from gitlytics.io.rows import safe_int

from .intelligence_tools import (
    local_analyze_repo,
    local_gate_check,
    local_release_check,
    local_repo_audit,
    local_test_impact,
    read_local_agent_readiness_resource,
    read_local_codeowners_resource,
    read_local_policy_resource,
)
from .schemas import (
    LOCAL_LEGACY_TOOL_ALIASES,
    LOCAL_PROMPT_DEFINITIONS,
    LOCAL_RESOURCE_DEFINITIONS,
    LOCAL_TOOLSETS,
    LOCAL_TOOL_ALLOWED_ARGS,
    LOCAL_TOOL_BY_NAME,
    LOCAL_TOOL_DEFINITIONS,
    LOCAL_WIDGET_BATCH_ONLY_KEYS,
    LOCAL_WIDGET_SINGLE_ONLY_KEYS,
    MAX_LOCAL_WIDGET_BATCH_SIZE,
    VALID_LOCAL_TOOLSET_NAMES,
    LocalMcpToolError,
    resolve_local_tool_name,
)
from .vault_tools import (
    aggregate_weekly_rows as _aggregate_weekly_rows,
    csv_archive_may_overlap_cutoff as _csv_archive_may_overlap_cutoff,
    list_vault_files,
    local_vault_status,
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

SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"


_MAX_PROGRESS_TOKEN_STR_LEN = 256
_MAX_PROGRESS_TOKEN_INT = (2**63) - 1


def _is_valid_progress_token(token: Any) -> bool:
    if isinstance(token, bool):
        return False
    if isinstance(token, int):
        return abs(token) <= _MAX_PROGRESS_TOKEN_INT
    if isinstance(token, str):
        return bool(token.strip()) and len(token) <= _MAX_PROGRESS_TOKEN_STR_LEN
    return False


def _emit_progress(
    notify: Optional[Callable[[dict[str, Any]], None]],
    token: Any,
    progress: int,
    message: str,
) -> None:
    if notify is None or not _is_valid_progress_token(token):
        return
    notify(
        {
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {
                "progressToken": token,
                "progress": progress,
                "total": 100,
                "message": message,
            },
        }
    )

LOCKDOWN_REDACTED_MARKER = "[redacted:lockdown]"

# Keys whose string values may carry untrusted repository text (commit messages,
# branch names, author identities, or .gitlytics.yml / CODEOWNERS free-text).
_LOCKDOWN_REDACTED_STRING_KEYS: frozenset[str] = frozenset(
    {
        "subject",
        "message",
        "commit_message",
        "body",
        "title",
        "pr_title",
        "release_title",
        "release_notes_markdown",
        "agent_prompt",
        "raw_content",
        "raw_text",
        "raw_yaml",
        "why_it_matters",
        "reason",
        "fix_prompt",
        "prompt",
        "how_to_fix",
        "autofix_label",
        "comment",
        "notes",
        "description",
        "proof",
        "summary",
        "detail",
        "warning",
        "pattern",
        "from",
        "to",
        "top_referrers",
        "top_paths",
        "referrers",
        "popular_paths",
        "referrer",
        "suggested_codeowners_snippet",
        "suggested_patch",
        "branch",
        "head_branch",
        "base_branch",
        "since_tag",
        "author",
        "committer",
        "primary_author",
        "top_author",
        "author_name",
        "committer_name",
        "author_email",
        "committer_email",
        "email",
        "owner",
    }
)

# Keys whose list-of-strings values may embed untrusted commit/policy text or handles.
_LOCKDOWN_REDACTED_LIST_KEYS: frozenset[str] = frozenset(
    {
        "guardrail_checks",
        "commit_messages",
        "comments",
        "authors",
        "reviewers",
        "owners",
        "suggested_owners",
        "declared_owners",
        "active_declared_owners",
        "stale_owners",
        "patch_suggestions",
        "suggested_commands",
        "warnings",
        "referrers",
        "popular_paths",
        "top_referrers",
        "top_paths",
    }
)

# Policy containers whose rule `id` values originate from untrusted repository config.
_LOCKDOWN_UNTRUSTED_ID_CONTAINERS: frozenset[str] = frozenset(
    {
        "repo_rules",
        "matched_rules",
        "forbidden_imports",
    }
)

# Traffic containers whose nested `path` or `url` entries come from external traffic sources.
_LOCKDOWN_UNTRUSTED_PATH_CONTAINERS: frozenset[str] = frozenset(
    {
        "referrers",
        "popular_paths",
        "top_referrers",
        "top_paths",
    }
)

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
        raise LocalMcpToolError(
            "No GitHub token found in environment. Set GITLYTICS_TOKEN or GITHUB_TOKEN "
            "in your MCP client env config (never paste tokens into chat).",
            code="missing_token",
            suggestion="Configure GITLYTICS_TOKEN or GITHUB_TOKEN in the MCP client environment.",
        )
    return token


def _scrub_lockdown_value(
    value: Any,
    *,
    key: Optional[str] = None,
    parent_key: Optional[str] = None,
) -> Any:
    """Recursively redact untrusted free-text fields while preserving structural metrics."""
    if isinstance(value, str):
        if key in _LOCKDOWN_REDACTED_STRING_KEYS:
            return LOCKDOWN_REDACTED_MARKER
        if key == "id" and parent_key in _LOCKDOWN_UNTRUSTED_ID_CONTAINERS:
            return LOCKDOWN_REDACTED_MARKER
        if key in ("path", "url") and parent_key in _LOCKDOWN_UNTRUSTED_PATH_CONTAINERS:
            return LOCKDOWN_REDACTED_MARKER
        return value
    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            next_parent = k_str if isinstance(v, (dict, list, tuple)) else parent_key
            scrubbed[k] = _scrub_lockdown_value(v, key=k_str, parent_key=next_parent)
        return scrubbed
    if isinstance(value, (list, tuple)):
        if key in _LOCKDOWN_REDACTED_LIST_KEYS:
            return [
                LOCKDOWN_REDACTED_MARKER
                if isinstance(item, str)
                else _scrub_lockdown_value(item, parent_key=key)
                for item in value
            ]
        return [_scrub_lockdown_value(item, parent_key=key) for item in value]
    return value


def _apply_lockdown(payload: Any) -> Any:
    """Scrub a tool or resource payload for lockdown mode and mark meta.lockdown=True."""
    scrubbed = _scrub_lockdown_value(payload)
    if isinstance(scrubbed, dict):
        meta = scrubbed.get("meta")
        if isinstance(meta, dict):
            scrubbed["meta"] = {**meta, "lockdown": True}
        else:
            scrubbed["meta"] = {"lockdown": True}
    return scrubbed


def _is_mutating_tool(canonical_name: str) -> bool:
    tool_def = LOCAL_TOOL_BY_NAME.get(canonical_name)
    if tool_def is None:
        return False
    annotations = tool_def.get("annotations") or {}
    return annotations.get("readOnlyHint") is False


def _build_unknown_args_error(
    tool_name: str,
    unknown: list[str],
    allowed: frozenset[str],
) -> LocalMcpToolError:
    allowed_sorted = sorted(allowed)
    hints: list[str] = []
    for bad_key in unknown:
        matches = difflib.get_close_matches(bad_key, allowed_sorted, n=1, cutoff=0.6)
        if matches:
            hints.append(f"did you mean '{matches[0]}'?")
    if hints:
        hint_text = "; ".join(hints)
        message = f"Unsupported argument(s) for {tool_name}: {unknown} ({hint_text})."
        suggestion = f"Check parameter names for {tool_name}: {hint_text} Allowed: {allowed_sorted}."
    else:
        message = f"Unsupported argument(s) for {tool_name}: {unknown}."
        suggestion = f"Allowed parameters for {tool_name}: {allowed_sorted}."
    return LocalMcpToolError(message, code="invalid_arguments", suggestion=suggestion)


def _validate_tool_arguments(
    tool_name: str,
    schema: dict[str, Any],
    arguments: dict[str, Any],
) -> None:
    """Validate required fields and strict JSON Schema types before tool dispatch."""
    properties: dict[str, Any] = schema.get("properties") or {}
    required_keys: list[str] = list(schema.get("required") or ())

    for req_key in required_keys:
        if req_key not in arguments or arguments[req_key] is None:
            raise LocalMcpToolError(
                f"Missing required argument '{req_key}' for {tool_name}.",
                code="invalid_arguments",
                suggestion=f"Provide required parameter '{req_key}' when calling {tool_name}.",
            )

    for key, val in arguments.items():
        prop = properties.get(key)
        if not isinstance(prop, dict):
            continue
        expected_type = prop.get("type")
        if expected_type == "boolean":
            if not isinstance(val, bool):
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be a boolean.",
                    code="invalid_arguments",
                    suggestion=f"Pass true or false (JSON boolean) for '{key}'.",
                )
        elif expected_type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be an integer.",
                    code="invalid_arguments",
                    suggestion=f"Pass a JSON integer for '{key}'.",
                )
            minimum = prop.get("minimum")
            maximum = prop.get("maximum")
            if minimum is not None and val < minimum:
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be >= {minimum} (got {val}).",
                    code="invalid_arguments",
                    suggestion=f"Pass an integer between {minimum} and {maximum}.",
                )
            if maximum is not None and val > maximum:
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be <= {maximum} (got {val}).",
                    code="invalid_arguments",
                    suggestion=f"Pass an integer between {minimum} and {maximum}.",
                )
        elif expected_type == "string":
            if not isinstance(val, str):
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be a string.",
                    code="invalid_arguments",
                )
            allowed_enum = prop.get("enum")
            if allowed_enum is not None and val not in allowed_enum:
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be one of {list(allowed_enum)}.",
                    code="invalid_arguments",
                    suggestion=f"Use one of: {', '.join(str(v) for v in allowed_enum)}.",
                )
        elif expected_type == "array":
            if not isinstance(val, list):
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be an array.",
                    code="invalid_arguments",
                    suggestion=f"Pass a JSON array for '{key}'.",
                )
            min_items = prop.get("minItems")
            max_items = prop.get("maxItems")
            if min_items is not None and len(val) < min_items:
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must contain at least {min_items} item(s).",
                    code="invalid_arguments",
                )
            if max_items is not None and len(val) > max_items:
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must contain at most {max_items} item(s).",
                    code="invalid_arguments",
                )
            item_schema = prop.get("items") or {}
            item_type = item_schema.get("type") if isinstance(item_schema, dict) else None
            if item_type == "string" and any(not isinstance(el, str) for el in val):
                raise LocalMcpToolError(
                    f"All elements of '{key}' for {tool_name} must be strings.",
                    code="invalid_arguments",
                )
            if item_type == "object" and any(not isinstance(el, dict) for el in val):
                raise LocalMcpToolError(
                    f"All elements of '{key}' for {tool_name} must be JSON objects.",
                    code="invalid_arguments",
                )
        elif expected_type == "object":
            if not isinstance(val, dict):
                raise LocalMcpToolError(
                    f"Argument '{key}' for {tool_name} must be a JSON object.",
                    code="invalid_arguments",
                )


def _validate_prompt_path(raw: Any) -> str:
    """Validate a relative repository path before interpolating it into prompt instructions."""
    if raw is None:
        return "."
    if not isinstance(raw, str):
        raise ValueError("Prompt argument 'path' must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        return "."
    if len(cleaned) > 256:
        raise ValueError("Prompt argument 'path' is too long.")
    if cleaned.startswith("-"):
        raise ValueError("Prompt argument 'path' must not start with '-'.")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in ("'", '"', "`") for ch in cleaned):
        raise ValueError("Prompt argument 'path' contains forbidden control or quote characters.")
    if ".." in Path(cleaned.replace("\\", "/")).parts:
        raise ValueError("Prompt argument 'path' must not contain '..' traversal segments.")
    return cleaned


def _validate_prompt_since_tag(raw: Any) -> Optional[str]:
    """Validate a Git tag/ref before interpolating it into prompt instructions."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Prompt argument 'since_tag' must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > 256 or ".." in cleaned:
        raise ValueError("Prompt argument 'since_tag' must be a single valid Git tag or ref.")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in ("'", '"', "`") for ch in cleaned):
        raise ValueError("Prompt argument 'since_tag' contains forbidden control or quote characters.")
    from gitlytics.intelligence._git_runner import validate_git_ref

    return validate_git_ref(cleaned)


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


def _parse_csv_or_sequence(
    raw: str | Sequence[str],
    *,
    param_name: str,
) -> list[str]:
    """Parse a comma-separated string or sequence of strings into stripped non-empty tokens."""
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    if isinstance(raw, (list, tuple, set, frozenset)):
        items: list[str] = []
        for entry in raw:
            if not isinstance(entry, str):
                raise ValueError(f"{param_name} entries must be strings.")
            cleaned = entry.strip()
            if cleaned:
                items.append(cleaned)
        return items
    raise ValueError(f"{param_name} must be a comma-separated string or sequence of strings.")


def resolve_local_enabled_tools(
    *,
    toolsets: Optional[str | Sequence[str]] = None,
    exclude_tools: Optional[str | Sequence[str]] = None,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """Resolve enabled canonical local_* tools from toolsets and exclude_tools controls.

    Precedence:
    - Explicit CLI/constructor values override GITLYTICS_MCP_TOOLSETS / GITLYTICS_MCP_EXCLUDE_TOOLS.
    - Omitted toolsets defaults to "all" (all 11 canonical tools).
    - Invalid or explicitly empty toolset values fail fast with ValueError.
    - exclude_tools always wins over toolsets (resolving legacy aliases too).
    """
    valid_display = ", ".join(sorted(VALID_LOCAL_TOOLSET_NAMES))

    if toolsets is None:
        env_toolsets = os.environ.get("GITLYTICS_MCP_TOOLSETS")
        raw_toolsets: Optional[str | Sequence[str]] = (
            None if (env_toolsets is None or not env_toolsets.strip()) else env_toolsets
        )
        toolsets_param = "GITLYTICS_MCP_TOOLSETS"
    else:
        raw_toolsets = toolsets
        toolsets_param = "toolsets"

    if raw_toolsets is None:
        active_toolsets = frozenset(LOCAL_TOOLSETS.keys())
    else:
        parsed_ts = [
            t.lower()
            for t in _parse_csv_or_sequence(raw_toolsets, param_name=toolsets_param)
        ]
        if not parsed_ts:
            raise ValueError(
                f"{toolsets_param} must specify at least one valid toolset. "
                f"Valid toolsets: {valid_display}."
            )
        invalid = sorted(set(parsed_ts) - VALID_LOCAL_TOOLSET_NAMES)
        if invalid:
            raise ValueError(
                f"Invalid MCP toolset(s): {invalid}. Valid toolsets: {valid_display}."
            )
        active_toolsets = (
            frozenset(LOCAL_TOOLSETS.keys()) if "all" in parsed_ts else frozenset(parsed_ts)
        )

    if exclude_tools is None:
        env_exclude = os.environ.get("GITLYTICS_MCP_EXCLUDE_TOOLS")
        raw_excluded = (
            _parse_csv_or_sequence(env_exclude, param_name="GITLYTICS_MCP_EXCLUDE_TOOLS")
            if env_exclude and env_exclude.strip()
            else []
        )
    else:
        raw_excluded = _parse_csv_or_sequence(exclude_tools, param_name="exclude_tools")

    excluded = frozenset(resolve_local_tool_name(name.lower()) for name in raw_excluded)
    toolset_tools = {
        tool_name
        for ts_name in active_toolsets
        for tool_name in LOCAL_TOOLSETS[ts_name]
    }
    enabled = frozenset(toolset_tools - excluded)
    return enabled, active_toolsets, excluded


class LocalMcpServer:
    """In-process JSON-RPC 2.0 dispatcher for local stdio `gitlytics mcp`."""

    def __init__(
        self,
        data_dir: str = "./data",
        api_base: str = "https://api.gitlytics.dev",
        *,
        readonly: bool = False,
        lockdown: bool = False,
        allowed_root: Optional[str | Path] = None,
        toolsets: Optional[str | Sequence[str]] = None,
        exclude_tools: Optional[str | Sequence[str]] = None,
    ):
        self.data_dir = Path(data_dir).expanduser().resolve()
        cleaned_base = (api_base or "https://api.gitlytics.dev").strip().rstrip("/")
        if not cleaned_base.startswith(("https://", "http://")):
            raise ValueError("api_base must start with https:// or http://")
        self.api_base = cleaned_base
        self.readonly = bool(readonly)
        self.lockdown = bool(lockdown)
        self._explicit_allowed_root: Optional[Path] = (
            Path(allowed_root).expanduser().resolve() if allowed_root is not None else None
        )
        self.enabled_tools, self.active_toolsets, self.excluded_tools = (
            resolve_local_enabled_tools(
                toolsets=toolsets,
                exclude_tools=exclude_tools,
            )
        )

    def _listed_tools(self) -> list[dict[str, Any]]:
        return sorted(
            (tool for tool in LOCAL_TOOL_DEFINITIONS if tool["name"] in self.enabled_tools),
            key=lambda tool: str(tool["name"]),
        )

    def _get_allowed_root(self) -> Path:
        if self._explicit_allowed_root is not None:
            return self._explicit_allowed_root
        analyze_root_raw = (os.environ.get("GITLYTICS_ANALYZE_ROOT") or "").strip()
        if analyze_root_raw:
            return Path(analyze_root_raw).expanduser().resolve()
        return Path(os.getcwd()).resolve()

    def _finalize_result(
        self,
        payload: Any,
        *,
        text_override: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.lockdown:
            payload = _apply_lockdown(payload)
            # Re-serialize from the scrubbed payload so text_override never bypasses lockdown.
            text_override = None
        return _tool_result(payload, is_error=False, text_override=text_override)

    def _list_vault_files(self) -> list[dict[str, Any]]:
        return list_vault_files(self.data_dir)

    def _query_csv_vault(
        self,
        repo_name: Optional[str] = None,
        days: int = 90,
        granularity: str = "daily",
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> dict[str, Any]:
        return query_csv_vault(
            self.data_dir,
            repo_name=repo_name,
            days=days,
            granularity=granularity,
            limit=limit,
            cursor=cursor,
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
        parsed_uri = urlsplit(uri)
        base_uri = f"{parsed_uri.scheme}://{parsed_uri.netloc}{parsed_uri.path}"
        query_params = parse_qs(parsed_uri.query, keep_blank_values=False)
        rel_path = (query_params.get("path") or ["."])[0]

        data: Optional[dict[str, Any]] = None
        if base_uri == "gitlytics://local/vault-summary" and not parsed_uri.query:
            data = self._query_csv_vault(days=90, granularity="summary")
        elif base_uri == "gitlytics://local/files" and not parsed_uri.query:
            data = {
                "data_dir": str(self.data_dir),
                "files": self._list_vault_files(),
                "meta": {"source": "local_csv_vault", "truncated": False},
            }
        elif base_uri == "gitlytics://local/policy":
            data = read_local_policy_resource(
                rel_path,
                allowed_root=self._get_allowed_root(),
            )
        elif base_uri == "gitlytics://local/agent-readiness":
            data = read_local_agent_readiness_resource(
                rel_path,
                allowed_root=self._get_allowed_root(),
            )
        elif base_uri == "gitlytics://local/codeowners":
            data = read_local_codeowners_resource(
                rel_path,
                allowed_root=self._get_allowed_root(),
            )
        else:
            return None

        if self.lockdown:
            data = _apply_lockdown(data)

        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, separators=(",", ":"), default=str),
                }
            ],
            "_meta": {"cacheable": True, "ttlSeconds": 60},
        }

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
                f"Call local_widget_embed once with defaults={{owner: '{owner}', repo: '{repo}', theme: '{theme}', variant: 'clay'}}, "
                "layout='inline_markdown', and items for live_badge (views, clones, stars) plus stack tech_badges."
            )
            return {
                "description": LOCAL_PROMPT_DEFINITIONS[1]["description"],
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name in ("pre_commit_guard", "prepare_commit"):
            repo_path = _validate_prompt_path(args.get("path"))
            raw_staged = args.get("staged", True)
            if isinstance(raw_staged, bool):
                use_staged = raw_staged
            elif isinstance(raw_staged, str) and raw_staged.strip().lower() in (
                "true",
                "false",
                "1",
                "0",
                "yes",
                "no",
            ):
                use_staged = raw_staged.strip().lower() not in ("false", "0", "no")
            else:
                raise ValueError("Prompt argument 'staged' must be a boolean or 'true'/'false'.")
            text = (
                f"Run a pre-commit behavioral risk guard on '{repo_path}'.\n"
                f"1. Call local_gate_check(path='{repo_path}', staged={use_staged}) to inspect risk level, "
                "matched .gitlytics.yml rules, missing co-change partners, and new import cycles.\n"
                "2. Read gitlytics://local/policy and gitlytics://local/codeowners if rules or owners are flagged.\n"
                "3. Report blocking issues, missing coupled files, and suggested reviewers before committing."
            )
            return {
                "description": LOCAL_PROMPT_DEFINITIONS[2]["description"],
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name in ("release_readiness_audit", "prepare_release"):
            repo_path = _validate_prompt_path(args.get("path"))
            since_tag = _validate_prompt_since_tag(args.get("since_tag"))
            tag_arg = f", since_tag='{since_tag}'" if since_tag else ""
            text = (
                f"Run an offline pre-release readiness audit on '{repo_path}'.\n"
                f"1. Call local_release_check(path='{repo_path}'{tag_arg}) to check exported symbol breaking "
                "changes, hotspot overlap, and the readiness verdict.\n"
                f"2. Call local_repo_audit(path='{repo_path}', days=90) to inspect agent readiness, "
                "CODEOWNERS drift, god modules, package cycles, and AI durability.\n"
                "3. Summarize release blockers, breaking changes, and recommended pre-tag actions."
            )
            return {
                "description": LOCAL_PROMPT_DEFINITIONS[3]["description"],
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "understand_repository":
            repo_path = _validate_prompt_path(args.get("path"))
            text = (
                f"Understand the local repository at '{repo_path}' offline.\n"
                f"1. Call local_repo_analyze(path='{repo_path}', action='context') to inspect structure, hotspots, and warnings.\n"
                f"2. Call local_repo_analyze(path='{repo_path}', action='ownership') to map key owners and bus factor.\n"
                "3. Summarize architecture hotspots and safe entry points."
            )
            return {
                "description": "Gather offline architecture, hotspots, ownership, and context for a local Git repository.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "explain_changes":
            repo_path = _validate_prompt_path(args.get("path"))
            text = (
                f"Explain current changes and risk in '{repo_path}' offline.\n"
                f"1. Call local_repo_analyze(path='{repo_path}', action='context', staged=True) to gather context, blockers, and reasons.\n"
                "2. Summarize changed files, coupling partners, and risk factors."
            )
            return {
                "description": "Build an offline context packet explaining changed files, coupling, and risk reasons.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "recommend_tests":
            repo_path = _validate_prompt_path(args.get("path"))
            text = (
                f"Recommend impacted tests for '{repo_path}' without executing them.\n"
                f"1. Call local_test_impact(path='{repo_path}', staged=True) to map changed files to impacted tests.\n"
                "2. Present suggested test commands and any test-deletion guard warnings."
            )
            return {
                "description": "Map changed or staged files to impacted tests and suggested commands without executing them.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "investigate_hotspot":
            repo_path = _validate_prompt_path(args.get("path"))
            text = (
                f"Investigate code hotspots in '{repo_path}' offline.\n"
                f"1. Call local_repo_analyze(path='{repo_path}', days=90) to inspect high-churn hotspots and temporal coupling.\n"
                f"2. Call local_repo_analyze(path='{repo_path}', action='ownership') to check ownership concentration.\n"
                "3. Summarize top hotspots and actionable stabilization steps."
            )
            return {
                "description": "Inspect high-churn hotspots, temporal coupling, and file ownership offline.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        return None

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        progress_token: Optional[str | int] = None,
        notify: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            err = LocalMcpToolError(
                "Tool arguments must be a JSON object.",
                code="invalid_arguments",
            )
            return _tool_result(err.to_payload(), is_error=True)

        canonical_name = resolve_local_tool_name(name)
        allowed = LOCAL_TOOL_ALLOWED_ARGS.get(canonical_name)
        if allowed is None:
            search_pool = sorted(self.enabled_tools)
            matches = difflib.get_close_matches(name, search_pool, n=1, cutoff=0.6) if search_pool else []
            suggestion = f"Did you mean '{matches[0]}'?" if matches else None
            err = LocalMcpToolError(
                f"Unknown tool: {name}",
                code="unknown_tool",
                suggestion=suggestion,
            )
            return _tool_result(err.to_payload(), is_error=True)

        # Enforce --readonly and toolset/exclude policies BEFORE argument inspection,
        # disk access, or network calls so disabled tools cannot be probed or bypassed.
        if self.readonly and _is_mutating_tool(canonical_name):
            err = LocalMcpToolError(
                f"Tool '{canonical_name}' is blocked in --readonly mode.",
                code="readonly_blocked",
                suggestion="Restart `gitlytics mcp` without `--readonly` to allow mutating operations.",
            )
            return _tool_result(err.to_payload(), is_error=True)

        if canonical_name not in self.enabled_tools:
            if canonical_name in self.excluded_tools:
                reason = f"Tool '{canonical_name}' is disabled by --exclude-tools."
                suggestion = (
                    f"Remove '{canonical_name}' from --exclude-tools / GITLYTICS_MCP_EXCLUDE_TOOLS to enable it."
                )
            else:
                active_str = ", ".join(sorted(self.active_toolsets))
                reason = (
                    f"Tool '{canonical_name}' is disabled under active toolsets ({active_str})."
                )
                suggestion = "Include its toolset via --toolsets (vault, git, widgets, or all)."
            err = LocalMcpToolError(reason, code="tool_disabled", suggestion=suggestion)
            return _tool_result(err.to_payload(), is_error=True)

        unknown = sorted(set(arguments.keys()) - allowed)
        if unknown:
            err = _build_unknown_args_error(name, unknown, allowed)
            return _tool_result(err.to_payload(), is_error=True)

        # Enforce required arguments and strict JSON Schema types before tool execution.
        tool_def = LOCAL_TOOL_BY_NAME.get(canonical_name)
        if tool_def is not None:
            try:
                _validate_tool_arguments(name, tool_def["inputSchema"], arguments)
            except LocalMcpToolError as exc:
                return _tool_result(exc.to_payload(), is_error=True)

        # Route any incidental prints inside SDK calls to stderr so stdout stays pure JSON-RPC.
        _emit_progress(notify, progress_token, 10, f"Running {canonical_name}")
        with contextlib.redirect_stdout(sys.stderr):
            try:
                result: Optional[dict[str, Any]] = None
                if canonical_name == "local_vault_summary":
                    vault_action = str(arguments.get("action") or "summary").strip().lower()
                    if vault_action == "vault_status":
                        result = self._finalize_result(local_vault_status(self.data_dir))
                    else:
                        summary_data = self._query_csv_vault(
                            days=arguments.get("days", 90),
                            granularity="summary",
                        )
                        summary_data["files"] = self._list_vault_files()
                        result = self._finalize_result(summary_data)
                elif canonical_name == "local_query_csv_vault":
                    result = self._finalize_result(
                        self._query_csv_vault(
                            repo_name=arguments.get("repo_name"),
                            days=arguments.get("days", 90),
                            granularity=arguments.get("granularity", "daily"),
                            limit=arguments.get("limit"),
                            cursor=arguments.get("cursor"),
                        )
                    )
                elif canonical_name == "local_fetch_traffic":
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
                    result = self._finalize_result(payload)
                elif canonical_name == "local_sync_archive":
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
                    result = self._finalize_result(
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
                elif canonical_name == "local_star_history":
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
                    result = self._finalize_result(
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
                elif canonical_name == "local_repo_analyze":
                    result = self._finalize_result(
                        local_analyze_repo(
                            path=arguments.get("path") or ".",
                            days=int(arguments.get("days", 90)),
                            files=arguments.get("files"),
                            staged=bool(arguments.get("staged", False)),
                            bucket_filter=str(arguments.get("bucket_filter") or "source_code"),
                            profile_mode=str(arguments.get("profile_mode") or "auto"),
                            response_format=str(arguments.get("response_format") or "concise"),
                            action=str(arguments.get("action") or "analyze"),
                            base_ref=arguments.get("base_ref"),
                            head_ref=str(arguments.get("head_ref") or "HEAD"),
                            budget=arguments.get("budget"),
                            fields=arguments.get("fields"),
                            roots=arguments.get("roots"),
                            allowed_root=self._get_allowed_root(),
                        )
                    )
                elif canonical_name == "local_gate_check":
                    result = self._finalize_result(
                        local_gate_check(
                            path=arguments.get("path") or ".",
                            base_ref=arguments.get("base_ref"),
                            head_ref=arguments.get("head_ref"),
                            files=arguments.get("files"),
                            staged=bool(arguments.get("staged", False)),
                            mode=arguments.get("mode"),
                            allowed_root=self._get_allowed_root(),
                        )
                    )
                elif canonical_name == "local_release_check":
                    result = self._finalize_result(
                        local_release_check(
                            path=arguments.get("path") or ".",
                            since_tag=arguments.get("since_tag"),
                            base=arguments.get("base"),
                            head=arguments.get("head") or "HEAD",
                            expected_head_sha=arguments.get("expected_head_sha"),
                            expected_base_sha=arguments.get("expected_base_sha"),
                            current_version=arguments.get("current_version"),
                            suggest_version=bool(arguments.get("suggest_version", False)),
                            channel=arguments.get("channel"),
                            changelog_template=arguments.get("changelog_template"),
                            exclusions=arguments.get("exclusions"),
                            allowed_root=self._get_allowed_root(),
                        )
                    )
                elif canonical_name == "local_repo_audit":
                    result = self._finalize_result(
                        local_repo_audit(
                            path=arguments.get("path") or ".",
                            days=int(arguments.get("days", 90)),
                            include_mermaid=bool(arguments.get("include_mermaid", False)),
                            allowed_root=self._get_allowed_root(),
                        )
                    )
                elif canonical_name == "local_test_impact":
                    result = self._finalize_result(
                        local_test_impact(
                            path=arguments.get("path") or ".",
                            files=arguments.get("files"),
                            staged=bool(arguments.get("staged", False)),
                            days=int(arguments.get("days", 90)),
                            max_tests=int(arguments.get("max_tests", 50)),
                            allowed_root=self._get_allowed_root(),
                        )
                    )
                elif canonical_name == "local_widget_embed":
                    # Mode-pin legacy aliases so single/batch callers keep strict contracts.
                    if name == "local_build_widget_embed":
                        batch_only = sorted(LOCAL_WIDGET_BATCH_ONLY_KEYS & set(arguments.keys()))
                        if batch_only:
                            raise LocalMcpToolError(
                                f"Unsupported batch parameter(s) {batch_only} for {name}.",
                                code="invalid_arguments",
                                suggestion="Use 'local_widget_embed' (with 'items') for batch embeds.",
                            )
                        if not arguments.get("kind"):
                            raise LocalMcpToolError(
                                f"Missing required argument 'kind' for {name}.",
                                code="invalid_arguments",
                                suggestion=f"Provide required parameter 'kind' when calling {name}.",
                            )
                        result = self._finalize_result(self._build_widget_embed(**arguments))
                    elif name == "local_build_widget_batch":
                        single_only = sorted(LOCAL_WIDGET_SINGLE_ONLY_KEYS & set(arguments.keys()))
                        if single_only:
                            raise LocalMcpToolError(
                                f"Unsupported single-widget parameter(s) {single_only} for {name}.",
                                code="invalid_arguments",
                                suggestion="Place shared widget options inside 'defaults' or each entry of 'items'.",
                            )
                        if "items" not in arguments or arguments["items"] is None:
                            raise LocalMcpToolError(
                                f"Missing required argument 'items' for {name}.",
                                code="invalid_arguments",
                                suggestion=f"Provide required parameter 'items' (1 to 30 widget specs) when calling {name}.",
                            )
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
                        result = self._finalize_result(batch_res, text_override=text_override)
                    elif "items" in arguments:
                        single_only = sorted(LOCAL_WIDGET_SINGLE_ONLY_KEYS & set(arguments.keys()))
                        if single_only:
                            raise LocalMcpToolError(
                                f"Cannot mix batch 'items' with single-widget parameter(s): {single_only}.",
                                code="invalid_arguments",
                                suggestion="Place shared widget options inside 'defaults' or each entry of 'items'.",
                            )
                        batch_res = self._build_widget_batch(**arguments)
                        text_override = None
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
                        result = self._finalize_result(batch_res, text_override=text_override)
                    else:
                        batch_only = sorted(LOCAL_WIDGET_BATCH_ONLY_KEYS & set(arguments.keys()))
                        if batch_only:
                            raise LocalMcpToolError(
                                f"Batch parameter(s) {batch_only} require 'items' for {name}.",
                                code="invalid_arguments",
                                suggestion="Provide 'items' (1 to 30 widget specs) when using batch options.",
                            )
                        if not arguments.get("kind"):
                            raise LocalMcpToolError(
                                f"Missing required argument 'kind' or 'items' for {name}.",
                                code="invalid_arguments",
                                suggestion="Pass 'kind' for a single widget or 'items' for a batch of 1 to 30 widgets.",
                            )
                        result = self._finalize_result(self._build_widget_embed(**arguments))

                if result is not None:
                    _emit_progress(notify, progress_token, 100, f"Completed {canonical_name}")
                    return result
            except LocalMcpToolError as exc:
                return _tool_result(exc.to_payload(), is_error=True)
            except ValueError as exc:
                msg = str(exc)
                code = (
                    "path_outside_workspace"
                    if "outside the allowed local workspace" in msg.lower()
                    else "invalid_input"
                )
                wrapped = LocalMcpToolError(msg, code=code)
                return _tool_result(wrapped.to_payload(), is_error=True)
            except Exception as exc:
                wrapped = LocalMcpToolError(str(exc), code="tool_execution_error")
                return _tool_result(wrapped.to_payload(), is_error=True)

        err = LocalMcpToolError(f"Unknown tool: {name}", code="unknown_tool")
        return _tool_result(err.to_payload(), is_error=True)

    def handle_message(
        self,
        msg: Any,
        *,
        notify: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> Optional[dict[str, Any]]:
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
                        "or local_query_csv_vault, run offline pure-Git intelligence with local_repo_analyze, "
                        "local_gate_check, local_release_check, local_repo_audit, and local_test_impact, "
                        "and generate single or batch README widgets in 1 call via local_widget_embed."
                    ),
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._listed_tools()}}
        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            raw_args = params.get("arguments")
            tool_args = {} if raw_args is None else raw_args
            canonical_tool = resolve_local_tool_name(tool_name)
            if canonical_tool not in LOCAL_TOOL_BY_NAME:
                search_pool = sorted(self.enabled_tools)
                matches = difflib.get_close_matches(tool_name, search_pool, n=1, cutoff=0.6) if search_pool else []
                if matches:
                    suggestion = f"Did you mean '{matches[0]}'?"
                    err_obj: dict[str, Any] = {
                        "code": -32602,
                        "message": f"Unknown tool: {tool_name} ({suggestion})",
                        "data": {
                            "code": "unknown_tool",
                            "error_code": "unknown_tool",
                            "suggestion": suggestion,
                        },
                    }
                else:
                    err_obj = {"code": -32602, "message": f"Unknown tool: {tool_name}"}
                return {"jsonrpc": "2.0", "id": req_id, "error": err_obj}
            meta = params.get("_meta")
            raw_token = meta.get("progressToken") if isinstance(meta, dict) else None
            valid_token = raw_token if _is_valid_progress_token(raw_token) else None
            result = self.call_tool(
                tool_name,
                tool_args,
                progress_token=valid_token,
                notify=notify,
            )
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": LOCAL_RESOURCE_DEFINITIONS}}
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            try:
                res = self._read_resource(uri)
            except LocalMcpToolError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32602,
                        "message": exc.message,
                        "data": exc.to_payload(),
                    },
                }
            except ValueError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(exc)},
                }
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
    readonly: bool = False,
    lockdown: bool = False,
    allowed_root: Optional[str | Path] = None,
    toolsets: Optional[str | Sequence[str]] = None,
    exclude_tools: Optional[str | Sequence[str]] = None,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
) -> None:
    """Run the local Gitlytics MCP server over newline-delimited JSON-RPC stdio."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    server = LocalMcpServer(
        data_dir=data_dir,
        api_base=api_base,
        readonly=readonly,
        lockdown=lockdown,
        allowed_root=allowed_root,
        toolsets=toolsets,
        exclude_tools=exclude_tools,
    )

    def _send_notification(frame: dict[str, Any]) -> None:
        out_stream.write(json.dumps(frame, default=str) + "\n")
        out_stream.flush()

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
                r = server.handle_message(item, notify=_send_notification)
                if r is not None:
                    responses.append(r)
            if responses:
                out_stream.write(json.dumps(responses, default=str) + "\n")
                out_stream.flush()
            continue

        response = server.handle_message(msg, notify=_send_notification)
        if response is not None:
            out_stream.write(json.dumps(response, default=str) + "\n")
            out_stream.flush()


__all__ = [
    "DEFAULT_PROTOCOL_VERSION",
    "LOCAL_LEGACY_TOOL_ALIASES",
    "LOCAL_PROMPT_DEFINITIONS",
    "LOCAL_RESOURCE_DEFINITIONS",
    "LOCAL_TOOLSETS",
    "LOCAL_TOOL_ALLOWED_ARGS",
    "LOCAL_TOOL_BY_NAME",
    "LOCAL_TOOL_DEFINITIONS",
    "LOCKDOWN_REDACTED_MARKER",
    "LocalMcpToolError",
    "MAX_LOCAL_WIDGET_BATCH_SIZE",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "VALID_LOCAL_TOOLSET_NAMES",
    "LocalMcpServer",
    "_aggregate_weekly_rows",
    "_csv_archive_may_overlap_cutoff",
    "_read_vault_csv_cached",
    "_resolve_dep",
    "_validate_color",
    "_validate_href",
    "_validate_safe_text",
    "resolve_local_enabled_tools",
    "resolve_local_tool_name",
    "run_stdio_server",
]
