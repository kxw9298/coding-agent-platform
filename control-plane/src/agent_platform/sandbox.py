"""Thin adapter over the Agent Sandbox Python client (kubernetes-sigs/agent-sandbox).

The worker depends on the two small protocols below, not on the client
library, so the client's API churn stays contained here and the worker can be
tested with an in-memory fake.

How a run uses a sandbox:

1. ``claim`` creates a SandboxClaim named after the run. The controller hands
   over a pre-started pod from the warm pool, so this takes seconds.
2. The worker writes the task spec and inputs with ``write`` / ``extract``.
3. ``run`` starts the runner script. Short-lived credentials are passed as
   per-command environment variables, never in the claim spec (which would
   store them in etcd and skip the warm pool).
4. The worker reads the outputs with ``read`` and ``release``s the claim.

The worker connects straight to sandboxd on the pod IP (in-cluster mode), so
long runs are not cut off by the sandbox router's proxy timeout.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

# Paths inside the sandbox, relative to its root (/workspace).
PLATFORM_DIR = ".platform"
TASK_PATH = f"{PLATFORM_DIR}/task.json"
LOCK_PATH = f"{PLATFORM_DIR}/run.lock"
GITHUB_TOKEN_PATH = f"{PLATFORM_DIR}/secrets/github-token"
TRANSCRIPT_IN_PATH = f"{PLATFORM_DIR}/in/transcript.jsonl"
TEAM_PLUGIN_DIR = f"{PLATFORM_DIR}/team-plugin"
RESULT_PATH = f"{PLATFORM_DIR}/out/result.json"
TRANSCRIPT_OUT_PATH = f"{PLATFORM_DIR}/out/transcript.jsonl"

RUNNER_COMMAND = (
    f"/opt/platform/venv/bin/python /opt/platform/runner/run_agent.py --task /workspace/{TASK_PATH}"
)

LABEL_TEAM = "coding-agent/team"
LABEL_RUN = "coding-agent/run"
LABEL_TASK_TYPE = "coding-agent/task-type"


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


class SandboxHandle(Protocol):
    name: str

    def try_lock(self, path: str) -> bool:
        """Create ``path`` only if it does not exist. False means another
        worker already owns this run (a redelivered message)."""

    def write(self, path: str, content: bytes | str) -> None: ...

    def read(self, path: str) -> bytes: ...

    def exists(self, path: str) -> bool: ...

    def extract(self, path: str, archive: bytes) -> None: ...

    def run(self, command: str, *, env: Mapping[str, str], timeout_s: int) -> ExecResult: ...


class SandboxPool(Protocol):
    def claim(self, run_id: str, *, labels: Mapping[str, str], ttl_s: int) -> SandboxHandle: ...

    def release(self, handle: SandboxHandle) -> None: ...

    def count_active(self, labels: Mapping[str, str]) -> int: ...


class AgentSandboxPool:
    """``SandboxPool`` backed by Agent Sandbox warm pools and the sandboxd runtime."""

    def __init__(self, *, namespace: str, warmpool: str, sandboxd_token: str | None = None):
        from k8s_agent_sandbox import SandboxClient, SandboxdInClusterConnectionConfig
        from pydantic import SecretStr

        connection = SandboxdInClusterConnectionConfig(
            mode="in-cluster-pod-ip",
            auth_token=SecretStr(sandboxd_token) if sandboxd_token else None,
        )
        self._client = SandboxClient(connection_config=connection)
        self._namespace = namespace
        self._warmpool = warmpool

    def claim(self, run_id: str, *, labels: Mapping[str, str], ttl_s: int) -> SandboxHandle:
        sandbox = self._client.create_sandbox(
            self._warmpool,
            namespace=self._namespace,
            labels=dict(labels),
            # A fixed name makes claiming idempotent: a redelivered task adopts
            # the claim the first attempt created instead of starting another.
            claim_name=f"run-{run_id}",
            adopt_existing=True,
            # Safety net: the controller deletes the sandbox even if the worker
            # crashes before it calls release().
            shutdown_after_seconds=ttl_s,
        )
        return _AgentSandboxHandle(sandbox)

    def release(self, handle: SandboxHandle) -> None:
        self._client.delete_sandbox(handle.name, namespace=self._namespace)

    def count_active(self, labels: Mapping[str, str]) -> int:
        selector = ",".join(f"{k}={v}" for k, v in labels.items())
        return len(self._client.list_all_sandboxes(self._namespace, label_selector=selector))


class _AgentSandboxHandle:
    def __init__(self, sandbox: Any):
        self._sb = sandbox
        self.name: str = sandbox.claim_name

    def try_lock(self, path: str) -> bool:
        from k8s_agent_sandbox import SandboxRequestError

        try:
            self._sb.files.write(path, b"locked\n", create_only=True)
            return True
        except SandboxRequestError as exc:
            if exc.status_code == 412:  # already exists
                return False
            raise

    def write(self, path: str, content: bytes | str) -> None:
        self._sb.files.write(path, content)

    def read(self, path: str) -> bytes:
        return self._sb.files.read(path)

    def exists(self, path: str) -> bool:
        return self._sb.files.exists(path)

    def extract(self, path: str, archive: bytes) -> None:
        self._sb.files.mkdir(path, parents=True)
        self._sb.files.extract(path, archive)

    def run(self, command: str, *, env: Mapping[str, str], timeout_s: int) -> ExecResult:
        result = self._sb.commands.run(
            command,
            timeout=60,  # wait for the sandbox to respond; extended past command_timeout
            command_timeout=timeout_s,  # sandboxd kills the run after this (exit 124)
            env=dict(env),
        )
        return ExecResult(
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
            timed_out=result.timed_out,
        )
