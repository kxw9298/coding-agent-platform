"""GitHub trigger: a ``/agent <instructions>`` comment on a pull request.

This is how reviewers steer the agent: they leave a comment on the draft PR
and a new run picks it up, resuming the session that opened the PR.

Filtering here is cheap and conservative. The worker still checks, with the
GitHub API, that the commenter has write access to the repository before it
does anything.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..models import Task, TaskType, TriggerSource

COMMAND = "/agent"

# Comment authors whose association with the repo is worth a permission check.
# CONTRIBUTOR, FIRST_TIMER and NONE are dropped without one.
_ASSOCIATIONS_TO_CHECK = {"OWNER", "MEMBER", "COLLABORATOR"}


def parse_github_event(event: str, payload: Mapping[str, Any]) -> Task | None:
    if payload.get("action") != "created":
        return None

    if event == "issue_comment":
        issue = payload.get("issue") or {}
        if "pull_request" not in issue:  # comments on plain issues are ignored
            return None
        pr_number = issue.get("number")
        comment = payload.get("comment") or {}
        context = None
    elif event == "pull_request_review_comment":
        pr_number = (payload.get("pull_request") or {}).get("number")
        comment = payload.get("comment") or {}
        context = {
            "path": comment.get("path"),
            "line": comment.get("line"),
            "diff_hunk": comment.get("diff_hunk"),
        }
    else:
        return None

    body = (comment.get("body") or "").strip()
    if not _is_command(body):
        return None

    author = comment.get("user") or {}
    if author.get("type") == "Bot":  # never react to bots, including ourselves
        return None
    if comment.get("author_association") not in _ASSOCIATIONS_TO_CHECK:
        return None

    repo = (payload.get("repository") or {}).get("full_name")
    if not repo or not pr_number:
        return None

    return Task(
        task_id=f"github:{repo}:comment:{comment.get('id')}",
        task_type=TaskType.ADDRESS_REVIEW,
        source=TriggerSource.GITHUB,
        repo=repo,
        requested_by=author.get("login", "unknown"),
        instructions=body[len(COMMAND) :].strip(),
        pr_number=int(pr_number),
        comment_context=context,
    )


def _is_command(body: str) -> bool:
    if not body.startswith(COMMAND):
        return False
    rest = body[len(COMMAND) :]
    return rest == "" or rest[0].isspace()  # "/agent", not "/agentfoo"
