"""Webhook API: verify, parse, enqueue. Nothing slow happens here.

Run with ``uvicorn agent_platform.api:create_app_from_env --factory``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .catalog import Catalog
from .errors import RejectedError
from .queue import TaskQueue
from .triggers import parse_github_event, parse_jira_event, verify_hmac_sha256

log = logging.getLogger("agent_platform.api")


def create_app(
    *,
    queue: TaskQueue,
    catalog: Catalog,
    github_webhook_secret: bytes,
    jira_webhook_secret: bytes,
    jira_repo_field: str | None = None,
    notify_jira: Callable[[str, str], None] | None = None,
) -> FastAPI:
    app = FastAPI(title="coding-agent-platform", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/webhooks/github", status_code=202)
    async def github_webhook(request: Request) -> dict[str, str]:
        body = await request.body()
        if not verify_hmac_sha256(
            github_webhook_secret, body, request.headers.get("X-Hub-Signature-256")
        ):
            raise HTTPException(status_code=401, detail="bad signature")
        event = request.headers.get("X-GitHub-Event", "")
        if event == "ping":
            return {"status": "pong"}
        task = parse_github_event(event, _json(body))
        if task is None:
            return {"status": "ignored"}
        await run_in_threadpool(queue.publish, task)
        log.info(
            json.dumps({"event": "task_queued", "task_id": task.task_id, "run_id": task.run_id})
        )
        return {"status": "queued", "run_id": task.run_id}

    @app.post("/webhooks/jira", status_code=202)
    async def jira_webhook(request: Request) -> dict[str, str]:
        body = await request.body()
        if not verify_hmac_sha256(
            jira_webhook_secret, body, request.headers.get("X-Hub-Signature")
        ):
            raise HTTPException(status_code=401, detail="bad signature")
        payload = _json(body)

        def parse_and_publish() -> dict[str, str]:
            try:
                task = parse_jira_event(
                    payload,
                    repo_field=jira_repo_field,
                    resolve_project=catalog.repo_for_jira_project,
                )
            except RejectedError as exc:
                key = (payload.get("issue") or {}).get("key")
                if notify_jira and key:
                    notify_jira(key, f"Coding agent: request not run. {exc}")
                return {"status": "rejected", "reason": str(exc)}
            if task is None:
                return {"status": "ignored"}
            queue.publish(task)
            log.info(json.dumps({"event": "task_queued", "task_id": task.task_id}))
            return {"status": "queued", "run_id": task.run_id}

        return await run_in_threadpool(parse_and_publish)

    return app


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="body is not JSON") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="body is not a JSON object")
    return data


def create_app_from_env() -> FastAPI:  # pragma: no cover - wiring only
    import os

    from .catalog import BackstageCatalog, StaticCatalog
    from .config import Settings, read_secret
    from .notify import JiraClient
    from .queue import PubSubQueue

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings.from_env()
    if settings.catalog_backend == "backstage":
        catalog: Catalog = BackstageCatalog(settings.backstage_url, read_secret("BACKSTAGE_TOKEN"))
    else:
        catalog = StaticCatalog.from_file(settings.catalog_path)

    notify_jira = None
    if settings.jira_base_url:
        notify_jira = JiraClient(
            settings.jira_base_url, os.environ["JIRA_EMAIL"], read_secret("JIRA_API_TOKEN")
        ).comment

    return create_app(
        queue=PubSubQueue(settings.pubsub_topic),
        catalog=catalog,
        github_webhook_secret=read_secret("GITHUB_WEBHOOK_SECRET").encode(),
        jira_webhook_secret=read_secret("JIRA_WEBHOOK_SECRET").encode(),
        jira_repo_field=settings.jira_repo_field,
        notify_jira=notify_jira,
    )
