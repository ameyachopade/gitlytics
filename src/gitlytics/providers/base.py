# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Multi-forge provider interfaces, tri-state capabilities, and repo targets.

RepoTarget parses canonical paths via rsplit("/", 1) so nested group paths
such as GitLab "org/sub/team/repo" work identically alongside 2-segment
GitHub "owner/repo" targets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from gitlytics.intelligence.models import CapabilityLevel

_VALID_CAPABILITY_LEVELS = frozenset({"full", "partial", "unavailable"})
_DEFAULT_HOSTS: dict[str, str] = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
    "gitea": "gitea.com",
}


@dataclass(frozen=True)
class ForgeCapabilities:
    """Tri-state capability matrix advertised by a forge provider adapter."""

    views: CapabilityLevel = "unavailable"
    clones: CapabilityLevel = "unavailable"
    referrers: CapabilityLevel = "unavailable"
    reviews: CapabilityLevel = "unavailable"
    ci: CapabilityLevel = "unavailable"
    releases: CapabilityLevel = "unavailable"
    stars: CapabilityLevel = "unavailable"
    caveats: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for attr in ("views", "clones", "referrers", "reviews", "ci", "releases", "stars"):
            val = getattr(self, attr)
            if val not in _VALID_CAPABILITY_LEVELS:
                raise ValueError(
                    f"Invalid capability level for {attr!r}: {val!r}. "
                    "Expected 'full', 'partial', or 'unavailable'."
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "views": self.views,
            "clones": self.clones,
            "referrers": self.referrers,
            "reviews": self.reviews,
            "ci": self.ci,
            "releases": self.releases,
            "stars": self.stars,
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class RepoTarget:
    """Forge-neutral repository identifier supporting nested group namespaces."""

    provider: str = "github"
    canonical_path: str = ""
    host: str = "github.com"
    external_id: str | None = None

    def __post_init__(self) -> None:
        clean_provider = (self.provider or "").strip().lower()
        if not clean_provider:
            raise ValueError("RepoTarget.provider must be a non-empty string.")

        raw_path = (self.canonical_path or "").strip()
        if "\\" in raw_path:
            raise ValueError(
                f"Invalid canonical_path {self.canonical_path!r}: backslashes are not allowed."
            )
        clean_path = raw_path.strip("/")
        segments = [seg for seg in clean_path.split("/") if seg]
        if len(segments) < 2 or len(segments) != len(clean_path.split("/")):
            raise ValueError(
                f"Invalid canonical_path {self.canonical_path!r}: "
                "expected at least 'namespace/repo'."
            )
        for seg in segments:
            if seg in (".", "..") or any(ch.isspace() for ch in seg):
                raise ValueError(
                    f"Invalid canonical_path segment {seg!r} in {self.canonical_path!r}."
                )

        clean_host = (self.host or _DEFAULT_HOSTS.get(clean_provider, "")).strip().lower()
        if not clean_host or "/" in clean_host or any(ch.isspace() for ch in clean_host):
            raise ValueError(f"Invalid RepoTarget.host: {self.host!r}.")

        object.__setattr__(self, "provider", clean_provider)
        object.__setattr__(self, "canonical_path", clean_path)
        object.__setattr__(self, "host", clean_host)

    @property
    def namespace(self) -> str:
        """Return the owner or nested group path (everything before the last '/')."""
        return self.canonical_path.rsplit("/", 1)[0]

    @property
    def name(self) -> str:
        """Return the terminal repository slug (segment after the last '/')."""
        return self.canonical_path.rsplit("/", 1)[1]

    @property
    def full_name(self) -> str:
        """Return the full canonical path (namespace/name)."""
        return self.canonical_path

    @classmethod
    def parse(
        cls,
        raw: str,
        *,
        provider: str = "github",
        host: str | None = None,
        external_id: str | None = None,
    ) -> RepoTarget:
        """Build a RepoTarget from a canonical path string such as 'org/sub/repo'."""
        resolved_host = host or _DEFAULT_HOSTS.get(provider.strip().lower(), "github.com")
        return cls(
            provider=provider,
            canonical_path=raw,
            host=resolved_host,
            external_id=external_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "canonical_path": self.canonical_path,
            "namespace": self.namespace,
            "name": self.name,
            "host": self.host,
            "external_id": self.external_id,
        }


@runtime_checkable
class ForgeProvider(Protocol):
    """Protocol implemented by local forge adapters (GitHub today; GitLab/etc. next)."""

    provider_name: str
    capabilities: ForgeCapabilities

    def validate_token(self, token: str) -> tuple[bool, str]: ...

    def list_repositories(self, token: str) -> list[dict[str, Any]]: ...

    def get_repository(self, token: str, target: RepoTarget | str) -> dict[str, Any]: ...

    def fetch_traffic(
        self,
        token: str,
        target: RepoTarget | str,
        metrics: list[str] | None = None,
    ) -> dict[str, Any]: ...

    def fetch_star_history(
        self,
        target: RepoTarget | str,
        token: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def fetch_public_profile(
        self,
        username: str,
        token: str | None = None,
    ) -> dict[str, Any]: ...

    def fetch_public_repositories(
        self,
        username: str,
        token: str | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...


__all__ = ["ForgeCapabilities", "ForgeProvider", "RepoTarget"]
