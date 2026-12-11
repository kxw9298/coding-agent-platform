# Onboarding a repository

For application teams. About 15 minutes.

## 1. Opt in

Run the **Onboard a repository to the coding agent** template in Backstage.
It opens a PR on your repository that adds the `coding-agent/*` annotations
to `catalog-info.yaml` and a starter `CLAUDE.md`. Merge it.

If your team is new to the platform, the platform team also sets team-level
annotations on your Backstage Group: budget, concurrency, allowed task types,
data classification, and which MCP tools your agent can use
(see `examples/backstage/group-payments.yaml`).

## 2. Write a good CLAUDE.md

This file is how the agent learns your repository. The biggest cause of
failed runs is an agent that cannot build or test the project. Include:

- The exact install, build, test and lint commands, and which ones must pass.
- Conventions a new engineer would need: patterns, libraries, error handling.
- Folders not to touch.

Keep it short and specific. See `examples/team-repo/CLAUDE.md`. Changes to
`CLAUDE.md` only take effect once merged to the default branch: the agent
always reads the reviewed version.

## 3. Optional: team skills

For knowledge your team reuses across repositories (migration rules, API
conventions), create a skills repository as a Claude Code plugin
(`examples/team-skills-repo`) and set `coding-agent/skills-repo` on your
Group. Review changes to it like code: skills are instructions the agent
follows.

## 4. Protect your branches

Require review from CODEOWNERS and passing checks on your default branch.
The agent's PRs go through the same rules as anyone's.

## Using it

| You want | Do this |
| --- | --- |
| A ticket implemented | Add the label `agent-implement` to the Jira ticket. Set the repository field if your project has more than one repo. |
| Tests for under-tested code | Add `agent-tests` to a ticket that names the module. |
| Changes to the agent's PR | Comment `/agent <what to change>` on the PR, or on a specific line. |

Good tickets for the agent have clear acceptance criteria and touch one
repository. For exploratory or cross-cutting work, use Claude Code on your
own machine instead.
