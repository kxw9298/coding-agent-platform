"""Tell the requester what happened, where they asked: on the Jira ticket or the PR."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

import httpx

from .models import RunResult, Task, TriggerSource

log = logging.getLogger(__name__)


class Notifier(Protocol):
    def run_finished(self, task: Task, result: RunResult) -> None: ...

    def run_rejected(self, task: Task, reason: str) -> None: ...


def format_result(task: Task, result: RunResult) -> str:
    if result.status == "succeeded" and result.pr_url:
        verb = "Pushed changes to" if task.pr_number else "Opened draft PR"
        lines = [f"Coding agent: {verb} {result.pr_url}"]
    elif result.status == "no_changes":
        lines = ["Coding agent: finished without changing any files."]
    elif result.status == "timed_out":
        lines = ["Coding agent: the run hit its time limit and was stopped."]
    else:
        lines = ["Coding agent: the run failed."]
    if result.summary:
        lines += ["", result.summary.strip()[:3000]]
    lines += ["", *(f"- Warning: {w}" for w in result.warnings)] if result.warnings else []
    if result.cost_usd is not None:
        lines += ["", f"_Turns: {result.num_turns}, model cost: ${result.cost_usd:.2f}_"]
    return "\n".join(lines)


class LogNotifier:
    def run_finished(self, task: Task, result: RunResult) -> None:
        log.info("run finished task=%s status=%s pr=%s", task.task_id, result.status, result.pr_url)

    def run_rejected(self, task: Task, reason: str) -> None:
        log.info("run rejected task=%s reason=%s", task.task_id, reason)


class RoutingNotifier:
    """Comments on the Jira ticket for Jira triggers and on the PR for GitHub ones."""

    def __init__(
        self,
        *,
        github_comment: Callable[[str, int, str], None],
        jira: JiraClient | None,
    ) -> None:
        self._github_comment = github_comment
        self._jira = jira

    def _send(self, task: Task, text: str) -> None:
        try:
            if task.source is TriggerSource.JIRA and self._jira and task.ticket_key:
                self._jira.comment(task.ticket_key, text)
            elif task.pr_number:
                self._github_comment(task.repo, task.pr_number, text)
            else:
                log.info("no channel to notify for task %s: %s", task.task_id, text)
        except Exception:  # never fail a run because a comment failed
            log.exception("failed to notify for task %s", task.task_id)

    def run_finished(self, task: Task, result: RunResult) -> None:
        self._send(task, format_result(task, result))

    def run_rejected(self, task: Task, reason: str) -> None:
        self._send(task, f"Coding agent: request not run. {reason}")


class JiraClient:
    def __init__(
        self, base_url: str, email: str, api_token: str, *, http: httpx.Client | None = None
    ):
        self._base = base_url.rstrip("/")
        self._auth = (email, api_token)
        self._http = http or httpx.Client(timeout=15)

    def comment(self, issue_key: str, text: str) -> None:
        resp = self._http.post(
            f"{self._base}/rest/api/2/issue/{issue_key}/comment",
            auth=self._auth,
            json={"body": text},
        )
        resp.raise_for_status()
