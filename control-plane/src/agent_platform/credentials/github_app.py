"""GitHub App installation tokens, scoped to one repository per run.

Flow: sign a short JWT with the App's private key, look up the App's
installation on the repo, then ask GitHub for an installation token restricted
to that single repository and to exactly the permissions the run needs. The
token expires after an hour; the worker revokes it as soon as the run ends.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import httpx
import jwt

from ..errors import RejectedError, RetryableError

_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


@dataclass(frozen=True)
class InstallationToken:
    token: str
    expires_at: str
    repo: str


class GitHubApp:
    def __init__(
        self,
        app_id: str,
        private_key_pem: str,
        *,
        api_url: str = "https://api.github.com",
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._app_id = app_id
        self._key = private_key_pem
        self._api = api_url.rstrip("/")
        self._http = http or httpx.Client(timeout=20)
        self._clock = clock

    def app_jwt(self) -> str:
        """JWT identifying the App itself. GitHub allows at most 10 minutes."""
        now = int(self._clock())
        claims = {"iat": now - 60, "exp": now + 540, "iss": self._app_id}
        return jwt.encode(claims, self._key, algorithm="RS256")

    def installation_id(self, repo: str) -> int:
        resp = self._http.get(
            f"{self._api}/repos/{repo}/installation",
            headers={**_HEADERS, "Authorization": f"Bearer {self.app_jwt()}"},
        )
        if resp.status_code == 404:
            raise RejectedError(f"the coding agent GitHub App is not installed on {repo}")
        _raise_for_status(resp)
        return int(resp.json()["id"])

    def mint_token(self, repo: str, permissions: Mapping[str, str]) -> InstallationToken:
        """Installation token for one repository with exactly ``permissions``."""
        installation = self.installation_id(repo)
        resp = self._http.post(
            f"{self._api}/app/installations/{installation}/access_tokens",
            headers={**_HEADERS, "Authorization": f"Bearer {self.app_jwt()}"},
            json={"repositories": [repo.split("/", 1)[1]], "permissions": dict(permissions)},
        )
        if resp.status_code == 422:
            raise RejectedError(
                f"the GitHub App cannot get {dict(permissions)} on {repo}: {resp.text[:200]}"
            )
        _raise_for_status(resp)
        body = resp.json()
        return InstallationToken(token=body["token"], expires_at=body["expires_at"], repo=repo)

    def revoke(self, token: InstallationToken | None) -> None:
        """Best effort: an unrevoked token still expires within the hour."""
        if token is None:
            return
        try:
            self._http.delete(
                f"{self._api}/installation/token",
                headers={**_HEADERS, "Authorization": f"Bearer {token.token}"},
            )
        except httpx.HTTPError:
            pass


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code >= 500 or resp.status_code == 429:
        raise RetryableError(f"GitHub API {resp.status_code}: {resp.text[:200]}")
    resp.raise_for_status()
