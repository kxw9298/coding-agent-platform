import json

from fastapi.testclient import TestClient

from agent_platform.api import create_app
from agent_platform.queue import InMemoryQueue

from .test_triggers import jira_update, pr_comment, sign

GH_SECRET = b"gh-secret"
JIRA_SECRET = b"jira-secret"


def make_client(catalog, notified=None):
    queue = InMemoryQueue()
    app = create_app(
        queue=queue,
        catalog=catalog,
        github_webhook_secret=GH_SECRET,
        jira_webhook_secret=JIRA_SECRET,
        notify_jira=(lambda key, text: notified.append((key, text)))
        if notified is not None
        else None,
    )
    return TestClient(app), queue


def test_github_comment_is_queued(catalog):
    client, queue = make_client(catalog)
    body = json.dumps(pr_comment()).encode()
    resp = client.post(
        "/webhooks/github",
        content=body,
        headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": sign(GH_SECRET, body)},
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "queued"
    assert len(queue.tasks) == 1 and queue.tasks[0].pr_number == 42


def test_bad_signature_is_rejected(catalog):
    client, queue = make_client(catalog)
    body = json.dumps(pr_comment()).encode()
    resp = client.post(
        "/webhooks/github",
        content=body,
        headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": sign(b"wrong", body)},
    )
    assert resp.status_code == 401
    assert queue.tasks == []


def test_jira_label_uses_catalog_project_default(catalog):
    client, queue = make_client(catalog)
    body = json.dumps(jira_update()).encode()
    resp = client.post(
        "/webhooks/jira", content=body, headers={"X-Hub-Signature": sign(JIRA_SECRET, body)}
    )
    assert resp.status_code == 202
    assert queue.tasks[0].repo == "acme/payments-api"


def test_jira_without_repo_is_explained_on_the_ticket(catalog):
    notified = []
    client, queue = make_client(catalog, notified)
    payload = jira_update()
    payload["issue"]["fields"]["project"]["key"] = "OPS"  # no default repo in the catalog
    body = json.dumps(payload).encode()
    resp = client.post(
        "/webhooks/jira", content=body, headers={"X-Hub-Signature": sign(JIRA_SECRET, body)}
    )
    assert resp.json()["status"] == "rejected"
    assert queue.tasks == []
    assert notified and notified[0][0] == "PAY-101"


def test_non_json_body_is_a_400(catalog):
    client, _ = make_client(catalog)
    body = b"not json"
    resp = client.post(
        "/webhooks/github",
        content=body,
        headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": sign(GH_SECRET, body)},
    )
    assert resp.status_code == 400
