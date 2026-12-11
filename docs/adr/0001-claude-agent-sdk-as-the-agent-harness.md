# ADR 0001: Use the Claude Agent SDK as the agent loop

**Status:** accepted

## Context

A coding agent needs a loop that reads and edits files, runs commands and
tests, reacts to failures, manages context over long sessions, loads skills
and project instructions, and talks to MCP servers. We already run
LangChain/LangGraph agents on GKE, so building the coding loop as a LangGraph
graph was the obvious option.

## Decision

Run the Claude Agent SDK (the engine behind Claude Code) inside each sandbox
as the agent loop. The platform owns everything around it: triggers,
queueing, sandboxes, identity, credentials, publishing, sessions and
observability.

## Consequences

- We get a mature coding loop (file tools, shell, context compaction,
  skills, `CLAUDE.md`, MCP, permission rules, session resume) without
  building or maintaining it.
- Repositories use the same `CLAUDE.md` and skills whether an engineer runs
  Claude Code locally or the platform runs it, so teams write instructions once.
- Permissions are enforced by the harness (`allowed_tools`, `dontAsk`,
  managed settings), not by prompt text.
- The loop is tuned for Claude models. Other models work through LiteLLM's
  Anthropic-format endpoint, but quality must be checked with the eval set
  before a team relies on them.
- The SDK version is pinned in the sandbox image and upgraded deliberately,
  with the eval set as the gate.

## Alternatives

- **Custom LangGraph agent.** Full control and any model, but we would own
  the file tools, context management and the long tail of coding-loop
  behavior. LangGraph stays a good fit for orchestration *around* the agent
  if the workflow grows (multi-step approvals, fan-out across repos).
- **Hosted coding agents (GitHub Copilot coding agent and similar).** Least
  to run, but code and credentials leave our boundary, and we lose the
  routing, budget and MCP controls we need for regulated repositories.
