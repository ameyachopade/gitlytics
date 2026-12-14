# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Widget embed and batch generation helpers for the local MCP server."""

from __future__ import annotations

import html
import re
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urlparse

from .schemas import (
    LOCAL_BATCH_DEFAULT_KEYS,
    LOCAL_EMBED_PARAM_KEYS,
    MAX_LOCAL_WIDGET_BATCH_SIZE,
    VALID_BATCH_ERROR_MODES,
    VALID_BATCH_LAYOUTS,
    VALID_OUTPUT_FORMATS,
    VALID_WIDGET_KINDS,
)

_UNSAFE_TEXT_RE = re.compile(r"[<>`\"']|javascript:|data:", re.IGNORECASE)
_GITHUB_USER_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?$")
_PYPI_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?$")
_NPM_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,127}$")
_SKILLS_PATH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,64}$")
_HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{3,8}$")
_NAMED_COLOR_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,23}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def _validate_slug(field: str, value: Optional[str]) -> str:
    cleaned = str(value or "").strip().lower()
    if not cleaned or not _SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid {field} {value!r}: expected lowercase slug [a-z0-9_-].")
    return cleaned


def validate_safe_text(field: str, value: Optional[str], max_len: int = 64) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise ValueError(f"{field} must be at most {max_len} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError(f"{field} must not contain control characters.")
    if _UNSAFE_TEXT_RE.search(cleaned):
        raise ValueError(f"{field} contains disallowed characters.")
    return cleaned


def validate_href(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if len(cleaned) > 512:
        raise ValueError("href must be at most 512 characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in cleaned):
        raise ValueError("href must not contain whitespace or control characters.")
    if _UNSAFE_TEXT_RE.search(cleaned):
        raise ValueError("href contains disallowed characters.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("href must be a valid http:// or https:// URL.")
    return cleaned


def validate_color(field: str, value: Optional[str]) -> Optional[str]:
    if value is None or not str(value).strip():
        return None
    cleaned = str(value).strip()
    if _HEX_COLOR_RE.match(cleaned):
        return cleaned.lstrip("#")
    if _NAMED_COLOR_RE.match(cleaned):
        return cleaned.lower()
    raise ValueError(f"Invalid {field} {value!r}.")


def build_widget_embed(
    *,
    api_base: str,
    validate_owner_repo_fn: Optional[Callable[[str, str], tuple[str, str]]] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Validate and assemble a hosted Gitlytics widget embed URL and snippet."""
    unknown = set(kwargs.keys()) - LOCAL_EMBED_PARAM_KEYS
    if unknown:
        raise ValueError(f"Unsupported argument(s): {sorted(unknown)}")

    kind = str(kwargs.get("kind") or "").strip().lower()
    if kind not in VALID_WIDGET_KINDS:
        raise ValueError(f"Unknown widget kind {kind!r}. Allowed: {sorted(VALID_WIDGET_KINDS)}.")

    clean_format = str(kwargs.get("format") or "all").strip().lower()
    if clean_format not in VALID_OUTPUT_FORMATS:
        raise ValueError(f"Invalid format {clean_format!r}. Allowed: {sorted(VALID_OUTPUT_FORMATS)}.")

    safe_href = validate_href(kwargs.get("href"))
    params: dict[str, Any] = {}
    theme = validate_safe_text("theme", kwargs.get("theme"), 48)
    variant = validate_safe_text("variant", kwargs.get("variant"), 48)
    shape = validate_safe_text("shape", kwargs.get("shape"), 32)
    if theme:
        params["theme"] = theme.lower()
    if variant:
        params["variant"] = variant.lower()
    if shape:
        params["shape"] = shape.lower()
    if kwargs.get("hide_border"):
        params["hide_border"] = "true"

    for color_field in ("color", "label_color", "value_color"):
        cval = validate_color(color_field, kwargs.get(color_field))
        if cval:
            params[color_field] = cval

    def _validate_repo(owner_raw: Any, repo_raw: Any) -> tuple[str, str]:
        fn = validate_owner_repo_fn
        if fn is None:
            from gitlytics.core.validation import validate_owner_repo as fn
        return fn(str(owner_raw or ""), str(repo_raw or ""))

    path = ""
    default_alt = "Gitlytics Widget"
    if kind == "card":
        username = str(kwargs.get("username") or "").strip()
        if not _GITHUB_USER_RE.match(username):
            raise ValueError("Invalid GitHub username.")
        card_type = _validate_slug("card_type", kwargs.get("card_type") or "profile-card")
        path = f"/api/cards/{card_type}/{username}.svg"
        default_alt = f"{username} {card_type}"
    elif kind == "tech_badge":
        slug = validate_safe_text("slug", kwargs.get("slug"), 48)
        if not slug:
            raise ValueError("slug is required for tech_badge.")
        params["slug"] = slug.lower()
        params["style"] = validate_safe_text("style", kwargs.get("style") or "icon_label_value", 32)
        for key in ("label", "value"):
            val = validate_safe_text(key, kwargs.get(key), 64)
            if val:
                params[key] = val
        path = "/api/badge/tech.svg"
        default_alt = params.get("label") or slug
    elif kind == "static_badge":
        lbl = validate_safe_text("label", kwargs.get("label"), 64)
        msg = validate_safe_text("message", kwargs.get("message") or kwargs.get("value"), 64)
        if not lbl or not msg:
            raise ValueError("label and message are required for static_badge.")
        params["label"] = lbl
        params["message"] = msg
        logo_slug = validate_safe_text("slug", kwargs.get("slug"), 48)
        if logo_slug:
            params["logo"] = logo_slug.lower()
        path = "/api/badge/static.svg"
        default_alt = f"{lbl}: {msg}"
    elif kind in ("live_badge", "chart"):
        owner, repo = _validate_repo(kwargs.get("owner"), kwargs.get("repo"))
        metric = str(kwargs.get("metric") or "views").strip().lower()
        if metric not in ("views", "clones", "stars"):
            raise ValueError("metric must be 'views', 'clones', or 'stars'.")
        lbl = validate_safe_text("label", kwargs.get("label"), 64)
        if lbl and kind == "live_badge":
            params["label"] = lbl
        prefix = "/api/badge" if kind == "live_badge" else "/api/chart"
        path = f"{prefix}/{owner}/{repo}/{metric}.svg"
        default_alt = f"{owner}/{repo} {metric}"
    elif kind == "pypi_badge":
        pkg = str(kwargs.get("package_name") or "").strip()
        if not _PYPI_RE.match(pkg):
            raise ValueError("Invalid PyPI package_name.")
        lbl = validate_safe_text("label", kwargs.get("label"), 64)
        if lbl:
            params["label"] = lbl
        path = f"/api/badge/pypi/{pkg}.svg"
        default_alt = f"PyPI {pkg}"
    elif kind == "npm_badge":
        pkg = str(kwargs.get("package_name") or "").strip()
        if not pkg or ".." in pkg or not _NPM_RE.match(pkg):
            raise ValueError("Invalid npm package_name.")
        lbl = validate_safe_text("label", kwargs.get("label"), 64)
        if lbl:
            params["label"] = lbl
        path = f"/api/badge/npm/{pkg}.svg"
        default_alt = f"npm {pkg}"
    elif kind == "skills_badge":
        owner, repo = _validate_repo(kwargs.get("owner"), kwargs.get("repo"))
        sp = kwargs.get("skills_path")
        if sp:
            cleaned_sp = str(sp).strip("/")
            if not cleaned_sp or ".." in cleaned_sp or not _SKILLS_PATH_RE.match(cleaned_sp):
                raise ValueError("Invalid skills_path.")
            params["path"] = cleaned_sp
        lbl = validate_safe_text("label", kwargs.get("label"), 64)
        if lbl:
            params["label"] = lbl
        path = f"/api/badge/skills/{owner}/{repo}.svg"
        default_alt = f"{owner}/{repo} skills"
    elif kind == "logo":
        slug = _validate_slug("slug", kwargs.get("slug"))
        if "color" in params:
            params["icon_color"] = params.pop("color")
        if "label_color" in params:
            params["bg_color"] = params.pop("label_color")
        path = f"/api/logos/{slug}.svg"
        default_alt = slug
    elif kind == "star_history":
        owner, repo = _validate_repo(kwargs.get("owner"), kwargs.get("repo"))
        params["owner"] = owner
        params["repo"] = repo
        path = "/api/star-history-image"
        default_alt = f"{owner}/{repo} star history"

    alt = validate_safe_text("alt_text", kwargs.get("alt_text"), 100) or default_alt
    md_alt = re.sub(r"[\[\]()]", "", alt)
    qs = urlencode(params)
    url = f"{api_base}{path}?{qs}" if qs else f"{api_base}{path}"
    markdown = f"![{md_alt}]({url})"
    img_html = f'<img src="{html.escape(url, quote=True)}" alt="{html.escape(alt, quote=True)}" />'
    if safe_href:
        escaped_href = html.escape(safe_href, quote=True)
        md_href = safe_href.replace("(", "%28").replace(")", "%29")
        markdown = f"[{markdown}]({md_href})"
        img_html = f'<a href="{escaped_href}">{img_html}</a>'

    dark_theme = validate_safe_text("dark_theme", kwargs.get("dark_theme"), 48)
    light_theme = validate_safe_text("light_theme", kwargs.get("light_theme"), 48)
    dual_picture_html: Optional[str] = None
    if dark_theme or light_theme or clean_format == "picture":
        d_theme = (dark_theme or params.get("theme") or "gitlytics-dark").lower()
        l_theme = (light_theme or "gitlytics-light").lower()
        dark_url = f"{api_base}{path}?{urlencode({**params, 'theme': d_theme})}"
        light_url = f"{api_base}{path}?{urlencode({**params, 'theme': l_theme})}"
        picture = (
            "<picture>\n"
            f'  <source media="(prefers-color-scheme: dark)" srcset="{html.escape(dark_url, quote=True)}" />\n'
            f'  <source media="(prefers-color-scheme: light)" srcset="{html.escape(light_url, quote=True)}" />\n'
            f'  <img alt="{html.escape(alt, quote=True)}" src="{html.escape(dark_url, quote=True)}" />\n'
            "</picture>"
        )
        dual_picture_html = (
            f'<a href="{html.escape(safe_href, quote=True)}">\n{picture}\n</a>'
            if safe_href
            else picture
        )

    if clean_format == "url":
        out: dict[str, Any] = {"kind": kind, "url": url}
    elif clean_format == "markdown":
        out = {"kind": kind, "url": url, "markdown": markdown}
    elif clean_format == "html":
        out = {"kind": kind, "url": url, "html": img_html}
    elif clean_format == "picture":
        out = {"kind": kind, "url": url, "dual_theme_picture_html": dual_picture_html}
    else:
        out = {
            "kind": kind,
            "url": url,
            "markdown": markdown,
            "html": img_html,
            "dual_theme_picture_html": dual_picture_html,
        }
    if safe_href:
        out["href"] = safe_href
    return out


def build_widget_batch(
    *,
    api_base: str,
    items: list[dict[str, Any]],
    defaults: Optional[dict[str, Any]] = None,
    format: str = "markdown",
    layout: str = "none",
    on_error: str = "partial",
    include_items: bool = True,
    validate_owner_repo_fn: Optional[Callable[[str, str], tuple[str, str]]] = None,
) -> dict[str, Any]:
    """Validate and build up to 30 Gitlytics widgets in one batch call."""
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list of widget specifications.")
    if len(items) > MAX_LOCAL_WIDGET_BATCH_SIZE:
        raise ValueError(f"Batch may contain at most {MAX_LOCAL_WIDGET_BATCH_SIZE} items.")
    clean_format = (format or "markdown").strip().lower()
    if clean_format not in VALID_OUTPUT_FORMATS:
        raise ValueError(f"Invalid format {format!r}.")
    clean_layout = (layout or "none").strip().lower()
    if clean_layout not in VALID_BATCH_LAYOUTS:
        raise ValueError(f"Invalid layout {layout!r}.")
    clean_on_error = (on_error or "partial").strip().lower()
    if clean_on_error not in VALID_BATCH_ERROR_MODES:
        raise ValueError(f"Invalid on_error {on_error!r}.")

    clean_defaults: dict[str, Any] = {}
    if defaults is not None:
        if not isinstance(defaults, dict):
            raise ValueError("defaults must be a JSON object.")
        unknown_defaults = set(defaults.keys()) - LOCAL_BATCH_DEFAULT_KEYS
        if unknown_defaults:
            raise ValueError(f"Unsupported defaults key(s): {sorted(unknown_defaults)}")
        clean_defaults = {k: v for k, v in defaults.items() if v is not None}

    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    layout_parts: list[str] = []

    for idx, raw_item in enumerate(items):
        item_id: Optional[str] = None
        try:
            if not isinstance(raw_item, dict):
                raise ValueError("Each batch item must be a JSON object.")
            merged = dict(clean_defaults)
            merged.update(raw_item)
            raw_id = merged.pop("id", None)
            if raw_id is not None:
                item_id = validate_safe_text("id", str(raw_id), 64)
            item_format = str(merged.pop("format", clean_format) or clean_format).strip().lower()
            full = build_widget_embed(
                api_base=api_base,
                validate_owner_repo_fn=validate_owner_repo_fn,
                **merged,
                format="all",
            )

            if clean_layout == "inline_markdown":
                layout_parts.append(full["markdown"])
            elif clean_layout == "centered_html":
                layout_parts.append(full.get("dual_theme_picture_html") or full["html"])

            if item_format == "url":
                projected: dict[str, Any] = {"kind": full["kind"], "url": full["url"]}
            elif item_format == "markdown":
                projected = {"kind": full["kind"], "url": full["url"], "markdown": full["markdown"]}
            elif item_format == "html":
                projected = {"kind": full["kind"], "url": full["url"], "html": full["html"]}
            elif item_format == "picture":
                pic = full.get("dual_theme_picture_html") or build_widget_embed(
                    api_base=api_base,
                    validate_owner_repo_fn=validate_owner_repo_fn,
                    **merged,
                    format="picture",
                )["dual_theme_picture_html"]
                projected = {"kind": full["kind"], "url": full["url"], "dual_theme_picture_html": pic}
            else:
                projected = full

            if "href" in full and "href" not in projected:
                projected["href"] = full["href"]
            entry: dict[str, Any] = {"index": idx, **projected}
            if item_id is not None:
                entry["id"] = item_id
            results.append(entry)
        except Exception as exc:
            if clean_on_error == "fail_fast":
                raise ValueError(f"Batch item {idx} failed: {exc}") from exc
            err_entry: dict[str, Any] = {"index": idx, "error": str(exc)}
            if item_id is not None:
                err_entry["id"] = item_id
            errors.append(err_entry)

    combined_snippet: Optional[str] = None
    if clean_layout == "inline_markdown" and layout_parts:
        combined_snippet = " ".join(layout_parts)
    elif clean_layout == "centered_html" and layout_parts:
        indented = "\n".join(f"  {part}" for part in layout_parts)
        combined_snippet = f'<p align="center">\n{indented}\n</p>'

    out: dict[str, Any] = {
        "requested": len(items),
        "succeeded": len(results),
        "failed": len(errors),
        "format": clean_format,
        "layout": clean_layout,
        "errors": errors,
    }
    if include_items or clean_layout == "none":
        out["items"] = results
    if combined_snippet is not None:
        out["combined_snippet"] = combined_snippet
    return out


__all__ = [
    "build_widget_batch",
    "build_widget_embed",
    "validate_color",
    "validate_href",
    "validate_safe_text",
]
