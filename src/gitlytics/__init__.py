# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Public API facade for the gitlytics package."""

import importlib
import logging
from typing import TYPE_CHECKING

from ._version import __version__
from .exceptions import (
    GitHubAPIError,
    GitHubRateLimitError,
    GitlyticsError,
    NoTrafficDataError,
    StargazersRestrictedError,
    StarHistoryFetchError,
    TokenExpiredError,
)

if TYPE_CHECKING:
    from .exceptions import GitlyticsError as GitlyticsError
    from .intelligence.context import build_local_context as build_local_context
    from .intelligence.local_git import analyze_local_repo as analyze_local_repo
    from .intelligence.release_readiness import run_local_release_check as run_local_release_check

# Attach a silent NullHandler so library logs never surprise caller applications.
logging.getLogger(__name__).addHandler(logging.NullHandler())

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "fetch_traffic": (".sdk", "fetch_traffic"),
    "sync": (".sdk", "sync"),
    "serve_dashboard": (".sdk", "serve_dashboard"),
    "_coerce_metrics": (".sdk", "_coerce_metrics"),
    "fetch_star_history": (".core.stars", "fetch_star_history"),
    "read_csv_df": (".io.csv", "read_csv_df"),
    "_write_csv_safely": (".io.atomic", "_write_csv_safely"),
    "_write_json_safely": (".io.atomic", "_write_json_safely"),
    "analyze_local_repo": (".intelligence.local_git", "analyze_local_repo"),
    "build_local_context": (".intelligence.context", "build_local_context"),
    "run_local_release_check": (".intelligence.release_readiness", "run_local_release_check"),
}

__all__ = [
    "fetch_traffic",
    "fetch_star_history",
    "sync",
    "serve_dashboard",
    "read_csv_df",
    "analyze_local_repo",
    "build_local_context",
    "run_local_release_check",
    "__version__",
    "GitlyticsError",
    "GitHubAPIError",
    "GitHubRateLimitError",
    "NoTrafficDataError",
    "StarHistoryFetchError",
    "StargazersRestrictedError",
    "TokenExpiredError",
]


def __getattr__(name: str):
    """Lazily resolve SDK, intelligence, star-history, and I/O helpers on first access."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_path, attr_name = target
    module = importlib.import_module(module_path, __name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Expose both eager and lazily resolved package exports to dir()."""
    return sorted(set(globals()) | set(__all__) | set(_LAZY_EXPORTS))
