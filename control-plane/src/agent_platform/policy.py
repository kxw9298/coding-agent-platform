"""Platform rules, kept in one place so they are easy to review and test."""

from __future__ import annotations

from .errors import CapacityExceededError, RejectedError
from .models import DataClassification, PullRequest, Task, TaskType, Team

# GitHub App permissions per credential. The write token is what the sandbox
# runner uses to push a branch and open a draft PR. It deliberately has no
# "workflows" permission, so a run can never change CI definitions, and the
# App is never allowed to bypass branch protection, so it can never merge.
GITHUB_READ_PERMISSIONS = {"contents": "read", "pull_requests": "read"}
GITHUB_WRITE_PERMISSIONS = {"contents": "write", "pull_requests": "write"}

# LiteLLM model aliases. The gateway maps each alias to a provider model
# (Claude on Anthropic or Vertex AI, or a self-hosted model on vLLM), so
# changing models is a gateway config change, not a platform release.
MODEL_FRONTIER = "agent-frontier"
MODEL_STANDARD = "agent-standard"
MODEL_SELF_HOSTED = "agent-self-hosted"

_MODEL_BY_TASK = {
    TaskType.IMPLEMENT_TICKET: MODEL_FRONTIER,
    TaskType.GENERATE_TESTS: MODEL_STANDARD,
    TaskType.ADDRESS_REVIEW: MODEL_STANDARD,
}


def select_model(task_type: TaskType, team: Team) -> str:
    """Route by task type; restricted code only ever goes to self-hosted models."""
    if team.data_classification is DataClassification.RESTRICTED:
        return MODEL_SELF_HOSTED
    return _MODEL_BY_TASK[task_type]


def check_task_allowed(task: Task, team: Team) -> None:
    if task.task_type not in team.enabled_task_types:
        raise RejectedError(
            f"{task.task_type.value} is not enabled for team {team.name}. "
            "Ask the team to enable it in the service catalog."
        )


def check_pull_request(task: Task, pr: PullRequest) -> None:
    """Only follow up on open PRs whose branch lives in the same repository.

    Running on a fork's branch would mean pushing the agent's changes into a
    repository the App does not control, and taking instructions from code
    written outside the organization.
    """
    if pr.state != "open":
        raise RejectedError(f"PR #{pr.number} is {pr.state}; the agent only works on open PRs.")
    if pr.head_repo != task.repo:
        raise RejectedError(f"PR #{pr.number} comes from a fork; the agent does not run on forks.")


def check_capacity(active_runs: int, team: Team) -> None:
    if active_runs >= team.max_concurrent_runs:
        raise CapacityExceededError(
            f"team {team.name} has {active_runs} runs in flight (limit {team.max_concurrent_runs})"
        )


def work_branch(task: Task) -> str:
    """Branch for a new PR. Follow-up runs reuse the PR's own branch."""
    stem = (task.ticket_key or task.task_type.value).lower().replace("_", "-")
    return f"agent/{stem}-{task.run_id[:8]}"
