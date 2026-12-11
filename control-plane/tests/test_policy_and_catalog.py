import httpx
import pytest

from agent_platform import policy
from agent_platform.catalog import BackstageCatalog, StaticCatalog
from agent_platform.errors import CapacityExceededError, RejectedError, RetryableError
from agent_platform.models import DataClassification, PullRequest, Task, TaskType, TriggerSource

TASK = Task(
    task_id="jira:PAY-1:agent-implement:1",
    task_type=TaskType.IMPLEMENT_TICKET,
    source=TriggerSource.JIRA,
    repo="acme/payments-api",
    requested_by="alice@acme.com",
    ticket_key="PAY-1",
)


def test_static_catalog(catalog):
    team = catalog.team_for_repo("acme/payments-api")
    assert team.name == "payments" and team.max_concurrent_runs == 2
    assert team.enabled_task_types == frozenset(TaskType)
    assert catalog.team_for_repo("acme/unknown") is None
    assert catalog.repo_for_jira_project("PAY") == "acme/payments-api"


def test_repo_cannot_belong_to_two_teams():
    data = {
        "teams": {
            "a": {"litellm_team_id": "a", "repos": ["x/y"]},
            "b": {"litellm_team_id": "b", "repos": ["x/y"]},
        }
    }
    with pytest.raises(ValueError):
        StaticCatalog(data)


def test_model_routing(catalog):
    payments = catalog.team_for_repo("acme/payments-api")
    risk = catalog.team_for_repo("acme/risk-engine")
    assert policy.select_model(TaskType.IMPLEMENT_TICKET, payments) == policy.MODEL_FRONTIER
    assert policy.select_model(TaskType.GENERATE_TESTS, payments) == policy.MODEL_STANDARD
    assert risk.data_classification is DataClassification.RESTRICTED
    assert policy.select_model(TaskType.IMPLEMENT_TICKET, risk) == policy.MODEL_SELF_HOSTED


def test_task_type_must_be_enabled(catalog):
    risk = catalog.team_for_repo("acme/risk-engine")
    with pytest.raises(RejectedError, match="not enabled"):
        policy.check_task_allowed(TASK, risk)


def test_capacity_is_retryable(catalog):
    team = catalog.team_for_repo("acme/payments-api")
    policy.check_capacity(1, team)
    with pytest.raises(CapacityExceededError) as exc:
        policy.check_capacity(2, team)
    assert isinstance(exc.value, RetryableError)


@pytest.mark.parametrize(
    ("pr", "message"),
    [
        (PullRequest(1, "closed", "agent/x", "acme/payments-api", "main"), "closed"),
        (PullRequest(1, "open", "patch-1", "mallory/payments-api", "main"), "fork"),
    ],
)
def test_pull_request_checks(pr, message):
    with pytest.raises(RejectedError, match=message):
        policy.check_pull_request(TASK, pr)


def test_work_branch_is_readable_and_unique():
    assert policy.work_branch(TASK) == f"agent/pay-1-{TASK.run_id[:8]}"


def test_backstage_catalog_reads_group_annotations():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/catalog/entities/by-query":
            assert "github.com/project-slug=acme/payments-api" in request.url.params["filter"]
            return httpx.Response(
                200, json={"items": [{"spec": {"owner": "group:default/payments"}}]}
            )
        if request.url.path == "/api/catalog/entities/by-name/group/default/payments":
            return httpx.Response(
                200,
                json={
                    "metadata": {
                        "annotations": {
                            "coding-agent/litellm-team-id": "team-payments",
                            "coding-agent/task-types": "generate_tests, address_review",
                            "coding-agent/max-concurrent-runs": "5",
                            "coding-agent/mcp-servers": "atlassian",
                        }
                    }
                },
            )
        return httpx.Response(404)

    cat = BackstageCatalog(
        "https://backstage", "tok", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    team = cat.team_for_repo("acme/payments-api")
    assert team.name == "payments"
    assert team.litellm_team_id == "team-payments"
    assert team.enabled_task_types == {TaskType.GENERATE_TESTS, TaskType.ADDRESS_REVIEW}
    assert team.max_concurrent_runs == 5
    assert team.mcp_servers == ("atlassian",)
