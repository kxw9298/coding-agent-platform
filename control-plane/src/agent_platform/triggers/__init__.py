"""Turn inbound webhooks into tasks. Parsing only: no network calls here."""

from .github import parse_github_event
from .jira import parse_jira_event
from .signatures import verify_hmac_sha256

__all__ = ["parse_github_event", "parse_jira_event", "verify_hmac_sha256"]
