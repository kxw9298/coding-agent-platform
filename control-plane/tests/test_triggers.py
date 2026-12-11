import hashlib
import hmac

import pytest

from agent_platform.errors import RejectedError
from agent_platform.models import TaskType, TriggerSource
from agent_platform.triggers import parse_github_event, parse_jira_event, verify_hmac_sha256


def sign(secret: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


class TestSignatures:
    def test_valid_signature(self):
        assert verify_hmac_sha256(b"s3cret", b"{}", sign(b"s3cret", b"{}"))

    @pytest.mark.parametrize(
        "header", [None, "", "sha1=abc", "sha256=deadbeef", sign(b"other", b"{}")]
    )
    def test_invalid_signature(self, header):
        assert not verify_hmac_sha256(b"s3cret", b"{}", header)

    def test_empty_secret_never_verifies(self):
        assert not verify_hmac_sha256(b"", b"{}", sign(b"", b"{}"))


def jira_update(added_label="agent-implement", before="backend", repo_field_value=None):
    fields = {
        "summary": "Refunds should be idempotent",
        "description": "Retries create duplicate refunds.",
        "labels": ["backend", added_label],
        "project": {"key": "PAY"},
    }
    if repo_field_value is not None:
        fields["customfield_10123"] = repo_field_value
    return {
        "webhookEvent": "jira:issue_updated",
        "timestamp": 1765400000000,
        "user": {"emailAddress": "alice@acme.com"},
        "issue": {"key": "PAY-101", "fields": fields},
        "changelog": {
            "items": [
                {"field": "labels", "fromString": before, "toString": f"{before} {added_label}"}
            ]
        },
    }


class TestJira:
    def test_label_added_creates_task(self):
        task = parse_jira_event(jira_update(), resolve_project={"PAY": "acme/payments-api"}.get)
        assert task.task_type is TaskType.IMPLEMENT_TICKET
        assert task.source is TriggerSource.JIRA
        assert task.repo == "acme/payments-api"
        assert task.ticket_key == "PAY-101"
        assert task.requested_by == "alice@acme.com"
        assert task.instructions == "Retries create duplicate refunds."

    def test_custom_field_wins_over_project_default(self):
        payload = jira_update(repo_field_value={"value": "acme/refunds"})
        task = parse_jira_event(
            payload,
            repo_field="customfield_10123",
            resolve_project={"PAY": "acme/payments-api"}.get,
        )
        assert task.repo == "acme/refunds"

    def test_label_already_present_is_not_a_trigger(self):
        payload = jira_update(before="backend agent-implement")
        assert parse_jira_event(payload, resolve_project={"PAY": "x/y"}.get) is None

    def test_unrelated_label_is_ignored(self):
        payload = jira_update(added_label="needs-design")
        assert parse_jira_event(payload, resolve_project={"PAY": "x/y"}.get) is None

    def test_tests_label_maps_to_generate_tests(self):
        task = parse_jira_event(jira_update("agent-tests"), resolve_project={"PAY": "x/y"}.get)
        assert task.task_type is TaskType.GENERATE_TESTS

    def test_missing_repo_is_rejected_with_a_reason(self):
        with pytest.raises(RejectedError, match="no repository"):
            parse_jira_event(jira_update(), resolve_project={}.get)

    def test_same_delivery_gives_same_task_id(self):
        a = parse_jira_event(jira_update(), resolve_project={"PAY": "x/y"}.get)
        b = parse_jira_event(jira_update(), resolve_project={"PAY": "x/y"}.get)
        assert a.task_id == b.task_id and a.run_id == b.run_id

    def test_adf_description_is_flattened(self):
        payload = jira_update()
        payload["issue"]["fields"]["description"] = {
            "type": "doc",
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "Line one."}]},
                {"type": "paragraph", "content": [{"type": "text", "text": "Line two."}]},
            ],
        }
        task = parse_jira_event(payload, resolve_project={"PAY": "x/y"}.get)
        assert task.instructions == "Line one.\nLine two."


def pr_comment(body="/agent please add a test for the 409 case", association="MEMBER", **kw):
    payload = {
        "action": "created",
        "repository": {"full_name": "acme/payments-api"},
        "issue": {"number": 42, "pull_request": {"url": "..."}},
        "comment": {
            "id": 9001,
            "body": body,
            "author_association": association,
            "user": {"login": "alice", "type": "User"},
        },
    }
    payload.update(kw)
    return payload


class TestGitHub:
    def test_agent_comment_on_pr_creates_review_task(self):
        task = parse_github_event("issue_comment", pr_comment())
        assert task.task_type is TaskType.ADDRESS_REVIEW
        assert task.pr_number == 42
        assert task.instructions == "please add a test for the 409 case"
        assert task.requested_by == "alice"

    def test_comment_on_plain_issue_is_ignored(self):
        payload = pr_comment()
        del payload["issue"]["pull_request"]
        assert parse_github_event("issue_comment", payload) is None

    @pytest.mark.parametrize("body", ["looks good", "/agentic", "please /agent fix"])
    def test_non_command_is_ignored(self, body):
        assert parse_github_event("issue_comment", pr_comment(body=body)) is None

    def test_bots_are_ignored(self):
        payload = pr_comment()
        payload["comment"]["user"]["type"] = "Bot"
        assert parse_github_event("issue_comment", payload) is None

    @pytest.mark.parametrize("association", ["CONTRIBUTOR", "FIRST_TIMER", "NONE"])
    def test_outsiders_are_ignored(self, association):
        assert parse_github_event("issue_comment", pr_comment(association=association)) is None

    def test_edited_comments_are_ignored(self):
        assert parse_github_event("issue_comment", pr_comment(action="edited")) is None

    def test_inline_review_comment_carries_file_context(self):
        payload = {
            "action": "created",
            "repository": {"full_name": "acme/payments-api"},
            "pull_request": {"number": 42},
            "comment": {
                "id": 77,
                "body": "/agent handle None here",
                "author_association": "COLLABORATOR",
                "user": {"login": "bob", "type": "User"},
                "path": "refunds/service.py",
                "line": 88,
                "diff_hunk": "@@ -80,6 +80,9 @@",
            },
        }
        task = parse_github_event("pull_request_review_comment", payload)
        assert task.comment_context["path"] == "refunds/service.py"
        assert task.comment_context["line"] == 88
