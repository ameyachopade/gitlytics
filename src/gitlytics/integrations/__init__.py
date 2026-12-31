# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Optional local integration templates bundled with the public Gitlytics CLI."""

from __future__ import annotations

from pathlib import Path

OPENCODE_PLUGIN_TEMPLATE_PATH: Path = (
    Path(__file__).resolve().parent / "opencode" / "server.ts"
)


def read_opencode_plugin_template() -> str:
    """Return the reviewed opt-in OpenCode V2 local plugin template text."""
    return OPENCODE_PLUGIN_TEMPLATE_PATH.read_text(encoding="utf-8")


__all__ = [
    "OPENCODE_PLUGIN_TEMPLATE_PATH",
    "read_opencode_plugin_template",
]
