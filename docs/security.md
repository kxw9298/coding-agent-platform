# Security

The agent reads code, tickets and comments written by many people, and runs
whatever commands it decides to run. Assume any of that input can be hostile.
The design goal is that a fully hijacked run can do very little: it can
propose a bad PR, which a human reviews, and nothing more.

## Isolation layers

| Layer | Control |
| --- | --- |
| Kernel | gVisor (`runtimeClassName: gvisor`) on a dedicated node pool. Each pod gets its own user-space kernel. |
| Node | GKE Sandbox node pool with `GKE_METADATA`: pods cannot reach node credentials. Minimal node service account. Shielded nodes. |
| Pod | Non-root, all capabilities dropped, no privilege escalation, read-only root filesystem, `RuntimeDefault` seccomp, restricted Pod Security on the namespace. |
| Kubernetes API | `automountServiceAccountToken: false`, `enableServiceLinks: false`. Only the worker can manage sandbox claims, in one namespace. |
| Cloud | The sandbox namespace has no Workload Identity bindings. A sandbox has no Google Cloud identity at all. |
| Network | Ingress only from worker pods. Egress only to LiteLLM, the egress proxy (host-name allowlist), the OTel collector and DNS. |
| Lifetime | One sandbox per run, deleted afterwards. A shutdown timer on the claim deletes it even if the worker dies. |

## Credentials

| Credential | Who holds it | Scope | Lifetime |
| --- | --- | --- | --- |
| GitHub App private key | Worker (Secret Manager) | Mints installation tokens | Long-lived, never leaves the control plane |
| GitHub write token | Runner only, read from a file it deletes before the agent starts | One repository; `contents:write`, `pull_requests:write`; no `workflows` | 1 hour; revoked when the run ends |
| GitHub read token | Worker preflight | One repository, read only | Revoked right after preflight |
| LiteLLM master key | Worker | Creates and deletes keys | Long-lived, control plane only |
| LiteLLM run key | Agent (environment) | One team's budget, one model alias, its own spend cap | 2 hours; deleted when the run ends |
| Model provider keys | LiteLLM only | | Never in the platform or a sandbox |
| MCP gateway token | Agent (MCP headers) | Team scopes; OPA decides per tool call | Short-lived (identity provider TTL) |
| sandboxd token | Worker and sandbox | Lets a caller drive sandboxd | Defense in depth; the ingress rule is the real control |

The agent never holds a GitHub credential, so it cannot push, open PRs,
approve, or touch other repositories. The runner, which is platform code,
does all of that after the agent has exited.

## Threats and controls

| Threat | Controls | What is left |
| --- | --- | --- |
| **Prompt injection** in a ticket, comment, file or tool result tells the agent to do something else | Untrusted text is fenced in tags it cannot close; system rules say it is data. The real controls do not rely on the model obeying: no GitHub credential, no web tools, egress allowlist, OPA on MCP calls, budget caps, human review. | The agent can still write bad or malicious code into the PR. Review, CI, CODEOWNERS and branch protection catch that, as for any contributor. |
| **Tampered instructions**: a PR branch edits `CLAUDE.md`, `.claude/` or `.mcp.json` | The runner restores those paths from the base branch before the agent starts. `strict_mcp_config` ignores repo MCP files. Managed settings deny edits. The runner never commits protected paths and warns if the agent tried. | None for these paths. Other files on the branch are untrusted input, same as above. |
| **CI escalation**: the agent edits a workflow to steal secrets | The GitHub App has no `workflows` permission, so GitHub rejects such pushes. The runner also excludes `.github/workflows/`. | None |
| **Sandbox escape** | gVisor, non-root, no capabilities, dedicated nodes, no node credentials | A gVisor escape would reach a node that only runs other sandboxes and has a minimal identity. |
| **Credential theft** from the sandbox | GitHub token is in a file deleted before the agent starts, then only in the runner's memory. LLM and MCP tokens are scoped, short-lived and revoked at the end. | A process running as the same user could in principle read the runner's memory. The token is still limited to one repo, expires within the hour, and is revoked when the run ends. A future option is to push from the worker instead (ADR 0004). |
| **Data exfiltration** | Egress only through the proxy allowlist; no `WebFetch`/`WebSearch`; MCP writes gated by OPA; restricted repos only reach self-hosted models | Data can leave through allowed channels such as a Jira comment via MCP. Scope MCP write tools tightly per team in OPA. |
| **Unauthorized steering** through PR comments | Only `/agent` comments from owners, members and collaborators; bots ignored; worker checks write access through the API; forks rejected | None beyond what a repo writer can already do |
| **Webhook spoofing** | HMAC signature on every request; LB or Cloud Armor allows only GitHub and Atlassian source ranges | None |
| **Runaway cost** | `max_turns` and `max_budget_usd` in the SDK; per-key budget in LiteLLM; monthly team budget; per-team concurrency cap; run timeout in sandboxd and the worker; claim shutdown timer | A team can spend up to its budget. Alerts at a threshold (operations.md). |
| **Duplicate runs** from redelivery | Run id derived from the event; claim named after it and adopted on retry; `create_only` lock file in the sandbox | See the stale-lock gap in sessions.md |
| **Lateral movement** from a sandbox | Ingress and egress rules; no Kubernetes or cloud identity; separate namespace | None known |
| **Malicious team skills** | Skills repos are normal repos with CODEOWNERS and review; fetched at a pinned ref with a read-only token | Skills are instructions, like CLAUDE.md. Treat changes to them like code changes. |

## Audit trail

For every run you can answer who asked, what ran, what it touched, and what
it cost:

- **Requester:** in the task, the LiteLLM key metadata, the `X-Agent-Requested-By`
  MCP header, the commit trailer (`Requested-by:`), and the PR body.
- **Decisions:** one JSON log line per decision from the worker
  (`run_rejected`, `run_finished`...) with run id, team, repo, status, cost.
- **Model calls:** LiteLLM spend logs per key and team.
- **Tool calls:** Claude Code telemetry to the OTel collector, and MCP calls in
  the gateway's Splunk audit.
- **Conversation:** the session transcript in GCS, kept for
  `transcript_retention_days`.

## Hardening checklist before production

- [ ] Branch protection on every onboarded repo: required review from
      CODEOWNERS, required status checks, no bypass for the App.
- [ ] GitHub App permissions limited to `contents`, `pull_requests` and
      `metadata` (read). No `workflows`, no `administration`.
- [ ] Egress proxy allowlist reviewed: GitHub, Artifactory, the MCP gateway,
      nothing else.
- [ ] Dataplane V2 enabled, so NetworkPolicy is actually enforced.
- [ ] OPA policies on the MCP gateway reviewed per team, write tools denied by default.
- [ ] Transcript retention matches the data retention policy.
- [ ] Red-team run: a ticket and a PR branch that try prompt injection,
      instruction tampering and exfiltration. Confirm each control above.
