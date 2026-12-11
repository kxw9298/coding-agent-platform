"""Team-scoped tokens for the MCP gateway (Apigee in front of Jira, Confluence,
Terraform Cloud, Splunk and other MCP servers).

A webhook-triggered run has no user token to exchange, so true on-behalf-of
delegation is not available. The run acts as its *team*: the control plane
uses OAuth client credentials to get a short-lived token carrying team and
per-server scopes, and OPA at the gateway decides per tool call what that
team may do. The human who triggered the run is sent separately, as an audit
header, and never widens what the token allows. See ADR 0003.
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from ..errors import RetryableError


class GatewayTokens:
    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: str,
        *,
        audience: str | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self._token_url = token_url
        self._client = (client_id, client_secret)
        self._audience = audience
        self._http = http or httpx.Client(timeout=20)

    @staticmethod
    def scopes_for(team: str, servers: Sequence[str]) -> list[str]:
        return [f"team:{team}", *(f"mcp:{server}" for server in servers)]

    def mint(self, *, team: str, servers: Sequence[str]) -> str:
        form = {
            "grant_type": "client_credentials",
            "scope": " ".join(self.scopes_for(team, servers)),
        }
        if self._audience:
            form["audience"] = self._audience
        resp = self._http.post(self._token_url, data=form, auth=self._client)
        if resp.status_code >= 500:
            raise RetryableError(f"gateway token endpoint {resp.status_code}")
        resp.raise_for_status()
        return resp.json()["access_token"]
