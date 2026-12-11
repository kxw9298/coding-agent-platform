"""The worker: one queue message in, one agent run out.

For each task the worker:

1. Resolves the owning team from the catalog and applies policy.
2. Runs read-only preflight checks against GitHub (PR state, fork check,
   commenter's write access) and fetches the team's skills plugin.
3. Mints short-lived credentials: a GitHub token for this one repo, a LiteLLM
   key for this run, and a team-scoped MCP gateway token.
4. Claims a sandbox from the warm pool, writes the task spec and inputs into
   it, and starts the runner.
5. Reads the result, saves the session transcript so a later ``/agent``
   comment can resume it, reports back, then releases the sandbox and revokes
   every credential, whatever happened.

The worker is a plain Deployment. It holds no state, so any replica can pick
up any message.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import policy
from .catalog import BackstageCatalog, Catalog, StaticCatalog
from .config import Settings, read_secret
from .credentials import GatewayTokens, GitHubApp, InstallationToken, LiteLLMKeys
from .errors import RejectedError, RetryableError
from .github_api import GitHubClient
from .models import PullRequest, RunResult, Task, TaskType, Team, TriggerSource
from .notify import JiraClient, Notifier, RoutingNotifier
from .sandbox import (
    GITHUB_TOKEN_PATH,
    LABEL_RUN,
    LABEL_TASK_TYPE,
    LABEL_TEAM,
    LOCK_PATH,
    RESULT_PATH,
    RUNNER_COMMAND,
    TASK_PATH,
    TEAM_PLUGIN_DIR,
    TRANSCRIPT_IN_PATH,
    TRANSCRIPT_OUT_PATH,
    ExecResult,
    SandboxHandle,
    SandboxPool,
)
from .sessions import SessionRecord, SessionStore, TranscriptStore

log = logging.getLogger("agent_platform.worker")


@dataclass
class WorkerDeps:
    catalog: Catalog
    github_app: GitHubApp
    github_client: Callable[[str], GitHubClient]  # installation token -> client
    litellm: LiteLLMKeys
    gateway: GatewayTokens | None
    sandboxes: SandboxPool
    sessions: SessionStore
    transcripts: TranscriptStore
    notifier: Notifier


@dataclass(frozen=True)
class WorkerConfig:
    max_run_seconds: int = 1800
    github_url: str = "https://github.com"
    github_api_url: str = "https://api.github.com"
    gateway_url: str | None = None
    jira_base_url: str | None = None
    git_author_name: str = "coding-agent[bot]"
    git_author_email: str = "coding-agent[bot]@users.noreply.github.com"


@dataclass
class Preflight:
    base_branch: str
    work_branch: str
    pull_request: PullRequest | None
    session: SessionRecord | None
    skills_tarball: bytes | None


class Worker:
    def __init__(self, deps: WorkerDeps, config: WorkerConfig):
        self._d = deps
        self._c = config

    # ------------------------------------------------------------------ public

    def handle(self, task: Task) -> RunResult | None:
        """Run one task. Raises ``RetryableError`` for the queue to retry."""
        started = time.monotonic()
        audit: dict[str, Any] = {
            "run_id": task.run_id,
            "task_id": task.task_id,
            "task_type": task.task_type.value,
            "repo": task.repo,
            "requested_by": task.requested_by,
            "source": task.source.value,
        }
        try:
            team = self._d.catalog.team_for_repo(task.repo)
            if team is None:
                raise RejectedError(f"{task.repo} is not onboarded to the coding agent platform.")
            audit["team"] = team.name
            policy.check_task_allowed(task, team)
            policy.check_capacity(self._d.sandboxes.count_active({LABEL_TEAM: team.name}), team)
            preflight = self._preflight(task, team)
            result = self._execute(task, team, preflight)
        except RejectedError as exc:
            _audit("run_rejected", audit, reason=str(exc))
            self._d.notifier.run_rejected(task, str(exc))
            return None

        if result is None:  # another worker already owns this run
            _audit("run_duplicate", audit)
            return None
        _audit(
            "run_finished",
            audit,
            status=result.status,
            pr_url=result.pr_url,
            cost_usd=result.cost_usd,
            num_turns=result.num_turns,
            duration_s=round(time.monotonic() - started, 1),
        )
        self._d.notifier.run_finished(task, result)
        return result

    # ----------------------------------------------------------------- stages

    def _preflight(self, task: Task, team: Team) -> Preflight:
        app = self._d.github_app
        read_token = app.mint_token(task.repo, policy.GITHUB_READ_PERMISSIONS)
        try:
            gh = self._d.github_client(read_token.token)
            pull_request = None
            if task.task_type is TaskType.ADDRESS_REVIEW:
                if task.pr_number is None:
                    raise RejectedError("a review follow-up needs a pull request number.")
                pull_request = gh.get_pull(task.repo, task.pr_number)
                policy.check_pull_request(task, pull_request)
                if task.source is TriggerSource.GITHUB and not gh.has_write_access(
                    task.repo, task.requested_by
                ):
                    raise RejectedError(
                        f"@{task.requested_by} needs write access to {task.repo} "
                        "to steer the agent."
                    )
                base_branch, work_branch = pull_request.base_ref, pull_request.head_ref
            else:
                base_branch = gh.default_branch(task.repo)
                work_branch = policy.work_branch(task)
        finally:
            app.revoke(read_token)

        skills = None
        if team.skills_repo:
            skills_token = app.mint_token(team.skills_repo, {"contents": "read"})
            try:
                skills = self._d.github_client(skills_token.token).download_tarball(
                    team.skills_repo, team.skills_ref
                )
            finally:
                app.revoke(skills_token)

        session = self._d.sessions.get(task.repo, task.pr_number) if task.pr_number else None
        return Preflight(base_branch, work_branch, pull_request, session, skills)

    def _execute(self, task: Task, team: Team, pre: Preflight) -> RunResult | None:
        model = policy.select_model(task.task_type, team)
        write_token: InstallationToken | None = None
        llm_key: str | None = None
        try:
            write_token = self._d.github_app.mint_token(task.repo, policy.GITHUB_WRITE_PERMISSIONS)
            llm_key = self._d.litellm.mint_run_key(
                team_id=team.litellm_team_id,
                run_id=task.run_id,
                models=[model],
                max_budget_usd=team.max_run_budget_usd,
                metadata={
                    "team": team.name,
                    "repo": task.repo,
                    "task_type": task.task_type.value,
                    "requested_by": task.requested_by,
                },
            )
            gateway_token = None
            if self._d.gateway and self._c.gateway_url and team.mcp_servers:
                gateway_token = self._d.gateway.mint(team=team.name, servers=team.mcp_servers)

            try:
                sandbox = self._d.sandboxes.claim(
                    task.run_id,
                    labels={
                        LABEL_TEAM: team.name,
                        LABEL_RUN: task.run_id,
                        LABEL_TASK_TYPE: task.task_type.value,
                    },
                    ttl_s=self._c.max_run_seconds + 900,
                )
            except Exception as exc:  # nothing has run yet, so a retry is safe
                raise RetryableError(f"could not claim a sandbox: {exc}") from exc

            owns_sandbox = False
            try:
                try:
                    if not sandbox.try_lock(LOCK_PATH):
                        # A redelivered message adopted a claim that another worker
                        # is still running. Leave it alone: that worker reports and
                        # cleans up.
                        return None
                    owns_sandbox = True
                    self._stage_inputs(sandbox, task, team, pre, model, write_token.token)
                except Exception as exc:  # still before the agent starts: retry
                    raise RetryableError(f"could not prepare sandbox: {exc}") from exc

                env = {"ANTHROPIC_AUTH_TOKEN": llm_key}
                if gateway_token:
                    env["MCP_GATEWAY_TOKEN"] = gateway_token
                # From here on the agent may have spent tokens or pushed, so a
                # failure is reported, never retried automatically.
                try:
                    executed = sandbox.run(
                        RUNNER_COMMAND, env=env, timeout_s=self._c.max_run_seconds
                    )
                except Exception as exc:  # e.g. the Spot node was preempted
                    log.exception("lost the sandbox during run %s", task.run_id)
                    executed = ExecResult(
                        exit_code=-1, stdout="", stderr=f"Lost the sandbox: {exc}"
                    )

                result = _collect_result(sandbox, executed)
                self._save_session(task, team, pre, sandbox, result)
                return result
            finally:
                if owns_sandbox:
                    self._release(sandbox)
        finally:
            self._d.github_app.revoke(write_token)
            self._d.litellm.revoke(llm_key)

    def _stage_inputs(
        self,
        sandbox: SandboxHandle,
        task: Task,
        team: Team,
        pre: Preflight,
        model: str,
        github_token: str,
    ) -> None:
        spec = build_run_spec(task, team, pre, model, self._c)
        sandbox.write(TASK_PATH, json.dumps(spec, indent=2))
        # The runner reads this file and deletes it before the agent starts.
        sandbox.write(GITHUB_TOKEN_PATH, github_token)
        if pre.session:
            sandbox.write(TRANSCRIPT_IN_PATH, self._d.transcripts.load(pre.session.transcript_uri))
        if pre.skills_tarball:
            sandbox.extract(TEAM_PLUGIN_DIR, pre.skills_tarball)

    def _save_session(
        self, task: Task, team: Team, pre: Preflight, sandbox: SandboxHandle, result: RunResult
    ) -> None:
        pr_number = result.pr_number or task.pr_number
        if not (result.session_id and pr_number):
            return
        try:
            if not sandbox.exists(TRANSCRIPT_OUT_PATH):
                return
            uri = self._d.transcripts.save(result.session_id, sandbox.read(TRANSCRIPT_OUT_PATH))
            self._d.sessions.put(
                SessionRecord(
                    repo=task.repo,
                    pr_number=pr_number,
                    session_id=result.session_id,
                    branch=result.branch or pre.work_branch,
                    transcript_uri=uri,
                    team=team.name,
                    last_run_id=task.run_id,
                )
            )
        except Exception:  # a lost transcript only means the next run starts fresh
            log.exception("could not save session for run %s", task.run_id)

    def _release(self, sandbox: SandboxHandle) -> None:
        try:
            self._d.sandboxes.release(sandbox)
        except Exception:  # the claim's shutdown timer deletes it anyway
            log.exception("could not release sandbox %s", sandbox.name)


def build_run_spec(
    task: Task, team: Team, pre: Preflight, model: str, config: WorkerConfig
) -> dict[str, Any]:
    """The task spec the runner reads. It holds no secrets."""
    ticket = None
    if task.ticket_key:
        ticket = {
            "key": task.ticket_key,
            "summary": task.ticket_summary,
            "url": f"{config.jira_base_url.rstrip('/')}/browse/{task.ticket_key}"
            if config.jira_base_url
            else None,
        }
    mcp = None
    if config.gateway_url and team.mcp_servers:
        mcp = {"gateway_url": config.gateway_url, "servers": list(team.mcp_servers)}
    return {
        "version": 1,
        "run_id": task.run_id,
        "task_type": task.task_type.value,
        "repo": task.repo,
        "github_url": config.github_url,
        "github_api_url": config.github_api_url,
        "base_branch": pre.base_branch,
        "work_branch": pre.work_branch,
        "pr_number": task.pr_number,
        "open_pull_request": task.pr_number is None,
        "ticket": ticket,
        "instructions": task.instructions,
        "comment_context": task.comment_context,
        "requested_by": task.requested_by,
        "team": team.name,
        "model": model,
        "limits": {"max_turns": team.max_turns, "max_budget_usd": team.max_run_budget_usd},
        "resume_session_id": pre.session.session_id if pre.session else None,
        "team_plugin_dir": f"/workspace/{TEAM_PLUGIN_DIR}" if pre.skills_tarball else None,
        "mcp": mcp,
        "git": {"author_name": config.git_author_name, "author_email": config.git_author_email},
    }


def _collect_result(sandbox: SandboxHandle, executed: ExecResult) -> RunResult:
    """Never raises: once the agent has run, every outcome is reported, not retried."""
    try:
        raw = sandbox.read(RESULT_PATH) if sandbox.exists(RESULT_PATH) else None
    except Exception:  # the sandbox is gone
        raw = None
    if raw is not None:
        try:
            result = RunResult.from_dict(json.loads(raw))
        except (ValueError, TypeError):
            result = RunResult(status="failed", summary="The runner wrote an unreadable result.")
    else:
        result = RunResult(
            status="failed",
            summary="The runner exited without a result.\n\n" + _tail(executed.stderr),
        )
    if executed.timed_out and result.status != "succeeded":
        result.status = "timed_out"
    return result


def _tail(text: str, limit: int = 1500) -> str:
    return text[-limit:] if text else ""


def _audit(event: str, base: dict[str, Any], **fields: Any) -> None:
    """One JSON line per decision. Cloud Logging turns these into log-based metrics."""
    log.info(json.dumps({"event": event, **base, **fields}, default=str))


# --------------------------------------------------------------------- wiring


def build_worker(settings: Settings) -> Worker:  # pragma: no cover - wiring only
    import os

    from .sandbox import AgentSandboxPool
    from .sessions import FirestoreSessionStore, GcsTranscriptStore

    if settings.catalog_backend == "backstage":
        catalog: Catalog = BackstageCatalog(settings.backstage_url, read_secret("BACKSTAGE_TOKEN"))
    else:
        catalog = StaticCatalog.from_file(settings.catalog_path)

    app = GitHubApp(
        settings.github_app_id,
        read_secret("GITHUB_APP_PRIVATE_KEY"),
        api_url=settings.github_api_url,
    )

    def github_client(token: str) -> GitHubClient:
        return GitHubClient(token, api_url=settings.github_api_url)

    def github_comment(repo: str, number: int, text: str) -> None:
        token = app.mint_token(repo, {"pull_requests": "write"})
        try:
            github_client(token.token).comment_on_issue(repo, number, text)
        finally:
            app.revoke(token)

    gateway = None
    if settings.gateway_token_url and settings.gateway_client_id:
        gateway = GatewayTokens(
            settings.gateway_token_url,
            settings.gateway_client_id,
            read_secret("MCP_GATEWAY_CLIENT_SECRET"),
        )

    jira = None
    if settings.jira_base_url:
        jira = JiraClient(
            settings.jira_base_url, os.environ["JIRA_EMAIL"], read_secret("JIRA_API_TOKEN")
        )

    deps = WorkerDeps(
        catalog=catalog,
        github_app=app,
        github_client=github_client,
        litellm=LiteLLMKeys(settings.litellm_url, read_secret("LITELLM_MASTER_KEY")),
        gateway=gateway,
        sandboxes=AgentSandboxPool(
            namespace=settings.sandbox_namespace,
            warmpool=settings.sandbox_warmpool,
            sandboxd_token=read_secret("SANDBOXD_TOKEN", required=False),
        ),
        sessions=FirestoreSessionStore(
            settings.sessions_collection, database=settings.firestore_database
        ),
        transcripts=GcsTranscriptStore(settings.transcripts_bucket),
        notifier=RoutingNotifier(github_comment=github_comment, jira=jira),
    )
    config = WorkerConfig(
        max_run_seconds=settings.max_run_seconds,
        github_url=settings.github_url,
        github_api_url=settings.github_api_url,
        gateway_url=settings.gateway_url,
        jira_base_url=settings.jira_base_url,
        git_author_name=settings.git_author_name,
        git_author_email=settings.git_author_email,
    )
    return Worker(deps, config)


def main() -> None:  # pragma: no cover - process entry point
    from .queue import PubSubQueue

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings.from_env()
    worker = build_worker(settings)
    queue = PubSubQueue(settings.pubsub_topic or "", settings.pubsub_subscription)
    queue.consume(worker.handle, max_concurrent=settings.worker_concurrency)


if __name__ == "__main__":  # pragma: no cover
    main()
