# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Multi-forge provider interfaces and adapters."""

from __future__ import annotations

from .base import ForgeCapabilities, ForgeProvider, RepoTarget
from .github import GitHubLocalProvider

__all__ = [
    "ForgeCapabilities",
    "ForgeProvider",
    "GitHubLocalProvider",
    "RepoTarget",
]
