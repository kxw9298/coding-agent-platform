"""Test doubles for the worker's dependencies."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import pytest

from agent_platform.catalog import StaticCatalog
from agent_platform.credentials import InstallationToken
from agent_platform.models import PullRequest, RunResult, Task
from agent_platform.sandbox import ExecResult
from agent_platform.sessions import InMemorySessionStore, InMemoryTranscriptStore

CATALOG = {
    "teams": {
        "payments": {
            "litellm_team_id": "team-payments",
            "repos": ["acme/payments-api"],
            "max_concurrent_runs": 2,
            "max_run_budget_usd": 4.0,
            "skills_repo": "acme/payments-agent-skills",
            "mcp_servers": ["atlassian"],
        },
        "risk": {
            "litellm_team_id": "team-risk",
            "repos": ["acme/risk-engine"],
            "data_classification": "restricted",
            "enabled_task_types": ["generate_tests"],
        },
    },
    "jira_projects": {"PAY": "acme/payments-api"},
}


@pytest.fixture
def catalog() -> StaticCatalog:
    return StaticCatalog(CATALOG)


class FakeGitHubApp:
    def __init__(self) -> None:
        self.minted: list[tuple[str, dict]] = []
        self.revoked: list[str] = []
        self._n = 0

    def mint_token(self, repo: str, permissions: Mapping[str, str]) -> InstallationToken:
        self._n += 1
        self.minted.append((repo, dict(permissions)))
        return InstallationToken(
            token=f"ghs_{self._n}", expires_at="2099-01-01T00:00:00Z", repo=repo
        )

    def revoke(self, token: InstallationToken | None) -> None:
        if token is not None:
            self.revoked.append(token.token)


@dataclass
class FakeGitHubClient:
    pulls: dict[int, PullRequest] = field(default_factory=dict)
    writers: set[str] = field(default_factory=lambda: {"alice"})
    default: str = "main"

    def default_branch(self, repo: str) -> str:
        return self.default

    def get_pull(self, repo: str, number: int) -> PullRequest:
        return self.pulls[number]

    def has_write_access(self, repo: str, username: str) -> bool:
        return username in self.writers

    def download_tarball(self, repo: str, ref: str) -> bytes:
        return b"fake-tarball"


class FakeLiteLLM:
    def __init__(self) -> None:
        self.minted: list[dict] = []
        self.revoked: list[str] = []

    def mint_run_key(self, **kwargs) -> str:
        self.minted.append(kwargs)
        return f"sk-run-{kwargs['run_id']}"

    def revoke(self, key: str | None) -> None:
        if key:
            self.revoked.append(key)


class FakeGateway:
    def __init__(self) -> None:
        self.minted: list[dict] = []

    def mint(self, *, team: str, servers) -> str:
        self.minted.append({"team": team, "servers": list(servers)})
        return "gw-token"


class FakeSandbox:
    def __init__(self, name: str, on_run: Callable[[FakeSandbox, Mapping[str, str]], ExecResult]):
        self.name = name
        self.files: dict[str, bytes] = {}
        self.extracted: dict[str, bytes] = {}
        self.runs: list[tuple[str, dict]] = []
        self._on_run = on_run

    def try_lock(self, path: str) -> bool:
        if path in self.files:
            return False
        self.files[path] = b"locked\n"
        return True

    def write(self, path: str, content: bytes | str) -> None:
        self.files[path] = content.encode() if isinstance(content, str) else content

    def read(self, path: str) -> bytes:
        return self.files[path]

    def exists(self, path: str) -> bool:
        return path in self.files

    def extract(self, path: str, archive: bytes) -> None:
        self.extracted[path] = archive

    def run(self, command: str, *, env: Mapping[str, str], timeout_s: int) -> ExecResult:
        self.runs.append((command, dict(env)))
        return self._on_run(self, env)


class FakeSandboxPool:
    def __init__(self, on_run: Callable[[FakeSandbox, Mapping[str, str]], ExecResult]):
        self.on_run = on_run
        self.claims: dict[str, FakeSandbox] = {}
        self.labels: dict[str, dict] = {}
        self.released: list[str] = []
        self.active = 0

    def claim(self, run_id: str, *, labels: Mapping[str, str], ttl_s: int) -> FakeSandbox:
        name = f"run-{run_id}"
        if name not in self.claims:  # adopt_existing semantics
            self.claims[name] = FakeSandbox(name, self.on_run)
            self.labels[name] = dict(labels)
        return self.claims[name]

    def release(self, handle: FakeSandbox) -> None:
        self.released.append(handle.name)

    def count_active(self, labels: Mapping[str, str]) -> int:
        return self.active


class RecordingNotifier:
    def __init__(self) -> None:
        self.finished: list[tuple[Task, RunResult]] = []
        self.rejected: list[tuple[Task, str]] = []

    def run_finished(self, task: Task, result: RunResult) -> None:
        self.finished.append((task, result))

    def run_rejected(self, task: Task, reason: str) -> None:
        self.rejected.append((task, reason))


def runner_that_opens_pr(sandbox: FakeSandbox, env: Mapping[str, str]) -> ExecResult:
    """Simulates sandbox/runner/run_agent.py for a successful first run."""
    spec = json.loads(sandbox.files[".platform/task.json"])
    sandbox.files.pop(".platform/secrets/github-token", None)  # the runner deletes it
    sandbox.files[".platform/out/result.json"] = json.dumps(
        {
            "status": "succeeded",
            "summary": "Add idempotency keys to refunds",
            "branch": spec["work_branch"],
            "pr_number": spec["pr_number"] or 42,
            "pr_url": f"https://github.com/{spec['repo']}/pull/{spec['pr_number'] or 42}",
            "session_id": "sess-123",
            "cost_usd": 0.87,
            "num_turns": 31,
        }
    ).encode()
    sandbox.files[".platform/out/transcript.jsonl"] = b'{"type":"user"}\n'
    return ExecResult(exit_code=0, stdout="", stderr="")


@pytest.fixture
def fakes(catalog):
    from agent_platform.worker import WorkerDeps

    gh_client = FakeGitHubClient()
    deps = WorkerDeps(
        catalog=catalog,
        github_app=FakeGitHubApp(),
        github_client=lambda token: gh_client,
        litellm=FakeLiteLLM(),
        gateway=FakeGateway(),
        sandboxes=FakeSandboxPool(runner_that_opens_pr),
        sessions=InMemorySessionStore(),
        transcripts=InMemoryTranscriptStore(),
        notifier=RecordingNotifier(),
    )
    return deps, gh_client
