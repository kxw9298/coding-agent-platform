"""Core data types shared by the API, the worker and the sandbox runner."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class TaskType(StrEnum):
    """What the agent is asked to do. Each type maps to a skill in the sandbox."""

    IMPLEMENT_TICKET = "implement_ticket"
    GENERATE_TESTS = "generate_tests"
    ADDRESS_REVIEW = "address_review"


class TriggerSource(StrEnum):
    JIRA = "jira"
    GITHUB = "github"


class DataClassification(StrEnum):
    """Decides which models may see a repository's code."""

    INTERNAL = "internal"
    RESTRICTED = "restricted"  # self-hosted models only


@dataclass(frozen=True)
class Task:
    """One unit of work, as published to the queue.

    ``task_id`` is derived from the source event (Jira webhook, GitHub comment
    id), so a redelivered event maps to the same task and the same run.
    """

    task_id: str
    task_type: TaskType
    source: TriggerSource
    repo: str  # "org/name"
    requested_by: str  # human identity, recorded for audit
    instructions: str = ""  # untrusted free text (ticket description or comment)
    ticket_key: str | None = None
    ticket_summary: str | None = None
    pr_number: int | None = None
    comment_context: dict[str, Any] | None = None  # file/line for inline review comments

    @property
    def run_id(self) -> str:
        """Deterministic, DNS-safe id used for the sandbox claim and audit logs."""
        return hashlib.sha256(self.task_id.encode()).hexdigest()[:16]

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, raw: str | bytes) -> Task:
        data = json.loads(raw)
        data["task_type"] = TaskType(data["task_type"])
        data["source"] = TriggerSource(data["source"])
        return cls(**data)


@dataclass(frozen=True)
class Team:
    """A team onboarded to the platform, as described by the service catalog."""

    name: str
    litellm_team_id: str
    repos: frozenset[str] = field(default_factory=frozenset)
    enabled_task_types: frozenset[TaskType] = frozenset(TaskType)
    data_classification: DataClassification = DataClassification.INTERNAL
    max_concurrent_runs: int = 3
    max_run_budget_usd: float = 5.0
    max_turns: int = 80
    skills_repo: str | None = None  # "org/name" of the team's Claude Code plugin
    skills_ref: str = "main"
    mcp_servers: tuple[str, ...] = ()


@dataclass(frozen=True)
class PullRequest:
    number: int
    state: str
    head_ref: str
    head_repo: str  # "org/name" of the head branch's repository
    base_ref: str
    draft: bool = False


@dataclass
class RunResult:
    """What the sandbox runner reports back in ``.platform/out/result.json``."""

    status: str  # succeeded | no_changes | failed | timed_out
    summary: str = ""
    branch: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    commit_sha: str | None = None
    session_id: str | None = None
    cost_usd: float | None = None
    num_turns: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("succeeded", "no_changes")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunResult:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})
