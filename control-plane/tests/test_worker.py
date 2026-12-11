import json

import pytest

from agent_platform import policy
from agent_platform.errors import CapacityExceededError
from agent_platform.models import PullRequest, Task, TaskType, TriggerSource
from agent_platform.sandbox import ExecResult
from agent_platform.sessions import SessionRecord
from agent_platform.worker import Worker, WorkerConfig

CONFIG = WorkerConfig(
    gateway_url="https://mcp.acme.internal", jira_base_url="https://acme.atlassian.net"
)

JIRA_TASK = Task(
    task_id="jira:PAY-101:agent-implement:1765400000000",
    task_type=TaskType.IMPLEMENT_TICKET,
    source=TriggerSource.JIRA,
    repo="acme/payments-api",
    requested_by="alice@acme.com",
    instructions="Retries create duplicate refunds.",
    ticket_key="PAY-101",
    ticket_summary="Refunds should be idempotent",
)

REVIEW_TASK = Task(
    task_id="github:acme/payments-api:comment:9001",
    task_type=TaskType.ADDRESS_REVIEW,
    source=TriggerSource.GITHUB,
    repo="acme/payments-api",
    requested_by="alice",
    instructions="please add a test for the 409 case",
    pr_number=42,
)


def test_first_run_opens_pr_and_saves_session(fakes):
    deps, _ = fakes
    result = Worker(deps, CONFIG).handle(JIRA_TASK)

    assert result.status == "succeeded" and result.pr_number == 42
    sandbox = deps.sandboxes.claims[f"run-{JIRA_TASK.run_id}"]

    # The spec the runner gets: no secrets, the right branches and model.
    spec = json.loads(sandbox.files[".platform/task.json"])
    assert spec["base_branch"] == "main"
    assert spec["work_branch"].startswith("agent/pay-101-")
    assert spec["model"] == policy.MODEL_FRONTIER
    assert spec["ticket"]["url"] == "https://acme.atlassian.net/browse/PAY-101"
    assert spec["mcp"] == {"gateway_url": "https://mcp.acme.internal", "servers": ["atlassian"]}
    assert "ghs_" not in json.dumps(spec)

    # Credentials reach the runner per command, not via the spec.
    command, env = sandbox.runs[0]
    assert env["ANTHROPIC_AUTH_TOKEN"] == f"sk-run-{JIRA_TASK.run_id}"
    assert env["MCP_GATEWAY_TOKEN"] == "gw-token"

    # The team's skills plugin was fetched with its own read-only token.
    assert sandbox.extracted[".platform/team-plugin"] == b"fake-tarball"
    assert ("acme/payments-agent-skills", {"contents": "read"}) in deps.github_app.minted

    # Session saved under the new PR, so a later /agent comment can resume it.
    record = deps.sessions.get("acme/payments-api", 42)
    assert record.session_id == "sess-123"
    assert deps.transcripts.load(record.transcript_uri) == b'{"type":"user"}\n'

    # Everything is cleaned up.
    assert deps.sandboxes.released == [sandbox.name]
    minted = {f"ghs_{i + 1}" for i in range(len(deps.github_app.minted))}
    assert set(deps.github_app.revoked) == minted
    assert deps.litellm.revoked == [f"sk-run-{JIRA_TASK.run_id}"]
    assert deps.notifier.finished[0][1].pr_url.endswith("/pull/42")


def test_write_token_has_no_workflow_or_admin_scope(fakes):
    deps, _ = fakes
    Worker(deps, CONFIG).handle(JIRA_TASK)
    write = [p for repo, p in deps.github_app.minted if p.get("contents") == "write"]
    assert write == [{"contents": "write", "pull_requests": "write"}]


def test_review_comment_resumes_session(fakes):
    deps, gh = fakes
    gh.pulls[42] = PullRequest(42, "open", "agent/pay-101-abcd1234", "acme/payments-api", "main")
    uri = deps.transcripts.save("sess-123", b"previous transcript")
    deps.sessions.put(
        SessionRecord(
            "acme/payments-api", 42, "sess-123", "agent/pay-101-abcd1234", uri, "payments", "r1"
        )
    )

    result = Worker(deps, CONFIG).handle(REVIEW_TASK)

    sandbox = deps.sandboxes.claims[f"run-{REVIEW_TASK.run_id}"]
    spec = json.loads(sandbox.files[".platform/task.json"])
    assert spec["resume_session_id"] == "sess-123"
    assert spec["work_branch"] == "agent/pay-101-abcd1234"
    assert spec["open_pull_request"] is False
    assert spec["model"] == policy.MODEL_STANDARD
    assert sandbox.files[".platform/in/transcript.jsonl"] == b"previous transcript"
    assert result.status == "succeeded"


def test_commenter_without_write_access_is_rejected(fakes):
    deps, gh = fakes
    gh.pulls[42] = PullRequest(42, "open", "agent/x", "acme/payments-api", "main")
    task = Task(**{**REVIEW_TASK.__dict__, "requested_by": "mallory", "task_id": "github:x:1"})

    assert Worker(deps, CONFIG).handle(task) is None
    assert "write access" in deps.notifier.rejected[0][1]
    assert deps.sandboxes.claims == {}  # no sandbox, no write token
    assert all(p != policy.GITHUB_WRITE_PERMISSIONS for _, p in deps.github_app.minted)


def test_repo_not_onboarded_is_rejected(fakes):
    deps, _ = fakes
    task = Task(**{**JIRA_TASK.__dict__, "repo": "acme/unknown"})
    assert Worker(deps, CONFIG).handle(task) is None
    assert "not onboarded" in deps.notifier.rejected[0][1]


def test_capacity_raises_for_retry(fakes):
    deps, _ = fakes
    deps.sandboxes.active = 2
    with pytest.raises(CapacityExceededError):
        Worker(deps, CONFIG).handle(JIRA_TASK)
    assert deps.github_app.minted == []


def test_redelivered_task_does_not_run_twice(fakes):
    deps, _ = fakes
    worker = Worker(deps, CONFIG)
    # First attempt still running: its claim exists and holds the lock.
    sandbox = deps.sandboxes.claim(JIRA_TASK.run_id, labels={}, ttl_s=60)
    sandbox.try_lock(".platform/run.lock")

    assert worker.handle(JIRA_TASK) is None
    assert sandbox.runs == []
    assert deps.sandboxes.released == []  # the owner releases it, not us
    assert deps.litellm.revoked  # but our own credentials are revoked


def test_runner_crash_is_reported_as_failure_and_cleaned_up(fakes):
    deps, _ = fakes
    deps.sandboxes.on_run = lambda sb, env: ExecResult(1, "", "Traceback: boom")

    result = Worker(deps, CONFIG).handle(JIRA_TASK)

    assert result.status == "failed" and "boom" in result.summary
    assert deps.sandboxes.released and deps.litellm.revoked
    assert deps.sessions.get("acme/payments-api", 42) is None


def test_timeout_is_reported(fakes):
    deps, _ = fakes
    deps.sandboxes.on_run = lambda sb, env: ExecResult(124, "", "", timed_out=True)
    assert Worker(deps, CONFIG).handle(JIRA_TASK).status == "timed_out"


def test_restricted_team_uses_self_hosted_model(fakes):
    deps, _ = fakes
    task = Task(
        **{
            **JIRA_TASK.__dict__,
            "repo": "acme/risk-engine",
            "task_type": TaskType.GENERATE_TESTS,
            "task_id": "jira:RISK-1:agent-tests:1",
        }
    )
    Worker(deps, CONFIG).handle(task)
    assert deps.litellm.minted[-1]["models"] == [policy.MODEL_SELF_HOSTED]


def test_lost_sandbox_mid_run_is_reported_not_retried(fakes):
    deps, _ = fakes

    def preempted(sandbox, env):
        raise ConnectionError("pod deleted")

    deps.sandboxes.on_run = preempted
    result = Worker(deps, CONFIG).handle(JIRA_TASK)

    assert result.status == "failed" and "Lost the sandbox" in result.summary
    assert deps.notifier.finished and deps.sandboxes.released and deps.litellm.revoked


def test_claim_failure_is_retryable_and_revokes_credentials(fakes):
    from agent_platform.errors import RetryableError

    deps, _ = fakes

    def no_capacity(run_id, *, labels, ttl_s):
        raise TimeoutError("warm pool empty and no nodes")

    deps.sandboxes.claim = no_capacity
    with pytest.raises(RetryableError, match="claim"):
        Worker(deps, CONFIG).handle(JIRA_TASK)
    assert deps.litellm.revoked
    write_tokens = [p for _, p in deps.github_app.minted if p == policy.GITHUB_WRITE_PERMISSIONS]
    assert len(write_tokens) == 1 and len(deps.github_app.revoked) == len(deps.github_app.minted)
    assert deps.notifier.finished == []


def test_sandbox_gone_after_run_is_still_reported(fakes):
    deps, _ = fakes

    def run_then_vanish(sandbox, env):
        def gone(path):
            raise ConnectionError("sandbox deleted")

        sandbox.exists = gone
        sandbox.read = gone
        return ExecResult(-1, "", "connection reset")

    deps.sandboxes.on_run = run_then_vanish
    result = Worker(deps, CONFIG).handle(JIRA_TASK)
    assert result.status == "failed" and deps.notifier.finished
