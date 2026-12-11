"""Per-run LiteLLM virtual keys.

Every team has a LiteLLM team with a monthly budget. For each run the control
plane mints a key that belongs to that team (so spend rolls up to the team
budget), works only for the model chosen for the run, has its own small
budget cap, and expires on its own. The key is deleted when the run ends.

The LiteLLM master key never leaves the control plane, and provider keys
(Anthropic, Vertex AI) never leave the gateway.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from ..errors import RetryableError


class LiteLLMKeys:
    def __init__(self, base_url: str, master_key: str, *, http: httpx.Client | None = None):
        self._base = base_url.rstrip("/")
        self._auth = {"Authorization": f"Bearer {master_key}"}
        self._http = http or httpx.Client(timeout=20)

    def mint_run_key(
        self,
        *,
        team_id: str,
        run_id: str,
        models: Sequence[str],
        max_budget_usd: float,
        duration: str = "2h",
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        resp = self._http.post(
            f"{self._base}/key/generate",
            headers=self._auth,
            json={
                "team_id": team_id,
                "key_alias": f"agent-run-{run_id}",
                "models": list(models),
                "max_budget": max_budget_usd,
                "duration": duration,
                "metadata": {"run_id": run_id, **(metadata or {})},
            },
        )
        if resp.status_code >= 500:
            raise RetryableError(f"LiteLLM {resp.status_code}: {resp.text[:200]}")
        resp.raise_for_status()
        return resp.json()["key"]

    def revoke(self, key: str | None) -> None:
        if not key:
            return
        try:
            self._http.post(f"{self._base}/key/delete", headers=self._auth, json={"keys": [key]})
        except httpx.HTTPError:
            pass  # the key expires on its own
