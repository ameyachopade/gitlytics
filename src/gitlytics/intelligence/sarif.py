# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""File-level SARIF diagnostics for local change risk."""

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _sanitize_artifact_uri(path: Any) -> str:
    """Validate and percent-encode a relative artifact URI, rejecting schemes and traversal."""
    if path is None:
        return ""
    raw = str(path).replace("\\", "/").strip()
    if not raw or "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return ""
    if "://" in raw or _URI_SCHEME_RE.match(raw):
        return ""
    parts = raw.split("/")
    if any(part == ".." for part in parts):
        return ""
    cleaned = "/".join(part for part in parts if part not in ("", "."))
    if not cleaned:
        return ""
    return quote(cleaned)


def _fingerprint(rule_id: str, uri: str) -> str:
    digest = hashlib.sha256(f"{rule_id}|{uri}".encode("utf-8")).hexdigest()
    return digest[:32]


def build_sarif_report(risk_result: Mapping[str, Any], *, tool_version: str) -> dict[str, Any]:
    """Emit relative artifact URIs without inventing source line numbers."""
    rules: dict[str, dict[str, str]] = {}
    results: list[dict[str, Any]] = []

    def emit(
        rule_id: str,
        path: Any,
        message: str,
        error: bool = False,
        related: list[tuple[Any, str]] | None = None,
    ) -> None:
        uri = _sanitize_artifact_uri(path)
        if not uri:
            return
        rules.setdefault(rule_id, {"id": rule_id})
        entry: dict[str, Any] = {
            "ruleId": rule_id,
            "level": "error" if error else "warning",
            "message": {"text": message},
            "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}}}],
            "partialFingerprints": {"primaryLocationLineHash": _fingerprint(rule_id, uri)},
        }
        if related:
            rel_locs: list[dict[str, Any]] = []
            next_id = 1
            for rel_path, rel_msg in related:
                rel_uri = _sanitize_artifact_uri(rel_path)
                if not rel_uri or rel_uri == uri:
                    continue
                rel_locs.append(
                    {
                        "id": next_id,
                        "message": {"text": rel_msg},
                        "physicalLocation": {"artifactLocation": {"uri": rel_uri}},
                    }
                )
                next_id += 1
            if rel_locs:
                entry["relatedLocations"] = rel_locs
        results.append(entry)

    for item in risk_result.get("hotspot_matches", ()):
        emit(
            "gitlytics/hotspot",
            item["file"],
            f"Hotspot with {item.get('touches', 0)} touches. Run targeted regression tests.",
        )
    for item in risk_result.get("missing_cochange_files", ()):
        primary = item.get("coupled_with") or item["file"]
        paired = item["file"]
        ratio = item.get("coupling_ratio", 0)
        related: list[tuple[Any, str]] = []
        if item.get("coupled_with") and paired != primary:
            ratio_label = f"{float(ratio):.2f}" if isinstance(ratio, (int, float)) else "0.00"
            related.append((paired, f"Co-changed file (coupling ratio {ratio_label}): {paired}"))
        emit(
            "gitlytics/coupling",
            primary,
            f"Check frequently co-changed file: {paired}.",
            float(ratio or 0) >= 0.7,
            related=related,
        )
    cycles = risk_result.get("new_cycles", ())
    for rule in risk_result.get("matched_rules", ()):
        if rule["id"] == "deny_new_cycles" and cycles:
            continue
        for path in rule.get("matched_files", ()):
            emit(
                "gitlytics/rule/" + rule["id"],
                path,
                rule.get("message") or rule.get("title") or rule["id"],
                rule.get("severity") in ("critical", "high") or bool(rule.get("blocking")),
            )
    targets = set(risk_result.get("target_files", ()))
    for cycle in cycles:
        if cycle:
            path = next((p for p in cycle if p in targets), cycle[0])
            seen_rel: set[str] = {path}
            rel_items: list[tuple[Any, str]] = []
            for member in cycle:
                if member and member not in seen_rel:
                    seen_rel.add(member)
                    rel_items.append((member, f"Cycle member: {member}"))
            emit(
                "gitlytics/cycle",
                path,
                "New import cycle: " + " -> ".join(cycle),
                True,
                related=rel_items,
            )

    driver = {"name": "Gitlytics", "version": tool_version, "rules": list(rules.values())}
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": driver}, "results": results}],
    }