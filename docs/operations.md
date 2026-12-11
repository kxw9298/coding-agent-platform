# Operations

## Prerequisites

- A GKE cluster with Workload Identity, Dataplane V2 (NetworkPolicy
  enforcement) and the Secret Manager add-on.
- The [agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox)
  controller with its extension CRDs (`SandboxTemplate`, `SandboxWarmPool`,
  `SandboxClaim`), release v1.0.14 or later.
- LiteLLM in namespace `ai-gateway`, an egress proxy in `egress-proxy`, and an
  OpenTelemetry collector in `observability` (names are in the sandbox template).
- A GitHub App with `contents: write`, `pull_requests: write` and
  `metadata: read`, subscribed to `issue_comment` and
  `pull_request_review_comment`.
- A Jira Cloud webhook with a secret, on issue created and updated.

## Deploy

```bash
# 1. Cloud resources: node pool, Pub/Sub, bucket, Firestore, secrets, IAM
cd deploy/terraform
cp terraform.tfvars.example terraform.tfvars   # edit
terraform init && terraform apply

# 2. Secret values (never in Terraform state)
gcloud secrets versions add github-app-private-key --data-file=app.pem
gcloud secrets versions add litellm-master-key --data-file=-   # paste, then Ctrl-D
# ...one for each secret in `terraform output secret_ids`

# 3. sandboxd token for the sandbox namespace (the worker reads the same value
#    from Secret Manager)
kubectl create namespace agent-sandboxes --dry-run=client -o yaml | kubectl apply -f -
gcloud secrets versions access latest --secret=sandboxd-token \
  | kubectl -n agent-sandboxes create secret generic sandboxd-token --from-file=token=/dev/stdin

# 4. Images
make images REGISTRY=us-docker.pkg.dev/$PROJECT/agent-platform VERSION=0.1.0
docker push ...

# 5. Kubernetes (replace PROJECT_ID and example hosts, or use an overlay)
kubectl apply -k deploy/k8s
kubectl -n agent-sandboxes wait --for=jsonpath='{.status.readyReplicas}'=3 \
  sandboxwarmpool/coding-agent-pool --timeout=10m
```

## Model routing in LiteLLM

The platform only knows model *aliases*. Map them in the LiteLLM config, so
changing a model is a gateway change, not a release:

```yaml
model_list:
  - model_name: agent-frontier       # implement_ticket
    litellm_params:
      model: vertex_ai/<frontier Claude model id>
      vertex_project: acme-ai-platform
      vertex_location: us-east5
  - model_name: agent-standard       # generate_tests, address_review
    litellm_params:
      model: vertex_ai/<smaller Claude model id>
      vertex_project: acme-ai-platform
      vertex_location: us-east5
  - model_name: agent-self-hosted    # restricted repositories only
    litellm_params:
      model: hosted_vllm/<open-weight coding model>
      api_base: http://vllm.models.svc.cluster.local:8000/v1
```

Claude Code talks to LiteLLM in the Anthropic Messages format
(`ANTHROPIC_BASE_URL`), which keeps tool use and prompt caching working.
Claude Code is tuned for Claude models. Before enabling the self-hosted alias
for a restricted team, run the eval set below against it and compare PR
acceptance with the hosted models.

## Scaling and cost

| Lever | Where | Default |
| --- | --- | --- |
| Warm pool size | `warmpool.yaml` | 3. Near typical concurrency in work hours, 0-1 at night (a CronJob that patches `spec.replicas`). |
| Sandbox nodes | Terraform `agent_sandbox` pool | 0 to `sandbox_max_nodes` per zone, Spot |
| Worker replicas × `WORKER_CONCURRENCY` | `worker.yaml`, config | 2 × 10 = 20 runs in flight. Raise replicas for more; workers are light. |
| Runs per team | Catalog `max_concurrent_runs` | 3 |
| Spend per run | Catalog `max_run_budget_usd` (SDK limit and key budget) | $5 |
| Spend per team per month | LiteLLM team budget | Set per team |
| Turns per run | Catalog `max_turns` | 80 |
| Time per run | `MAX_RUN_SECONDS`, sandboxd `--execute-max-time-limit` | 30 min, 45 min hard cap |

Model tokens usually cost far more than sandbox compute. The numbers that
matter are **cost per merged PR** and **PR acceptance rate** per task type, not
cost per token. Prompt caching (on by default in Claude Code) matters a lot,
because agents resend the same system prompt and repository context on
every turn.

## Observability

| Signal | Source |
| --- | --- |
| Runs by status, team, task type; duration; cost | Worker JSON logs (`event=run_finished`) → log-based metrics |
| Rejections and reasons | `event=run_rejected` |
| Queue depth, oldest unacked message, dead letters | Pub/Sub metrics |
| Time to get a sandbox, warm pool level | agent-sandbox controller metrics, `SandboxWarmPool.status` |
| Tool calls, turns, tokens per session | Claude Code OpenTelemetry → collector → LangSmith and Cloud Monitoring |
| Spend per key and team | LiteLLM spend logs |
| MCP tool calls and denials | Apigee / OPA audit in Splunk |
| PR outcomes (merged, closed, time to merge) | GitHub, joined on the `agent/` branch prefix or `Agent-run:` trailer |

Suggested SLOs for the pilot: 95% of runs get a sandbox within 30 seconds;
the API answers 99.9% of webhooks within 1 second; fewer than 5% of runs fail
for platform reasons (not agent reasons).

### Dashboards worth building first

1. Runs per day by status, and the failure reasons.
2. PR acceptance rate and cost per merged PR, by team and task type.
3. Queue depth and time to sandbox, to size the warm pool.
4. Spend against team budgets.

## Evaluating changes to prompts, skills or models

Keep a small set of real, already-solved tickets per task type (20-50), with
the merged PR as the reference. Before changing a skill, the system prompt or
a model alias, replay the set in a staging namespace and compare:

- Did the tests pass, and did the agent stay in scope (files touched)?
- An LLM-judge score against the reference PR for open-ended quality.
- Cost and turns per task.

Block the change if quality drops. After it ships, watch PR acceptance rate.

## Language toolchains

The base sandbox image has Python and git. Add stack images built `FROM` it,
for example `sandbox-jvm` with a JDK and Maven, or `sandbox-node`, each with
its own `SandboxTemplate` and warm pool. Then route repos to a pool by adding
a `sandbox_pool` field to the team or repo in the catalog. Keep dependency
downloads on Artifactory (`PIP_INDEX_URL`, `NPM_CONFIG_REGISTRY`, Maven
`settings.xml`) so runs are fast and never reach public registries.

## Runbook

| Symptom | Check |
| --- | --- |
| Requester sees nothing after adding the label | API logs for the task id. `ignored` means the label was already there or not a trigger label; `rejected` means no repository. Then the worker's `run_rejected`. |
| Runs stuck in queue | Team at `max_concurrent_runs` (capacity errors are retried), or warm pool empty and node pool at max. |
| `could not claim a sandbox` | Warm pool status, node pool autoscaler events, gVisor RuntimeClass present. |
| Runs fail at clone or push | Egress proxy allowlist for github.com; the App is installed on the repo; branch protection rules on `agent/*`. |
| Runs fail with model errors | LiteLLM logs for the run's key alias `agent-run-<id>`: budget exceeded, rate limited, or alias missing. |
| Messages in the dead-letter topic | Pull from `agent-tasks-dead-letter`, fix the cause, and republish to `agent-tasks`. |
