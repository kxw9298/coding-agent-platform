"""The few GitHub REST calls the worker makes with an installation token."""

from __future__ import annotations

import httpx

from .credentials.github_app import _HEADERS, _raise_for_status
from .models import PullRequest

_WRITE_ROLES = {"admin", "maintain", "write"}


class GitHubClient:
    def __init__(
        self,
        token: str,
        *,
        api_url: str = "https://api.github.com",
        http: httpx.Client | None = None,
    ) -> None:
        self._api = api_url.rstrip("/")
        self._headers = {**_HEADERS, "Authorization": f"Bearer {token}"}
        self._http = http or httpx.Client(timeout=30, follow_redirects=True)

    def default_branch(self, repo: str) -> str:
        resp = self._http.get(f"{self._api}/repos/{repo}", headers=self._headers)
        _raise_for_status(resp)
        return resp.json()["default_branch"]

    def get_pull(self, repo: str, number: int) -> PullRequest:
        resp = self._http.get(f"{self._api}/repos/{repo}/pulls/{number}", headers=self._headers)
        _raise_for_status(resp)
        body = resp.json()
        head_repo = (body.get("head") or {}).get("repo") or {}
        return PullRequest(
            number=body["number"],
            state=body["state"],
            head_ref=body["head"]["ref"],
            head_repo=head_repo.get("full_name", ""),
            base_ref=body["base"]["ref"],
            draft=bool(body.get("draft")),
        )

    def has_write_access(self, repo: str, username: str) -> bool:
        resp = self._http.get(
            f"{self._api}/repos/{repo}/collaborators/{username}/permission", headers=self._headers
        )
        if resp.status_code == 404:
            return False
        _raise_for_status(resp)
        body = resp.json()
        role = body.get("role_name") or body.get("permission")
        return role in _WRITE_ROLES

    def download_tarball(self, repo: str, ref: str) -> bytes:
        """Gzipped tarball of ``repo`` at ``ref`` (one top-level directory)."""
        resp = self._http.get(f"{self._api}/repos/{repo}/tarball/{ref}", headers=self._headers)
        _raise_for_status(resp)
        return resp.content

    def comment_on_issue(self, repo: str, number: int, body: str) -> None:
        """Comment on an issue or pull request conversation."""
        resp = self._http.post(
            f"{self._api}/repos/{repo}/issues/{number}/comments",
            headers=self._headers,
            json={"body": body},
        )
        _raise_for_status(resp)
