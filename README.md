# Coding Agent Platform

A self-hosted platform that turns Jira tickets and pull request comments into
draft pull requests, written by a coding agent running in an isolated sandbox
on GKE.

- Add the label `agent-implement` to a Jira ticket → the agent implements it
  and opens a draft PR, linked on the ticket.
- Comment `/agent <what to change>` on that PR → the agent resumes its session
  and pushes the change to the same branch.

Every run gets its own gVisor sandbox from a warm pool, credentials minted for
that run and revoked at the end, and a human review before anything merges.

```mermaid
flowchart LR
  J[Jira label] --> API
  G["/agent comment"] --> API
  API[Webhook API] --> PS[(Pub/Sub)] --> W[Worker]
  W -->|SandboxClaim| SB[gVisor sandbox<br/>runner + Claude Agent SDK]
  SB --> LLM[LiteLLM gateway]
  SB --> MCP[MCP gateway + OPA]
  SB -->|runner pushes, opens draft PR| GH[GitHub]
  W --> S[(Sessions<br/>Firestore + GCS)]
```

## How it fits together

| Piece | What it is |
| --- | --- |
| [`control-plane/`](control-plane) | Python service. The **API** verifies webhooks and enqueues tasks. The **worker** applies policy, mints scoped credentials, claims a sandbox, runs the agent, saves the session, reports back, and cleans up. |
| [`sandbox/`](sandbox) | The sandbox image: `sandboxd`, the **runner**, the Claude Agent SDK, company-wide **skills**, and managed settings. The runner clones, runs the agent, then commits, pushes and opens the PR itself. The agent never holds a GitHub token. |
| [`deploy/k8s/`](deploy/k8s) | SandboxTemplate with network policy, warm pool, API and worker Deployments, RBAC, Secret Manager mounts. |
| [`deploy/terraform/`](deploy/terraform) | gVisor node pool (Spot, scales to zero), Pub/Sub with dead-letter, transcript bucket, Firestore, secrets, Workload Identity IAM. |
| [`examples/`](examples) | What an application team adds: `CLAUDE.md`, repo settings, catalog annotations, a team skills plugin, and the Backstage onboarding template. |
| [`docs/`](docs) | Design. |

## Design docs

- [Architecture](docs/architecture.md): requirements, capacity estimate, components, request flows.
- [Security](docs/security.md): isolation layers, credentials, threat model, audit trail.
- [Sessions](docs/sessions.md): how a PR follow-up resumes the agent's session, and failure modes.
- [Operations](docs/operations.md): deploy, model routing, scaling and cost, observability, evals, runbook.
- [Onboarding](docs/onboarding.md): for application teams.
- Decisions: [0001 Agent SDK as the harness](docs/adr/0001-claude-agent-sdk-as-the-agent-harness.md) ·
  [0002 Agent Sandbox on gVisor](docs/adr/0002-agent-sandbox-with-gvisor.md) ·
  [0003 Team identity for webhook runs](docs/adr/0003-team-identity-for-webhook-runs.md) ·
  [0004 The runner publishes, not the agent](docs/adr/0004-runner-publishes-not-the-agent.md)

## Main design choices

1. **Reuse the agent loop, own the platform.** The Claude Agent SDK does the
   coding. The platform does triggers, isolation, identity, budgets,
   publishing and audit.
2. **Nothing long-lived in a sandbox.** A repo-scoped GitHub token (held by
   the runner, not the agent), a per-run LiteLLM key with its own budget, and
   a team-scoped MCP token. All revoked when the run ends. No cloud identity.
3. **Instructions come from reviewed code.** `CLAUDE.md` and `.claude/` are
   restored from the base branch on every run, and protected paths are never
   committed.
4. **Sessions outlive sandboxes.** Transcripts are saved per PR, so a reviewer
   comment days later resumes the same session in a fresh sandbox.
5. **Idempotent by construction.** The run id comes from the source event, the
   sandbox claim is named after it, and a lock file stops duplicate runs.
6. **Humans merge.** The GitHub App cannot bypass branch protection and has no
   `workflows` permission.

## Develop

```bash
# Control plane (Python 3.11+)
cd control-plane && pip install -e ".[dev]" && pytest -q

# Sandbox runner (tests use a real local git remote; the agent is stubbed)
cd sandbox && pip install pytest claude-agent-sdk && pytest -q

make lint    # ruff on both
make images  # build both container images
```

CI runs the tests, ruff, `terraform validate` and `kubectl kustomize`.

## Status

A reference implementation for a pilot, not a finished product. Tested here:
the triggers, the worker flow and its failure paths, credential minting
requests, the catalog backends, and the runner against a real git remote.
Not yet exercised end to end on a cluster. Before production, work through the
hardening checklist in [security.md](docs/security.md) and the known gap in
[sessions.md](docs/sessions.md) (stale run locks).
