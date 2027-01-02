# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Tool, resource, and prompt schemas for the local stdio MCP server."""

from __future__ import annotations

from typing import Any, Optional

MAX_LOCAL_WIDGET_BATCH_SIZE = 30
MAX_VAULT_PAGE_LIMIT = 500


class LocalMcpToolError(Exception):
    """Structured error raised by local MCP tools with machine-readable code and optional hint."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        suggestion: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.suggestion = suggestion

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.message,
            "message": self.message,
            "code": self.code,
            "error_code": self.code,
        }
        if self.suggestion:
            payload["suggestion"] = self.suggestion
        return payload

VALID_WIDGET_KINDS = frozenset(
    {
        "card",
        "tech_badge",
        "static_badge",
        "live_badge",
        "pypi_badge",
        "npm_badge",
        "skills_badge",
        "logo",
        "chart",
        "star_history",
    }
)
VALID_GRANULARITIES = ("daily", "weekly", "summary")
VALID_OUTPUT_FORMATS = frozenset({"all", "markdown", "html", "picture", "url"})
VALID_BATCH_LAYOUTS = frozenset({"none", "inline_markdown", "centered_html"})
VALID_BATCH_ERROR_MODES = frozenset({"partial", "fail_fast"})
VALID_BUCKET_FILTERS = ("source_code", "tests", "docs", "config_manifest", "all")
VALID_PROFILE_MODES = ("auto", "solo_oss", "team")
VALID_RESPONSE_PROFILES = ("minimal", "concise", "detailed", "evidence", "custom")
VALID_RESPONSE_FORMATS = VALID_RESPONSE_PROFILES
VALID_LOCAL_ANALYZE_ACTIONS = ("analyze", "context", "ownership", "compare", "workspace_summary")
VALID_LOCAL_VAULT_ACTIONS = ("summary", "vault_status")

_MANDATORY_PRIORITY_KEYS: tuple[str, ...] = (
    "decision",
    "blockers",
    "would_block",
    "risk_level",
    "verdict",
    "status",
    "error",
    "code",
)
_SECONDARY_PRIORITY_KEYS: tuple[str, ...] = (
    "omissions",
    "sources",
    "coverage",
    "next_cursor",
    "revision",
    "head_sha",
    "repo_name",
    "branch",
    "warnings",
    "reasons",
    "suggested_test_commands",
    "meta",
)


def format_result(
    payload: dict[str, Any],
    *,
    profile: str = "concise",
    budget: int | None = None,
    fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Shape a local MCP tool payload by profile/budget while preserving mandatory blockers."""
    import copy
    import json

    clean_profile = str(profile or "concise").strip().lower()
    if clean_profile not in VALID_RESPONSE_PROFILES:
        raise LocalMcpToolError(
            f"Unsupported response profile: {profile!r}.",
            code="invalid_arguments",
            suggestion=f"Use one of: {', '.join(VALID_RESPONSE_PROFILES)}.",
        )

    data = copy.deepcopy(dict(payload or {}))
    mandatory_present = {k: data[k] for k in _MANDATORY_PRIORITY_KEYS if k in data}
    secondary_present = {k: data[k] for k in _SECONDARY_PRIORITY_KEYS if k in data}

    if clean_profile == "minimal":
        out: dict[str, Any] = {**mandatory_present}
        for key in ("omissions", "sources", "coverage", "next_cursor", "revision", "meta"):
            if key in secondary_present:
                out[key] = secondary_present[key]
    elif clean_profile == "custom":
        out = {**mandatory_present}
        for field_name in fields or ():
            if field_name in data:
                out[field_name] = data[field_name]
        if "meta" in data and "meta" not in out:
            out["meta"] = data["meta"]
    elif clean_profile == "evidence":
        out = {**mandatory_present, **secondary_present}
        for key in ("findings", "matched_rules", "breaking_symbols", "impacted_tests", "evidence", "files"):
            if key in data:
                out[key] = data[key]
    else:
        # concise and detailed preserve all fields unless budget trims supporting rows.
        out = data

    meta = dict(out.get("meta") or {}) if isinstance(out.get("meta"), dict) else {}
    meta["response_format"] = clean_profile
    out["meta"] = meta

    if budget is not None:
        safe_budget = int(budget)
        if safe_budget <= 0:
            raise LocalMcpToolError(
                "Response budget must be a positive integer.",
                code="response_budget_exceeded",
            )
        mandatory_size = len(json.dumps(mandatory_present, separators=(",", ":"), default=str))
        if mandatory_present and mandatory_size > safe_budget:
            raise LocalMcpToolError(
                f"Mandatory blockers/decisions ({mandatory_size} chars) exceed response budget ({safe_budget} chars).",
                code="response_budget_exceeded",
                suggestion="Increase budget so mandatory blockers and decisions can fit.",
            )

        current_size = len(json.dumps(out, separators=(",", ":"), default=str))
        if current_size > safe_budget:
            protected = set(_MANDATORY_PRIORITY_KEYS) | {"meta", "omissions"}
            removable = [k for k in list(out.keys()) if k not in protected and k not in _SECONDARY_PRIORITY_KEYS]
            removable += [k for k in list(out.keys()) if k in _SECONDARY_PRIORITY_KEYS and k not in protected]
            omissions = list(out.get("omissions") or []) if isinstance(out.get("omissions"), list) else []
            trimmed_count = 0
            for key in removable:
                if current_size <= safe_budget:
                    break
                out.pop(key, None)
                omissions.append(f"budget_trimmed:{key}")
                trimmed_count += 1
                out["omissions"] = omissions
                out["meta"] = {**meta, "truncated": True}
                current_size = len(json.dumps(out, separators=(",", ":"), default=str))
            if current_size > safe_budget and trimmed_count > 0:
                compact_omissions = [f"budget_trimmed_count:{trimmed_count}"]
                out["omissions"] = compact_omissions
                current_size = len(json.dumps(out, separators=(",", ":"), default=str))
            if current_size > safe_budget:
                raise LocalMcpToolError(
                    f"Mandatory response content ({current_size} chars) exceeds response budget ({safe_budget} chars).",
                    code="response_budget_exceeded",
                )

    return out

LOCAL_BATCH_DEFAULT_KEYS = frozenset(
    {
        "username",
        "owner",
        "repo",
        "theme",
        "dark_theme",
        "light_theme",
        "variant",
        "shape",
        "style",
        "color",
        "label_color",
        "value_color",
        "hide_border",
    }
)
LOCAL_EMBED_PARAM_KEYS = frozenset(
    {
        "kind",
        "username",
        "card_type",
        "owner",
        "repo",
        "metric",
        "package_name",
        "skills_path",
        "slug",
        "label",
        "message",
        "value",
        "theme",
        "dark_theme",
        "light_theme",
        "variant",
        "shape",
        "style",
        "color",
        "label_color",
        "value_color",
        "hide_border",
        "alt_text",
        "href",
        "format",
    }
)
LOCAL_WIDGET_BATCH_ONLY_KEYS = frozenset(
    {"items", "defaults", "layout", "on_error", "include_items"}
)
LOCAL_WIDGET_SINGLE_ONLY_KEYS = LOCAL_EMBED_PARAM_KEYS - {"format"}

LOCAL_TOOLSETS: dict[str, tuple[str, ...]] = {
    "vault": (
        "local_vault_summary",
        "local_query_csv_vault",
        "local_fetch_traffic",
        "local_sync_archive",
        "local_star_history",
    ),
    "git": (
        "local_repo_analyze",
        "local_gate_check",
        "local_release_check",
        "local_repo_audit",
        "local_test_impact",
    ),
    "widgets": ("local_widget_embed",),
}
VALID_LOCAL_TOOLSET_NAMES = frozenset({"all", *LOCAL_TOOLSETS.keys()})

# Silent backward-compatible legacy aliases resolved before policy and schema checks.
LOCAL_LEGACY_TOOL_ALIASES: dict[str, str] = {
    "local_build_widget_embed": "local_widget_embed",
    "local_build_widget_batch": "local_widget_embed",
    "analyze_local_repo": "local_repo_analyze",
    "local_analyze_repo": "local_repo_analyze",
}


def resolve_local_tool_name(name: str) -> str:
    """Resolve a legacy local MCP tool alias to its canonical local_* tool name."""
    return LOCAL_LEGACY_TOOL_ALIASES.get(name, name)

_LOCAL_WIDGET_KINDS_ENUM = sorted(VALID_WIDGET_KINDS)

_META_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "source": {"type": "string"},
        "window_days": {"type": "integer"},
        "response_format": {"type": "string"},
        "truncated": {"type": "boolean"},
    },
    "additionalProperties": True,
}

_LOCAL_WIDGET_EMBED_PROPERTIES: dict[str, Any] = {
    "kind": {"type": "string", "enum": _LOCAL_WIDGET_KINDS_ENUM},
    "username": {"type": "string"},
    "card_type": {"type": "string"},
    "owner": {"type": "string"},
    "repo": {"type": "string"},
    "metric": {"type": "string", "enum": ["views", "clones", "stars"]},
    "package_name": {"type": "string"},
    "skills_path": {"type": "string"},
    "slug": {"type": "string"},
    "label": {"type": "string"},
    "message": {"type": "string"},
    "value": {"type": "string"},
    "theme": {"type": "string"},
    "dark_theme": {"type": "string"},
    "light_theme": {"type": "string"},
    "variant": {"type": "string"},
    "shape": {"type": "string"},
    "style": {"type": "string", "enum": ["icon", "icon_label", "icon_label_value"]},
    "color": {"type": "string"},
    "label_color": {"type": "string"},
    "value_color": {"type": "string"},
    "hide_border": {"type": "boolean"},
    "alt_text": {"type": "string"},
    "href": {"type": "string"},
    "format": {"type": "string", "enum": ["all", "markdown", "html", "picture", "url"]},
}

_LOCAL_WIDGET_EMBED_MERGED_PROPERTIES: dict[str, Any] = {
    **_LOCAL_WIDGET_EMBED_PROPERTIES,
    "defaults": {"type": "object", "additionalProperties": True},
    "items": {
        "type": "array",
        "minItems": 1,
        "maxItems": MAX_LOCAL_WIDGET_BATCH_SIZE,
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "kind": {"type": "string", "enum": _LOCAL_WIDGET_KINDS_ENUM},
            },
            "required": ["kind"],
            "additionalProperties": True,
        },
    },
    "layout": {
        "type": "string",
        "enum": ["none", "inline_markdown", "centered_html"],
        "default": "none",
    },
    "on_error": {
        "type": "string",
        "enum": ["partial", "fail_fast"],
        "default": "partial",
    },
    "include_items": {"type": "boolean", "default": True},
}

LOCAL_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "local_vault_summary",
        "title": "Summarize Local CSV Traffic Vault",
        "description": (
            "Return a compact per-repository overview, date coverage, and file inventory "
            "for all traffic_*.csv archives inside data_dir (100% offline, zero raw row dump)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90},
                "action": {
                    "type": "string",
                    "enum": list(VALID_LOCAL_VAULT_ACTIONS),
                    "default": "summary",
                    "description": "Vault inspection action ('summary' or 'vault_status').",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "data_dir": {"type": "string"},
                "files_read": {"type": "integer"},
                "files_skipped": {"type": "integer"},
                "row_count": {"type": "integer"},
                "granularity": {"type": "string"},
                "repositories": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "object", "additionalProperties": True},
                "by_repo": {"type": "array", "items": {"type": "object"}},
                "files": {"type": "array", "items": {"type": "object"}},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_query_csv_vault",
        "title": "Query Local CSV Traffic Vault",
        "description": (
            "Read historical GitHub traffic metrics from local traffic_*.csv archive files "
            "inside data_dir. Works 100% offline with no GitHub token. Use granularity='weekly' "
            "or 'summary' for long windows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Optional 'owner/repo' filter."},
                "days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90},
                "granularity": {
                    "type": "string",
                    "enum": ["daily", "weekly", "summary"],
                    "default": "daily",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_VAULT_PAGE_LIMIT,
                    "description": "Optional page size (1 to 500 rows/buckets per page).",
                },
                "cursor": {
                    "type": "string",
                    "description": "Opaque pagination cursor returned by a previous call's next_cursor.",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "data_dir": {"type": "string"},
                "files_read": {"type": "integer"},
                "files_skipped": {"type": "integer"},
                "row_count": {"type": "integer"},
                "granularity": {"type": "string"},
                "repositories": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "object", "additionalProperties": True},
                "by_repo": {"type": "array", "items": {"type": "object"}},
                "rows": {"type": "array", "items": {"type": "object"}},
                "weekly": {"type": "array", "items": {"type": "object"}},
                "next_cursor": {"type": ["string", "null"]},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_fetch_traffic",
        "title": "Fetch Live 14-Day Traffic via Local SDK",
        "description": (
            "Fetch live 14-day GitHub traffic using GITLYTICS_TOKEN or GITHUB_TOKEN "
            "from the local environment."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Optional 'owner/repo' target."},
                "metrics": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional subset of metric names.",
                },
                "include_private": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repositories": {"type": "array", "items": {"type": "object"}},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "local_sync_archive",
        "title": "Sync Traffic Snapshot into Local CSV Vault",
        "description": (
            "Snapshot live 14-day GitHub traffic and merge into local traffic_*.csv archives "
            "using GITLYTICS_TOKEN or GITHUB_TOKEN from the local environment."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string"},
                "output_mode": {"type": "string", "enum": ["monthly", "yearly"], "default": "monthly"},
                "public_only": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "synced_rows": {"type": "integer"},
                "data_dir": {"type": "string"},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["synced_rows", "data_dir"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "local_star_history",
        "title": "Fetch Star History via Local SDK",
        "description": "Fetch cumulative star trajectory and next milestone projection for a GitHub repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "owner": {"type": "string"},
                "repo": {"type": "string"},
            },
            "required": ["owner", "repo"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "current_stars": {"type": "integer"},
                "next_milestone": {"type": "integer"},
                "stars_to_next_milestone": {"type": "integer"},
                "point_count": {"type": "integer"},
                "points": {"type": "array", "items": {"type": "object"}},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["repo", "current_stars", "next_milestone"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "local_repo_analyze",
        "title": "Analyze Local Git Repository Offline",
        "description": (
            "Run pure-Git local analysis (commit velocity, contributor share, bus factor, "
            "high-churn file hotspots, per-file contributors, recent commit evidence, temporal "
            "coupling, 14-day rework, pre-edit risk gate via files[], and a coding-agent fix "
            "prompt) with zero network or API calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Local Git repository path (default current directory).",
                },
                "days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional target files to evaluate in pre-edit behavioral risk gate mode.",
                },
                "staged": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, include currently staged Git files in risk gate mode.",
                },
                "bucket_filter": {
                    "type": "string",
                    "enum": list(VALID_BUCKET_FILTERS),
                    "default": "source_code",
                    "description": "File bucket filter for hotspots and temporal coupling.",
                },
                "profile_mode": {
                    "type": "string",
                    "enum": list(VALID_PROFILE_MODES),
                    "default": "auto",
                    "description": "Scoring profile override ('auto', 'solo_oss', or 'team').",
                },
                "response_format": {
                    "type": "string",
                    "enum": list(VALID_RESPONSE_FORMATS),
                    "default": "concise",
                    "description": "Response detail profile ('minimal', 'concise', 'detailed', 'evidence', or 'custom').",
                },
                "action": {
                    "type": "string",
                    "enum": list(VALID_LOCAL_ANALYZE_ACTIONS),
                    "default": "analyze",
                    "description": "Offline analysis mode ('analyze', 'context', 'ownership', 'compare', or 'workspace_summary').",
                },
                "base_ref": {
                    "type": "string",
                    "description": "Optional base Git ref for context or compare actions.",
                },
                "head_ref": {
                    "type": "string",
                    "default": "HEAD",
                    "description": "Optional head Git ref for compare action.",
                },
                "budget": {
                    "type": "integer",
                    "minimum": 20,
                    "maximum": 100000,
                    "description": "Optional response/context token budget.",
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional field list when response_format='custom'.",
                },
                "roots": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional explicit repository paths for action='workspace_summary'.",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string"},
                "branch": {"type": "string"},
                "profile_mode": {"type": "string"},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"]},
                "target_files": {"type": "array", "items": {"type": "string"}},
                "file_profiles": {"type": "array", "items": {"type": "object"}},
                "missing_cochange_files": {"type": "array", "items": {"type": "object"}},
                "matched_rules": {"type": "array", "items": {"type": "object"}},
                "suggested_reviewers": {"type": "array", "items": {"type": "object"}},
                "guardrail_checks": {"type": "array", "items": {"type": "string"}},
                "health_score_breakdown": {"type": "object", "additionalProperties": True},
                "hotspots": {"type": "array", "items": {"type": "object"}},
                "findings": {"type": "array", "items": {"type": "object"}},
                "temporal_coupling": {"type": "array", "items": {"type": "object"}},
                "recommendations": {"type": "array", "items": {"type": "object"}},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_widget_embed",
        "title": "Build Gitlytics Widget Embed(s)",
        "description": (
            "Validate and build hosted Gitlytics SVG cards, badges, logos, or charts "
            "(supports dual light/dark <picture> and clickable href). Pass single widget "
            "arguments (kind, username/owner/repo/slug, theme, variant) or items (1 to 30 "
            "widget specs with shared defaults, layout assembly, and partial error recovery)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": _LOCAL_WIDGET_EMBED_MERGED_PROPERTIES,
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "url": {"type": "string"},
                "markdown": {"type": "string"},
                "html": {"type": "string"},
                "dual_theme_picture_html": {"type": ["string", "null"]},
                "href": {"type": "string"},
                "requested": {"type": "integer"},
                "succeeded": {"type": "integer"},
                "failed": {"type": "integer"},
                "format": {"type": "string"},
                "layout": {"type": "string"},
                "errors": {"type": "array", "items": {"type": "object"}},
                "items": {"type": "array", "items": {"type": "object"}},
                "combined_snippet": {"type": "string"},
            },
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_gate_check",
        "title": "Run Local Pure-Git Change Risk Gate",
        "description": (
            "Evaluate pure-Git behavioral risk, .gitlytics.yml policy rules, CODEOWNERS "
            "hotspot coverage, and static import cycles on staged, ref-diff, or explicit files "
            "offline with zero network calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Local Git repository path inside the allowed workspace root.",
                },
                "base_ref": {
                    "type": "string",
                    "description": "Optional base Git ref to diff against.",
                },
                "head_ref": {
                    "type": "string",
                    "description": "Optional head Git ref to inspect (cannot be combined with staged).",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional repository-relative file paths to evaluate.",
                },
                "staged": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, inspect staged index changes against HEAD.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["advisory", "blocking"],
                    "description": "Optional gate mode override ('advisory' or 'blocking').",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string"},
                "branch": {"type": "string"},
                "mode": {"type": "string", "enum": ["advisory", "blocking"]},
                "would_block": {"type": "boolean"},
                "exit_code": {"type": "integer"},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"]},
                "target_files": {"type": "array", "items": {"type": "string"}},
                "matched_rules": {"type": "array", "items": {"type": "object"}},
                "missing_cochange_files": {"type": "array", "items": {"type": "object"}},
                "suggested_reviewers": {"type": "array", "items": {"type": "object"}},
                "guardrail_checks": {"type": "array", "items": {"type": "string"}},
                "new_cycles": {"type": "array", "items": {"type": "array"}},
                "confidence": {"type": "number"},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["repo_name", "mode", "would_block", "risk_level"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_release_check",
        "title": "Run Local Pure-Git Release Readiness Check",
        "description": (
            "Evaluate offline pre-release readiness, exported Python and JS/TS symbol "
            "breaking changes since a tag, hotspot overlap, and readiness verdict with zero "
            "network calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Local Git repository path inside the allowed workspace root.",
                },
                "since_tag": {
                    "type": "string",
                    "description": "Optional base Git tag or ref (auto-detects latest tag if omitted).",
                },
                "base": {
                    "type": "string",
                    "description": "Optional immutable base Git ref (conflicts with since_tag).",
                },
                "head": {
                    "type": "string",
                    "default": "HEAD",
                    "description": "Target Git ref to compare without checkout (defaults to HEAD).",
                },
                "expected_head_sha": {
                    "type": "string",
                    "description": "Expected resolved head commit SHA; marks verdict outdated if moved.",
                },
                "expected_base_sha": {
                    "type": "string",
                    "description": "Expected resolved base commit SHA; marks verdict outdated if moved.",
                },
                "current_version": {
                    "type": "string",
                    "description": "Current version string for SemVer suggestion.",
                },
                "suggest_version": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include deterministic SemVer suggestion in the output.",
                },
                "channel": {
                    "type": "string",
                    "enum": ["alpha", "beta", "rc"],
                    "description": "Optional prerelease channel for version suggestion.",
                },
                "changelog_template": {
                    "type": "string",
                    "enum": ["developer", "end_user", "github", "security", "engineering", "migration"],
                    "description": "Optional redacted release-note template.",
                },
                "exclusions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional substrings excluded from rendered release notes.",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "score": {"type": "integer"},
                "status": {
                    "type": "string",
                    "enum": ["ready", "caution", "hold", "insufficient_evidence", "outdated"],
                },
                "verdict": {
                    "type": "string",
                    "enum": ["ready", "caution", "hold", "insufficient_evidence", "outdated"],
                },
                "summary": {"type": "string"},
                "since_tag": {"type": ["string", "null"]},
                "base_ref": {"type": ["string", "null"]},
                "base_sha": {"type": ["string", "null"]},
                "head_ref": {"type": "string"},
                "head_sha": {"type": "string"},
                "checkout_head_sha": {"type": "string"},
                "expected_head_sha": {"type": "string"},
                "expected_base_sha": {"type": "string"},
                "breaking_symbol_count": {"type": "integer"},
                "breaking_symbols": {"type": "array", "items": {"type": "object"}},
                "commit_count": {"type": "integer"},
                "changed_files_count": {"type": "integer"},
                "touched_hotspots": {"type": "array", "items": {"type": "object"}},
                "checks": {"type": "array", "items": {"type": "object"}},
                "coverage": {"type": "object", "additionalProperties": True},
                "version_suggestion": {"type": "object", "additionalProperties": True},
                "changelog": {"type": "string"},
                "changelog_template": {"type": "string"},
                "outdated": {"type": "boolean"},
                "release_notes_markdown": {"type": "string"},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["score", "verdict", "breaking_symbol_count"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_repo_audit",
        "title": "Run Local Pure-Git Repository Audit",
        "description": (
            "Run a comprehensive offline pure-Git repository audit combining agent readiness, "
            "CODEOWNERS drift, god-module detection, monorepo package graph, and AI durability "
            "scorecard with zero network calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Local Git repository path inside the allowed workspace root.",
                },
                "days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90},
                "include_mermaid": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, include a Mermaid dependency diagram.",
                },
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string"},
                "path": {"type": "string"},
                "branch": {"type": "string"},
                "days": {"type": "integer"},
                "summary": {"type": "object", "additionalProperties": True},
                "agent_readiness": {"type": "object", "additionalProperties": True},
                "codeowners_drift": {"type": "object", "additionalProperties": True},
                "god_modules": {"type": "array", "items": {"type": "object"}},
                "monorepo_package_graph": {"type": "object", "additionalProperties": True},
                "ai_durability": {"type": "object", "additionalProperties": True},
                "import_cycles": {"type": "array", "items": {"type": "array"}},
                "mermaid": {"type": "string"},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["repo_name", "summary", "agent_readiness"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "local_test_impact",
        "title": "Map Changed Files to Impacted Tests",
        "description": (
            "Map changed or staged source files to impacted local tests using direct imports, "
            "temporal co-change, and naming matches, and detect deleted or shrunk test files "
            "offline with zero network calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Local Git repository path inside the allowed workspace root.",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 200,
                    "description": "Optional repository-relative file paths to map to impacted tests.",
                },
                "staged": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, include staged index changes and evaluate staged test deletions.",
                },
                "days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90},
                "max_tests": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string"},
                "target_files": {"type": "array", "items": {"type": "string"}},
                "impacted_tests": {"type": "array", "items": {"type": "object"}},
                "impacted_count": {"type": "integer"},
                "test_deletion_guard": {"type": "object", "additionalProperties": True},
                "suggested_commands": {"type": "array", "items": {"type": "string"}},
                "meta": _META_OUTPUT_SCHEMA,
            },
            "required": ["repo_name", "impacted_tests", "impacted_count", "test_deletion_guard"],
            "additionalProperties": True,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]

LOCAL_TOOL_BY_NAME: dict[str, dict[str, Any]] = {t["name"]: t for t in LOCAL_TOOL_DEFINITIONS}
LOCAL_TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    t["name"]: frozenset(t["inputSchema"].get("properties", {}).keys()) for t in LOCAL_TOOL_DEFINITIONS
}

LOCAL_RESOURCE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "uri": "gitlytics://local/vault-summary",
        "name": "Local CSV Vault Summary",
        "description": "Offline summary of tracked repositories, date coverage, and 90-day traffic totals in data_dir.",
        "mimeType": "application/json",
        "annotations": {"cacheable": True, "maxAgeSeconds": 60},
        "_meta": {"cacheable": True, "ttlSeconds": 60},
    },
    {
        "uri": "gitlytics://local/files",
        "name": "Local CSV Archive Files",
        "description": "List of traffic_*.csv archive files inside data_dir with byte sizes.",
        "mimeType": "application/json",
        "annotations": {"cacheable": True, "maxAgeSeconds": 60},
        "_meta": {"cacheable": True, "ttlSeconds": 60},
    },
    {
        "uri": "gitlytics://local/policy",
        "name": "Local Repository Policy (.gitlytics.yml)",
        "description": "Parsed .gitlytics.yml risk-gate rules, forbidden imports, and code_guard settings for the workspace repo.",
        "mimeType": "application/json",
        "annotations": {"cacheable": True, "maxAgeSeconds": 60},
        "_meta": {"cacheable": True, "ttlSeconds": 60},
    },
    {
        "uri": "gitlytics://local/agent-readiness",
        "name": "Local Agent Readiness Checklist",
        "description": "Deterministic 0-100 AI-agent readiness score, grade, and instruction-file checklist for the workspace repo.",
        "mimeType": "application/json",
        "annotations": {"cacheable": True, "maxAgeSeconds": 60},
        "_meta": {"cacheable": True, "ttlSeconds": 60},
    },
    {
        "uri": "gitlytics://local/codeowners",
        "name": "Local CODEOWNERS Rules",
        "description": "Parsed CODEOWNERS path ownership rules for the workspace repository.",
        "mimeType": "application/json",
        "annotations": {"cacheable": True, "maxAgeSeconds": 60},
        "_meta": {"cacheable": True, "ttlSeconds": 60},
    },
]

LOCAL_PROMPT_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "audit_local_vault",
        "title": "Audit Local CSV Traffic Vault",
        "description": "Inspect archived local CSV traffic trends, repo rankings, and coverage gaps without network access.",
        "arguments": [
            {"name": "days", "description": "Lookback window in days (default 90).", "required": False},
        ],
    },
    {
        "name": "create_badge_row",
        "title": "Create README Badge Row",
        "description": "Generate a cohesive row of Gitlytics badges in a single local_widget_embed call.",
        "arguments": [
            {"name": "owner", "description": "GitHub repository owner.", "required": True},
            {"name": "repo", "description": "GitHub repository name.", "required": True},
            {"name": "theme", "description": "Gitlytics theme ID (default 'gitlytics-dark').", "required": False},
        ],
    },
    {
        "name": "pre_commit_guard",
        "title": "Pre-Commit Behavioral Risk Guard",
        "description": "Run local_gate_check and review repository policy and CODEOWNERS before committing staged changes.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
            {"name": "staged", "description": "Inspect staged changes when 'true' (default 'true').", "required": False},
        ],
    },
    {
        "name": "release_readiness_audit",
        "title": "Pre-Release Readiness Audit",
        "description": "Run local_release_check and local_repo_audit to verify breaking changes, agent readiness, and architecture health before tagging.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
            {"name": "since_tag", "description": "Optional base tag or ref to diff against HEAD.", "required": False},
        ],
    },
    {
        "name": "understand_repository",
        "title": "Understand Repository Offline",
        "description": "Gather offline architecture, hotspots, ownership, and context for a local Git repository.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
        ],
    },
    {
        "name": "prepare_commit",
        "title": "Prepare Commit With Risk Guard",
        "description": "Review staged changes, risk blockers, and impacted tests before committing.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
            {"name": "staged", "description": "Inspect staged changes when 'true' (default 'true').", "required": False},
        ],
    },
    {
        "name": "explain_changes",
        "title": "Explain Local Changes and Risk",
        "description": "Build an offline context packet explaining changed files, coupling, and risk reasons.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
        ],
    },
    {
        "name": "recommend_tests",
        "title": "Recommend Impacted Tests",
        "description": "Map changed or staged files to impacted tests and suggested commands without executing them.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
        ],
    },
    {
        "name": "investigate_hotspot",
        "title": "Investigate Code Hotspot",
        "description": "Inspect high-churn hotspots, temporal coupling, and file ownership offline.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
        ],
    },
    {
        "name": "prepare_release",
        "title": "Prepare Release Readiness Check",
        "description": "Verify breaking symbol changes, hotspot overlap, and release readiness offline before tagging.",
        "arguments": [
            {"name": "path", "description": "Local repository path inside the workspace (default '.').", "required": False},
            {"name": "since_tag", "description": "Optional base tag or ref to diff against HEAD.", "required": False},
        ],
    },
]

__all__ = [
    "LOCAL_BATCH_DEFAULT_KEYS",
    "LOCAL_EMBED_PARAM_KEYS",
    "LOCAL_LEGACY_TOOL_ALIASES",
    "LOCAL_PROMPT_DEFINITIONS",
    "LOCAL_RESOURCE_DEFINITIONS",
    "LOCAL_TOOLSETS",
    "LOCAL_TOOL_ALLOWED_ARGS",
    "LOCAL_TOOL_BY_NAME",
    "LOCAL_TOOL_DEFINITIONS",
    "LOCAL_WIDGET_BATCH_ONLY_KEYS",
    "LOCAL_WIDGET_SINGLE_ONLY_KEYS",
    "LocalMcpToolError",
    "MAX_LOCAL_WIDGET_BATCH_SIZE",
    "MAX_VAULT_PAGE_LIMIT",
    "VALID_BATCH_ERROR_MODES",
    "VALID_BATCH_LAYOUTS",
    "VALID_BUCKET_FILTERS",
    "VALID_GRANULARITIES",
    "VALID_LOCAL_ANALYZE_ACTIONS",
    "VALID_LOCAL_TOOLSET_NAMES",
    "VALID_LOCAL_VAULT_ACTIONS",
    "VALID_OUTPUT_FORMATS",
    "VALID_PROFILE_MODES",
    "VALID_RESPONSE_FORMATS",
    "VALID_RESPONSE_PROFILES",
    "VALID_WIDGET_KINDS",
    "format_result",
    "resolve_local_tool_name",
]
