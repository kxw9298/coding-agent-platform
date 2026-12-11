"""Jira trigger: adding a label such as ``agent-implement`` starts a run.

Triggering on a *newly added* label (not on every update to a labelled issue)
makes the trigger deliberate and stops edits to the ticket from starting
duplicate runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..errors import RejectedError
from ..models import Task, TaskType, TriggerSource

LABEL_TO_TASK: dict[str, TaskType] = {
    "agent-implement": TaskType.IMPLEMENT_TICKET,
    "agent-tests": TaskType.GENERATE_TESTS,
}

_HANDLED_EVENTS = {"jira:issue_created", "jira:issue_updated"}


def parse_jira_event(
    payload: Mapping[str, Any],
    *,
    repo_field: str | None = None,
    resolve_project: Callable[[str], str | None] | None = None,
) -> Task | None:
    """Return a Task for a trigger event, or None if the event is not a trigger.

    The target repository comes from a custom field on the issue
    (``repo_field``, holding ``org/name``) or, failing that, from the Jira
    project's default repository in the catalog (``resolve_project``). If a
    trigger label was added but no repository can be found, ``RejectedError``
    is raised so the caller can tell the requester.
    """
    if payload.get("webhookEvent") not in _HANDLED_EVENTS:
        return None

    issue = payload.get("issue") or {}
    fields = issue.get("fields") or {}
    key = issue.get("key")
    if not key:
        return None

    added = _labels_added(payload, fields)
    label = next((lbl for lbl in LABEL_TO_TASK if lbl in added), None)
    if label is None:
        return None

    repo = _repo_from_issue(fields, repo_field, resolve_project)
    if not repo:
        raise RejectedError(
            f"{key}: no repository set. Fill in the repository field on the ticket, "
            "or set a default repository for the Jira project in the catalog."
        )

    user = payload.get("user") or {}
    requested_by = user.get("emailAddress") or user.get("accountId") or "unknown"
    description = _plain_text(fields.get("description"))

    return Task(
        # Jira resends the same payload (and timestamp) on retry.
        task_id=f"jira:{key}:{label}:{payload.get('timestamp', '')}",
        task_type=LABEL_TO_TASK[label],
        source=TriggerSource.JIRA,
        repo=repo,
        requested_by=requested_by,
        instructions=description,
        ticket_key=key,
        ticket_summary=fields.get("summary"),
    )


def _labels_added(payload: Mapping[str, Any], fields: Mapping[str, Any]) -> set[str]:
    if payload.get("webhookEvent") == "jira:issue_created":
        return set(fields.get("labels") or [])
    added: set[str] = set()
    for item in (payload.get("changelog") or {}).get("items") or []:
        if item.get("field") != "labels":
            continue
        before = set((item.get("fromString") or "").split())
        after = set((item.get("toString") or "").split())
        added |= after - before
    return added


def _repo_from_issue(
    fields: Mapping[str, Any],
    repo_field: str | None,
    resolve_project: Callable[[str], str | None] | None,
) -> str | None:
    if repo_field:
        value = fields.get(repo_field)
        if isinstance(value, dict):  # single-select custom field
            value = value.get("value")
        if isinstance(value, str) and value.strip().count("/") == 1:
            return value.strip()
    project = (fields.get("project") or {}).get("key")
    if project and resolve_project:
        return resolve_project(project)
    return None


def _plain_text(value: Any) -> str:
    """Flatten a Jira description: plain string (API v2) or ADF document (v3)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text":
                parts.append(node.get("text", ""))
            for child in node.get("content") or []:
                walk(child)
            if node.get("type") in ("paragraph", "heading", "listItem"):
                parts.append("\n")
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return "".join(parts).strip()
