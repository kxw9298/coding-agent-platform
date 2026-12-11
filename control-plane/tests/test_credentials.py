import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_platform.credentials import GatewayTokens, GitHubApp, LiteLLMKeys
from agent_platform.errors import RejectedError, RetryableError


@pytest.fixture(scope="module")
def rsa_keys():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return private_pem, key.public_key()


def github_app(rsa_keys, handler):
    private_pem, _ = rsa_keys
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GitHubApp("12345", private_pem, http=http, clock=lambda: 1_700_000_000)


def test_app_jwt_claims(rsa_keys):
    app = github_app(rsa_keys, lambda r: httpx.Response(200))
    claims = jwt.decode(
        app.app_jwt(), rsa_keys[1], algorithms=["RS256"], options={"verify_exp": False}
    )
    assert claims == {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "12345"}


def test_mint_token_is_scoped_to_one_repo(rsa_keys):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/repos/acme/payments-api/installation":
            return httpx.Response(200, json={"id": 777})
        if request.url.path == "/app/installations/777/access_tokens":
            return httpx.Response(
                201, json={"token": "ghs_abc", "expires_at": "2026-12-11T21:00:00Z"}
            )
        return httpx.Response(404)

    token = github_app(rsa_keys, handler).mint_token(
        "acme/payments-api", {"contents": "write", "pull_requests": "write"}
    )
    assert token.token == "ghs_abc"
    body = json.loads(seen[1].content)
    assert body == {
        "repositories": ["payments-api"],
        "permissions": {"contents": "write", "pull_requests": "write"},
    }
    assert seen[1].headers["Authorization"].startswith("Bearer ey")  # the App JWT


def test_app_not_installed_is_a_rejection(rsa_keys):
    app = github_app(rsa_keys, lambda r: httpx.Response(404))
    with pytest.raises(RejectedError, match="not installed"):
        app.mint_token("acme/other", {"contents": "read"})


def test_github_5xx_is_retryable(rsa_keys):
    app = github_app(rsa_keys, lambda r: httpx.Response(502))
    with pytest.raises(RetryableError):
        app.installation_id("acme/payments-api")


def test_revoke_uses_the_token_itself(rsa_keys):
    seen = []
    app = github_app(rsa_keys, lambda r: seen.append(r) or httpx.Response(204))
    from agent_platform.credentials import InstallationToken

    app.revoke(InstallationToken("ghs_abc", "", "acme/x"))
    assert seen[0].method == "DELETE" and seen[0].url.path == "/installation/token"
    assert seen[0].headers["Authorization"] == "Bearer ghs_abc"


def test_litellm_run_key_request():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"key": "sk-run"})

    keys = LiteLLMKeys(
        "http://litellm:4000",
        "sk-master",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    key = keys.mint_run_key(
        team_id="team-payments", run_id="abc", models=["agent-frontier"], max_budget_usd=4.0
    )
    assert key == "sk-run"
    body = json.loads(seen[0].content)
    assert body["team_id"] == "team-payments"
    assert body["models"] == ["agent-frontier"]
    assert body["max_budget"] == 4.0 and body["duration"] == "2h"
    assert seen[0].headers["Authorization"] == "Bearer sk-master"

    keys.revoke("sk-run")
    assert seen[1].url.path == "/key/delete" and json.loads(seen[1].content) == {"keys": ["sk-run"]}


def test_gateway_token_scopes():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"access_token": "gw", "expires_in": 3600})

    gw = GatewayTokens(
        "https://login.example/token",
        "client",
        "secret",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert gw.mint(team="payments", servers=["atlassian", "terraform-cloud"]) == "gw"
    form = dict(x.split("=", 1) for x in seen[0].content.decode().split("&"))
    assert form["grant_type"] == "client_credentials"
    assert form["scope"] == "team%3Apayments+mcp%3Aatlassian+mcp%3Aterraform-cloud"
