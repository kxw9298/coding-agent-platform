# ADR 0003: Webhook-triggered runs act as the team

**Status:** accepted

## Context

Our MCP architecture uses on-behalf-of (OBO) delegation: a user signs in, and
the agent exchanges the user's token for a narrowly scoped one, so tools see
the real user. A Jira label or a GitHub comment arrives as a webhook, with no
user token to exchange.

## Decision

- Runs act as the **team** that owns the repository. The worker uses OAuth
  client credentials to get a short-lived MCP gateway token with
  `team:<name>` and `mcp:<server>` scopes, and OPA at the gateway decides per
  tool call what that team's agent may do.
- The human who triggered the run is recorded, never trusted for
  authorization: in the `X-Agent-Requested-By` header, the LiteLLM key
  metadata, the commit trailer and the PR body.
- GitHub access is a GitHub App installation token for the one repository,
  never a user token.

## Consequences

- Works for every trigger, with no stored user tokens.
- The agent can do what the team's policy allows, which may be more than an
  individual requester could. OPA policies for agents should be narrower than
  for humans: read by default, writes only where a team asks for them.
- Audit still answers "who asked" for every action.

## Alternatives

- **Stored user delegation.** Users grant consent once in the portal, the
  platform keeps their refresh token in Secret Manager, and each run does a
  real OBO exchange. Tools then see the real user, which suits sensitive
  systems. More moving parts (consent, refresh, revocation). Worth adding
  later for specific MCP servers that need it.
- **One shared platform identity for everything.** Simple, but impossible to
  scope per team and weak for audit.
