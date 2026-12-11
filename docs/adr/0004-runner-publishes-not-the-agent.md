# ADR 0004: The runner publishes, not the agent

**Status:** accepted

## Context

The simple design gives the agent a GitHub token and tells it to commit,
push and open a PR. Then anything that hijacks the agent (a prompt
injection in a ticket, a file, a tool result) holds a write credential, and
the PR's content is whatever the agent chose to commit.

## Decision

The runner (platform code in the sandbox) does all publishing, after the
agent has exited:

1. The worker writes the GitHub token to a file. The runner reads it and
   deletes the file before the agent starts. It is never in the agent's
   environment, on a command line, or in `.git/config`; git gets it through
   per-process `GIT_CONFIG_*` variables.
2. Managed settings deny `git commit`, `git push`, `git remote`, `git config`
   and `gh` to the agent, and the system prompt says the platform publishes.
3. After the agent exits, the runner folds any commits the agent made back
   into the working tree, stages everything except protected paths
   (`CLAUDE.md`, `.claude/`, `.github/workflows/`, `.mcp.json`), commits with
   the requester in a trailer, pushes, and opens a draft PR.

## Consequences

- A hijacked agent has no GitHub credential and cannot touch other
  repositories, workflows or settings.
- What lands in the PR is filtered by code we control and test.
- Residual risk: the token sits in the runner's memory, and a process running
  as the same user could in principle read it. It is still limited to one
  repo, expires within an hour, and is revoked when the run ends.

## Alternative for later

Push from the **worker** instead: the runner produces a patch, the worker
reads it from the sandbox, applies it to its own checkout and pushes. Then no
GitHub write credential ever enters a sandbox. Costs a clone in the worker per
run, so it is worth it once the platform handles regulated repositories.
