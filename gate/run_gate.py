# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Zero-secret GitHub Actions runner for the Gitlytics PR Risk Gate.

Designed to run under `python -I -S` using only the Python standard library and
the Action's own `src/` checkout so workspace files are never imported or executed.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

MARKER = "<!-- gitlytics:pr-risk-gate -->"
BOT_LOGIN = "github-actions[bot]"
_MAX_COMMENT_PAGES = 20
_ZERO_SHA = "0" * 40


def _ensure_action_src_on_path() -> None:
    """Load `gitlytics` strictly from the Action repository, never from CWD."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)


def _is_truthy(raw: str | None, *, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("true", "1", "yes", "on")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects so GITHUB_TOKEN is never forwarded cross-origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({msg})", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _github_request_factory(
    repository: str,
    token: str,
    api_url: str = "https://api.github.com",
) -> Callable[[str, str, str | None], Any]:
    """Return a minimal stdlib GitHub REST requester scoped to one repository."""
    clean_api = (api_url or "https://api.github.com").strip().rstrip("/")
    parsed_api = urllib.parse.urlparse(clean_api)
    if parsed_api.scheme == "https":
        if not parsed_api.netloc:
            raise ValueError("api_url must include a valid hostname.")
    elif parsed_api.scheme == "http":
        if (parsed_api.hostname or "").lower() not in _LOOPBACK_HOSTS:
            raise ValueError("Cleartext http:// api_url is only allowed for loopback hosts.")
    else:
        raise ValueError("api_url must use https:// (or http:// on loopback).")
    base = f"{clean_api}/repos/{repository.strip('/')}"

    def request(method: str, path: str, body: str | None = None) -> Any:
        url = f"{base}/{path.lstrip('/')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "gitlytics-gate",
        }
        data: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps({"body": body}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise PermissionError(f"GitHub API denied write access (HTTP {exc.code}).") from exc
            raise

    return request


def post_comment(
    request: Callable[[str, str, str | None], Any],
    pr_number: int,
    markdown: str,
) -> bool:
    """Create or update the single bot-owned sticky PR comment, failing open on 403."""
    full_body = markdown if markdown.startswith(MARKER) else f"{MARKER}\n{markdown}"
    try:
        existing: dict[str, Any] | None = None
        for page in range(1, _MAX_COMMENT_PAGES + 1):
            items = request("GET", f"issues/{pr_number}/comments?per_page=100&page={page}")
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                user = item.get("user") or {}
                if user.get("login") != BOT_LOGIN:
                    continue
                if MARKER in str(item.get("body") or ""):
                    existing = item
                    break
            if existing is not None or len(items) < 100:
                break

        if existing is not None:
            if existing.get("body") == full_body:
                return True
            comment_id = existing.get("id")
            if comment_id is not None:
                request("PATCH", f"issues/comments/{comment_id}", full_body)
                return True

        request("POST", f"issues/{pr_number}/comments", full_body)
        return True
    except (PermissionError, urllib.error.HTTPError, urllib.error.URLError, OSError):
        return False


def _load_event_payload() -> dict[str, Any]:
    event_path = (os.environ.get("GITHUB_EVENT_PATH") or "").strip()
    if not event_path:
        return {}
    try:
        return json.loads(Path(event_path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}


def _extract_event_context(event: dict[str, Any]) -> tuple[int | None, str | None, str | None, bool]:
    """Return `(pr_number, base_ref, head_ref, is_fork)` from the GitHub event payload."""
    event_name = (os.environ.get("GITHUB_EVENT_NAME") or "").strip().lower()
    repo_full = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    input_base = (os.environ.get("INPUT_BASE_REF") or "").strip() or None

    pr = event.get("pull_request")
    if isinstance(pr, dict) or event_name in ("pull_request", "pull_request_target"):
        pr_dict = pr if isinstance(pr, dict) else {}
        raw_num = event.get("number") or pr_dict.get("number")
        pr_number = int(raw_num) if raw_num is not None else None
        base_obj = pr_dict.get("base") if isinstance(pr_dict.get("base"), dict) else {}
        head_obj = pr_dict.get("head") if isinstance(pr_dict.get("head"), dict) else {}
        base_sha = input_base or (str(base_obj.get("sha") or "").strip() or None)
        head_sha = str(head_obj.get("sha") or "").strip() or None

        base_repo = base_obj.get("repo") if isinstance(base_obj.get("repo"), dict) else {}
        head_repo = head_obj.get("repo") if isinstance(head_obj.get("repo"), dict) else {}
        base_name = str(base_repo.get("full_name") or repo_full).strip()
        head_name = str(head_repo.get("full_name") or "").strip()
        is_fork = bool(head_repo.get("fork")) or (
            bool(base_name) and bool(head_name) and base_name.casefold() != head_name.casefold()
        )
        return pr_number, base_sha, head_sha, is_fork

    before = str(event.get("before") or "").strip()
    after = str(event.get("after") or "").strip()
    base_sha = input_base or (before if before and before != _ZERO_SHA else None)
    head_sha = after if after and after != _ZERO_SHA else None
    return None, base_sha, head_sha, False


def _write_github_output(name: str, value: str) -> None:
    output_path = (os.environ.get("GITHUB_OUTPUT") or "").strip()
    if not output_path:
        return
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def upload_coverage_from_action(
    coverage_file: str,
    *,
    repository: str,
    head_sha: str | None = None,
    is_fork: bool = False,
    api_url: str = "https://api.gitlytics.dev",
    repo_root: Path | None = None,
    oidc_fn: Callable[[str], str | None] | None = None,
    upload_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse a coverage file and upload its compact summary via OIDC or API key.

    Fails open on fork PRs, missing OIDC permissions, parse errors, or network
    failures so optional coverage reporting never breaks the PR risk gate.
    """
    clean_file = (coverage_file or "").strip()
    if not clean_file:
        return {"status": "skipped", "reason": "no_coverage_file"}
    if is_fork:
        return {"status": "skipped", "reason": "fork_pr"}
    clean_repo = (repository or "").strip()
    if not clean_repo or "/" not in clean_repo:
        return {"status": "skipped", "reason": "missing_repository"}

    _ensure_action_src_on_path()
    from gitlytics.intelligence.coverage import (
        parse_coverage_summary,
        request_github_oidc_token,
        upload_coverage_summary,
    )

    try:
        summary = parse_coverage_summary(Path(clean_file), repo_root=repo_root)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Gitlytics coverage skipped: {exc}", file=sys.stderr)
        return {"status": "skipped", "reason": "parse_error"}

    clean_api = (api_url or "https://api.gitlytics.dev").strip().rstrip("/")
    token: str | None = None
    auth_mode = "none"

    if oidc_fn is not None:
        token = oidc_fn(clean_api)
    else:
        token = request_github_oidc_token(audience=clean_api)
    if token:
        auth_mode = "oidc"
    else:
        fallback_key = (os.environ.get("GITLYTICS_API_KEY") or "").strip()
        if fallback_key:
            token = fallback_key
            auth_mode = "api_key"

    if not token:
        return {"status": "skipped", "reason": "missing_credentials"}

    uploader = upload_fn or upload_coverage_summary
    try:
        res = uploader(
            summary,
            repo=clean_repo,
            bearer_token=token,
            sha=head_sha,
            api_url=clean_api,
        )
        return {
            "status": "uploaded",
            "auth_mode": auth_mode,
            "bytes_sent": res.get("bytes_sent"),
            "line_rate_pct": summary.get("line_rate_pct"),
        }
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Gitlytics coverage upload skipped: {exc}", file=sys.stderr)
        return {"status": "failed", "auth_mode": auth_mode, "reason": "upload_error"}


def main() -> int:
    _ensure_action_src_on_path()
    from gitlytics.cli.gate import execute_gate

    event = _load_event_payload()
    pr_number, base_ref, head_ref, is_fork = _extract_event_context(event)

    raw_mode = (os.environ.get("INPUT_MODE") or "advisory").strip().lower()
    mode = raw_mode if raw_mode in ("advisory", "blocking") else "advisory"
    upload_sarif = _is_truthy(os.environ.get("INPUT_UPLOAD_SARIF"), default=False)
    want_comment = _is_truthy(os.environ.get("INPUT_POST_COMMENT"), default=True)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    repository = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    step_summary = (os.environ.get("GITHUB_STEP_SUMMARY") or "").strip() or None

    # Fork PRs lack write permissions for Code Scanning SARIF upload; skip cleanly.
    can_upload_sarif = upload_sarif and not is_fork and bool(token)
    sarif_out: str | None = None
    if can_upload_sarif:
        runner_temp_env = (os.environ.get("RUNNER_TEMP") or "").strip()
        runner_temp = Path(runner_temp_env) if runner_temp_env else Path(tempfile.mkdtemp(prefix="gitlytics-gate-"))
        sarif_out = str(runner_temp / "gitlytics-risk-gate.sarif")

    try:
        exit_code, _, markdown = execute_gate(
            base_ref=base_ref,
            head_ref=head_ref,
            mode=mode,
            sarif_out=sarif_out,
            step_summary=step_summary,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Gate error: {exc}", file=sys.stderr)
        return 2

    if can_upload_sarif and sarif_out and Path(sarif_out).is_file():
        _write_github_output("sarif_path", sarif_out)

    if want_comment and pr_number is not None and token and repository and not is_fork:
        api_url = os.environ.get("GITHUB_API_URL") or "https://api.github.com"
        requester = _github_request_factory(repository, token, api_url=api_url)
        post_comment(requester, pr_number, markdown)

    coverage_file = (os.environ.get("INPUT_COVERAGE_FILE") or "").strip()
    if coverage_file:
        cov_api_url = (
            os.environ.get("INPUT_API_URL")
            or os.environ.get("GITLYTICS_API_URL")
            or "https://api.gitlytics.dev"
        ).strip()
        cov_sha = head_ref or (os.environ.get("GITHUB_SHA") or "").strip() or None
        upload_coverage_from_action(
            coverage_file,
            repository=repository,
            head_sha=cov_sha,
            is_fork=is_fork,
            api_url=cov_api_url,
            repo_root=Path.cwd(),
        )

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
