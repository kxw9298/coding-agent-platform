# Architecture

## What it does

Engineers hand well-scoped work to a coding agent and get back a draft pull
request:

- **From Jira:** add the label `agent-implement` (or `agent-tests`) to a
  ticket. The agent implements it in the team's repository and opens a draft
  PR, then links it on the ticket.
- **From a PR:** comment `/agent <what to change>` on a PR the agent opened.
  The agent resumes its earlier session, pushes the fix to the same branch,
  and replies on the PR.

Each run happens in its own short-lived, isolated sandbox on GKE, with
credentials that are minted for that run and revoked when it ends. A human
reviews and merges every PR. The agent cannot merge.

The platform is for delegated, clearly scoped work: dependency bumps, test
coverage, small features, lint and security fixes, and migrations across many
repositories. Exploratory or ambiguous work stays with engineers running
Claude Code on their own machines. Both go through the same model gateway and
the same MCP gateway, so guardrails and cost tracking stay consistent.

## Requirements

**Functional**

- Trigger a run from a Jira label or a PR comment.
- Implement a ticket, generate tests, or address review comments.
- Open a draft PR with a summary, or push to an existing PR's branch.
- Resume the earlier session when a reviewer asks for changes.
- Use company-wide skills, team skills and repo instructions.
- Reach Jira, Confluence and other tools through MCP.

**Non-functional**

| Concern | Target |
| --- | --- |
| Scale | ~500 engineers, about 50 runs at once at peak (estimate below) |
| Time to start | Sandbox ready in seconds from a warm pool |
| Isolation | Untrusted code never shares a kernel with other workloads; no cloud identity in the sandbox |
| Credentials | Nothing long-lived in a sandbox; everything scoped to one run, one repo or one team |
| Data | Restricted repositories only reach self-hosted models |
| Cost | Per-run and per-team budgets; compute scales to zero |
| Audit | Every run traceable to the human who asked for it |
| Reliability | A redelivered or retried task never runs twice; failed runs are reported, never silent |

### Capacity estimate

| Input | Assumption |
| --- | --- |
| Engineers | 500 |
| Daily users | 30% → 150 |
| Runs per user per day | 3 → 450 runs a day |
| Working window | 8 hours → about 56 runs an hour |
| Average run | 15 minutes → about 14 runs at once on average |
| Peak factor | 3× → **about 45-50 runs at once** |

At the template's requests (1 vCPU, 2 GiB), 50 sandboxes fit on about five
`n2-standard-16` nodes. The node pool autoscales from zero, so being off by
2× changes cost, not the design. In practice the first limit is model rate
limits and token spend, not compute, which is why per-team budgets and
concurrency caps exist.

## Components

```mermaid
flowchart LR
  subgraph Sources
    J[Jira<br/>label added]
    G[GitHub<br/>/agent comment]
  end

  subgraph CP[agent-platform namespace]
    API[Webhook API<br/>verify, parse, enqueue]
    W[Worker<br/>policy, credentials, runs]
  end

  PS[(Pub/Sub<br/>agent-tasks + DLQ)]
  CAT[Service catalog<br/>Backstage or YAML]
  FS[(Firestore<br/>sessions)]
  GCS[(GCS<br/>transcripts)]

  subgraph SB[agent-sandboxes namespace, gVisor nodes]
    WP[Warm pool]
    S1[Sandbox<br/>sandboxd + runner + Agent SDK]
  end

  LLM[LiteLLM gateway<br/>budgets, model aliases]
  MCP[MCP gateway Apigee + OPA<br/>Jira, Confluence, TFC, Splunk]
  PX[Egress proxy<br/>github.com, Artifactory]
  GH[GitHub]

  J --> API
  G --> API
  API --> PS --> W
  W --> CAT
  W -->|mint tokens, preflight| GH
  W -->|claim, write, run, read| S1
  WP -.-> S1
  W --> FS
  W --> GCS
  S1 --> LLM
  S1 --> MCP
  S1 --> PX --> GH
```

| Component | Role |
| --- | --- |
| **Webhook API** (`control-plane/.../api.py`) | Verifies HMAC signatures, turns events into tasks, publishes to Pub/Sub. Answers in milliseconds. |
| **Pub/Sub** | Buffers bursts. Retries with backoff, sends poison messages to a dead-letter topic, exactly-once delivery. |
| **Worker** (`worker.py`) | Applies policy, mints credentials, claims a sandbox, runs the runner, collects the result, saves the session, reports, cleans up. Stateless, so any replica takes any message. |
| **Service catalog** (`catalog.py`) | Maps a repo to its team and the team's settings: allowed task types, budget, concurrency, skills repo, MCP servers, data classification. |
| **Agent Sandbox** | `kubernetes-sigs/agent-sandbox` controller. `SandboxTemplate` + `SandboxWarmPool`; the worker creates a `SandboxClaim` per run. |
| **Sandbox** (`sandbox/`) | Image built on `sandboxd`. Holds the runner, the Claude Agent SDK, the platform skills plugin, and managed settings. |
| **Runner** (`sandbox/runner/run_agent.py`) | Trusted code in the sandbox: clones, runs the agent, then commits, pushes and opens the PR itself. |
| **LiteLLM** | The only path to models. Model aliases, team budgets, per-run keys, logging. Provider keys live only here. |
| **MCP gateway** | Apigee in front of the MCP servers. OAuth tokens, OPA per tool call, audit to Splunk. |
| **Egress proxy** | Host-name allowlist for everything outside the cluster: GitHub, Artifactory, the MCP gateway. |
| **Firestore + GCS** | Session record per PR, and the transcript it points to. |

## Flows

### First run: Jira ticket to draft PR

```mermaid
sequenceDiagram
  actor Eng as Engineer
  participant Jira
  participant API
  participant PS as Pub/Sub
  participant W as Worker
  participant GH as GitHub
  participant LL as LiteLLM
  participant SB as Sandbox

  Eng->>Jira: add label agent-implement
  Jira->>API: webhook (HMAC signed)
  API->>API: verify, parse, resolve repo
  API->>PS: publish Task
  API-->>Jira: 202
  PS->>W: deliver
  W->>W: catalog → team, policy, capacity
  W->>GH: read-only token: default branch, team skills tarball
  W->>GH: write token (this repo, contents + PR only)
  W->>LL: per-run key (team budget, one model, 2h)
  W->>SB: claim run-<id> from warm pool, lock
  W->>SB: write task.json, token file, skills
  W->>SB: run runner (LLM key in env)
  SB->>SB: take token file, clone, restore CLAUDE.md from base
  SB->>LL: agent loop (Claude Agent SDK)
  SB->>GH: commit (minus protected paths), push, open draft PR
  SB-->>W: result.json, transcript
  W->>W: save session for PR
  W->>Jira: comment with PR link
  W->>SB: release claim
  W->>GH: revoke tokens
  W->>LL: delete key
```

### Follow-up: `/agent` comment on the PR

The same path, with these differences:

1. The API accepts only `issue_comment` and `pull_request_review_comment`
   events that start with `/agent`, from a member, owner or collaborator, and
   never from a bot.
2. The worker checks with the GitHub API that the PR is open, that its branch
   is in the same repository (no forks), and that the commenter has write
   access.
3. The worker loads the session saved for that PR and writes the transcript
   into the new sandbox. The runner clones the PR branch, restores
   `CLAUDE.md` and `.claude/` from the base branch, and resumes the session.
4. The runner pushes to the same branch, and the worker replies on the PR.

See [sessions.md](sessions.md) for the session lifecycle.

## Where things are decided

| Decision | Where | Why there |
| --- | --- | --- |
| Is this event a trigger? | API (`triggers/`) | Cheap, no network calls, answers fast |
| Is the repo onboarded, the task allowed, the team under its cap? | Worker (`policy.py`) | Needs the catalog and live counts |
| Can this person steer the agent? | Worker preflight | Needs the GitHub API |
| Which model? | Worker (`policy.select_model`) | Data classification and task type; LiteLLM maps alias to provider |
| Which tools can the agent call? | Sandbox: SDK `allowed_tools` + managed settings | Enforced by the harness, not by prompt text |
| Which MCP tools for which team? | MCP gateway (OPA) | Central policy for every agent and every human client |
| What reaches the internet? | NetworkPolicy + egress proxy | Outside the sandbox, so the agent cannot change it |
| What lands in the PR? | Runner | Trusted code after the agent exits; protected paths filtered |
| Can it merge? | GitHub branch protection | The App cannot bypass it |

## Key decisions

- [ADR 0001](adr/0001-claude-agent-sdk-as-the-agent-harness.md): reuse the Claude Agent SDK as the agent loop instead of building one in LangGraph.
- [ADR 0002](adr/0002-agent-sandbox-with-gvisor.md): one Agent Sandbox per run, on gVisor, from a warm pool.
- [ADR 0003](adr/0003-team-identity-for-webhook-runs.md): webhook-triggered runs act as the team, with the requester recorded for audit.
- [ADR 0004](adr/0004-runner-publishes-not-the-agent.md): the runner, not the agent, holds the GitHub token and publishes.

## Not in scope yet

- Multi-repo changes in one run. Today a ticket targets one repository;
  cross-repo work is split into one ticket per repo, or done locally.
- Autonomous merge. Every PR needs a human approval.
- Long-lived interactive sessions (chat with a running agent). The design
  leaves room for it: Agent Sandbox supports suspend and resume with
  persistent volumes.
