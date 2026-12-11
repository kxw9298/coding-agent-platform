"""Runtime configuration.

Plain settings come from environment variables. Secrets come from files
mounted by the Secret Manager add-on (``<NAME>_FILE``), with an environment
variable fallback for local development. Nothing here talks to a cloud API.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _require(name: str) -> str:
    value = _env(name)
    if value is None:
        raise RuntimeError(f"missing required environment variable {name}")
    return value


def read_secret(name: str, *, required: bool = True) -> str | None:
    """Return a secret from ``$NAME_FILE`` (preferred) or ``$NAME``."""
    path = _env(f"{name}_FILE")
    if path:
        return Path(path).read_text().strip()
    value = _env(name)
    if value is None and required:
        raise RuntimeError(f"secret {name} is not configured (set {name}_FILE)")
    return value


@dataclass(frozen=True)
class Settings:
    # GitHub App used for every repository operation.
    github_app_id: str
    github_url: str
    github_api_url: str
    git_author_name: str
    git_author_email: str

    # LiteLLM gateway: the control plane mints keys, sandboxes call models.
    litellm_url: str

    # MCP gateway (Apigee): OAuth client credentials, team-scoped tokens.
    gateway_url: str | None
    gateway_token_url: str | None
    gateway_client_id: str | None

    # Agent Sandbox.
    sandbox_namespace: str
    sandbox_warmpool: str
    max_run_seconds: int

    # Service catalog: "static" (YAML file) or "backstage".
    catalog_backend: str
    catalog_path: str | None
    backstage_url: str | None

    # Jira.
    jira_base_url: str | None
    jira_repo_field: str | None  # custom field holding "org/repo"

    # Google Cloud.
    pubsub_topic: str | None
    pubsub_subscription: str | None
    transcripts_bucket: str | None
    firestore_database: str
    sessions_collection: str

    worker_concurrency: int

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            github_app_id=_require("GITHUB_APP_ID"),
            github_url=_env("GITHUB_URL", "https://github.com"),
            github_api_url=_env("GITHUB_API_URL", "https://api.github.com"),
            git_author_name=_env("GIT_AUTHOR_NAME", "coding-agent[bot]"),
            git_author_email=_require("GIT_AUTHOR_EMAIL"),
            litellm_url=_require("LITELLM_URL"),
            gateway_url=_env("MCP_GATEWAY_URL"),
            gateway_token_url=_env("MCP_GATEWAY_TOKEN_URL"),
            gateway_client_id=_env("MCP_GATEWAY_CLIENT_ID"),
            sandbox_namespace=_env("SANDBOX_NAMESPACE", "agent-sandboxes"),
            sandbox_warmpool=_env("SANDBOX_WARMPOOL", "coding-agent-pool"),
            max_run_seconds=int(_env("MAX_RUN_SECONDS", "1800")),
            catalog_backend=_env("CATALOG_BACKEND", "static"),
            catalog_path=_env("CATALOG_PATH", "/etc/agent-platform/catalog.yaml"),
            backstage_url=_env("BACKSTAGE_URL"),
            jira_base_url=_env("JIRA_BASE_URL"),
            jira_repo_field=_env("JIRA_REPO_FIELD"),
            pubsub_topic=_env("PUBSUB_TOPIC"),
            pubsub_subscription=_env("PUBSUB_SUBSCRIPTION"),
            transcripts_bucket=_env("TRANSCRIPTS_BUCKET"),
            firestore_database=_env("FIRESTORE_DATABASE", "(default)"),
            sessions_collection=_env("SESSIONS_COLLECTION", "agent-sessions"),
            worker_concurrency=int(_env("WORKER_CONCURRENCY", "10")),
        )
