# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""File-level SARIF diagnostics for local change risk."""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote


def build_sarif_report(risk_result: Mapping[str, Any], *, tool_version: str) -> dict[str, Any]:
    """Emit relative artifact URIs without inventing source line numbers."""
    rules = {}
    results = []

    def emit(rule_id, path, message, error=False):
        if not path:
            return
        rules.setdefault(rule_id, {"id": rule_id})
        uri = quote(str(path).replace("\\", "/").lstrip("/"))
        results.append({
            "ruleId": rule_id,
            "level": "error" if error else "warning",
            "message": {"text": message},
            "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}}}],
        })

    for item in risk_result.get("hotspot_matches", ()):
        emit("gitlytics/hotspot", item["file"],
             f"Hotspot with {item.get('touches', 0)} touches. Run targeted regression tests.")
    for item in risk_result.get("missing_cochange_files", ()):
        emit("gitlytics/coupling", item.get("coupled_with") or item["file"],
             f"Check frequently co-changed file: {item['file']}.",
             item.get("coupling_ratio", 0) >= 0.7)
    cycles = risk_result.get("new_cycles", ())
    for rule in risk_result.get("matched_rules", ()):
        if rule["id"] == "deny_new_cycles" and cycles:
            continue
        for path in rule.get("matched_files", ()):
            emit("gitlytics/rule/" + rule["id"], path,
                 rule.get("message") or rule.get("title") or rule["id"],
                 rule.get("severity") in ("critical", "high") or rule.get("blocking"))
    targets = set(risk_result.get("target_files", ()))
    for cycle in cycles:
        if cycle:
            path = next((p for p in cycle if p in targets), cycle[0])
            emit("gitlytics/cycle", path, "New import cycle: " + " -> ".join(cycle), True)

    driver = {"name": "Gitlytics", "version": tool_version, "rules": list(rules.values())}
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": driver}, "results": results}],
    }