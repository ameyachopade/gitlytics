# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""GitHub local provider adapter delegating to pooled gitlytics.core clients."""

from __future__ import annotations

from typing import Any

from gitlytics.providers.base import ForgeCapabilities, RepoTarget


class GitHubLocalProvider:
    """GitHub implementation of ForgeProvider backed by pooled core HTTP clients.

    Core network modules are imported on demand inside methods so importing
    gitlytics.providers never triggers circular imports with gitlytics.core or
    eagerly loads HTTP dependencies during pure-Git CLI/MCP startup.
    """

    provider_name: str = "github"
    host: str = "github.com"
    capabilities: ForgeCapabilities = ForgeCapabilities(
        views="full",
        clones="full",
        referrers="full",
        reviews="full",
        ci="full",
        releases="full",
        stars="full",
        caveats=(
            "GitHub Traffic API retains a rolling 14-day window; archive regularly to preserve history.",
        ),
    )

    def __init__(self, *, host: str = "github.com") -> None:
        self.host = (host or "github.com").strip().lower()

    def _coerce_target(self, target: RepoTarget | str) -> RepoTarget:
        resolved = (
            target
            if isinstance(target, RepoTarget)
            else RepoTarget.parse(target, provider=self.provider_name, host=self.host)
        )
        if "/" in resolved.namespace:
            raise ValueError(
                f"GitHub repositories require a 2-segment 'owner/repo' path; "
                f"got nested group path {resolved.canonical_path!r}."
            )
        return resolved

    def validate_token(self, token: str) -> tuple[bool, str]:
        from gitlytics.core import users as core_users

        return core_users.validate_token(token)

    def get_user_profile(self, token: str) -> dict[str, Any]:
        from gitlytics.core import users as core_users

        return core_users.get_user_profile(token)

    def list_repositories(self, token: str) -> list[dict[str, Any]]:
        from gitlytics.core import repos as core_repos

        return core_repos.get_all_repos(token)

    def get_repository(self, token: str, target: RepoTarget | str) -> dict[str, Any]:
        from gitlytics.core import repos as core_repos

        resolved = self._coerce_target(target)
        return core_repos.get_single_repo(token, resolved.canonical_path)

    def fetch_traffic(
        self,
        token: str,
        target: RepoTarget | str,
        metrics: list[str] | None = None,
    ) -> dict[str, Any]:
        from gitlytics.core import traffic as core_traffic

        resolved = self._coerce_target(target)
        return core_traffic.get_repo_traffic(
            token,
            resolved.canonical_path,
            metrics=metrics,
        )

    def fetch_traffic_rows(
        self,
        token: str,
        repo_names: Any = None,
        metrics: list[str] | None = None,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        from gitlytics.core import traffic as core_traffic

        return core_traffic.fetch_traffic_rows(
            token,
            repo_names=repo_names,
            metrics=metrics,
            public_only=public_only,
        )

    def fetch_deep_stats(self, token: str, target: RepoTarget | str) -> dict[str, Any]:
        from gitlytics.core import repos as core_repos

        resolved = self._coerce_target(target)
        return core_repos.get_deep_repo_stats(token, resolved.canonical_path)

    def fetch_star_history(
        self,
        target: RepoTarget | str,
        token: str | None = None,
    ) -> list[dict[str, Any]]:
        from gitlytics.core import stars as core_stars

        resolved = self._coerce_target(target)
        return core_stars.fetch_star_history(
            resolved.namespace,
            resolved.name,
            token=token,
        )

    def fetch_public_profile(
        self,
        username: str,
        token: str | None = None,
    ) -> dict[str, Any]:
        from gitlytics.core import users as core_users

        return core_users.get_public_user(username, token=token)

    def fetch_public_repositories(
        self,
        username: str,
        token: str | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        from gitlytics.core import users as core_users

        return core_users.get_public_repos(username, token=token, **kwargs)

    def repo_url(self, target: RepoTarget | str) -> str:
        resolved = self._coerce_target(target)
        return f"https://{self.host}/{resolved.canonical_path}"

    def commit_url(self, target: RepoTarget | str, sha: str) -> str:
        resolved = self._coerce_target(target)
        return f"https://{self.host}/{resolved.canonical_path}/commit/{sha}"

    def change_request_url(self, target: RepoTarget | str, number: int) -> str:
        resolved = self._coerce_target(target)
        return f"https://{self.host}/{resolved.canonical_path}/pull/{number}"

    def verification_run_url(self, target: RepoTarget | str, run_id: str | int) -> str:
        resolved = self._coerce_target(target)
        return f"https://{self.host}/{resolved.canonical_path}/actions/runs/{run_id}"


__all__ = ["GitHubLocalProvider"]
