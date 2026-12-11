#!/usr/bin/env python3
"""Runner for one agent run. Trusted platform code that runs inside the sandbox.

The worker starts this script through sandboxd with the run's LiteLLM key (and,
if the team uses MCP tools, a gateway token) in its environment. It then:

1. Takes the GitHub token out of its file and deletes the file, before the
   agent starts. The agent never has a GitHub credential.
2. Clones the repository and checks out the work branch.
3. Restores CLAUDE.md and .claude/ from the base branch, so the agent follows
   reviewed instructions, not ones edited on a PR branch.
4. Places the previous session's transcript if this run resumes a session.
5. Runs the agent with the Claude Agent SDK. The agent edits files and runs
   tests. It cannot push: it has no credential, and managed settings deny it.
6. Commits everything except protected paths, pushes, and opens a draft PR
   on the first run.
7. Writes ``.platform/out/result.json`` and copies the session transcript to
   ``.platform/out/transcript.jsonl`` for the worker to collect.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gitops  # noqa: E402
import prompts  # noqa: E402

WORKSPACE = Path(os.environ.get("PLATFORM_WORKSPACE", "/workspace"))
PLATFORM_DIR = WORKSPACE / ".platform"
REPO_DIR = WORKSPACE / "repo"
OUT_DIR = PLATFORM_DIR / "out"
GITHUB_TOKEN_FILE = PLATFORM_DIR / "secrets" / "github-token"
TRANSCRIPT_IN = PLATFORM_DIR / "in" / "transcript.jsonl"
PLATFORM_PLUGIN = Path(os.environ.get("PLATFORM_PLUGIN_DIR", "/opt/platform/plugin"))


@dataclass
class AgentOutcome:
    session_id: str | None = None
    is_error: bool = False
    subtype: str | None = None
    result_text: str | None = None
    cost_usd: float | None = None
    num_turns: int | None = None
    tools_used: dict[str, int] = field(default_factory=dict)


def take_secret(path: Path) -> str | None:
    """Read a secret file and delete it, so nothing started later can read it."""
    if not path.exists():
        return None
    value = path.read_text().strip()
    path.unlink()
    return value or None


def claude_config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))


def transcript_path(session_id: str) -> Path:
    from claude_agent_sdk import project_key_for_directory

    return (
        claude_config_dir()
        / "projects"
        / project_key_for_directory(str(REPO_DIR))
        / (f"{session_id}.jsonl")
    )


def team_plugin_dir(spec: dict[str, Any]) -> Path | None:
    """The team's skills repo arrives as a GitHub tarball with one top-level folder."""
    root = spec.get("team_plugin_dir")
    if not root or not Path(root).is_dir():
        return None
    for candidate in [Path(root), *sorted(p for p in Path(root).iterdir() if p.is_dir())]:
        if (candidate / ".claude-plugin" / "plugin.json").exists():
            return candidate
    return None


def mcp_servers(spec: dict[str, Any], token: str | None) -> dict[str, Any]:
    mcp = spec.get("mcp") or {}
    if not token or not mcp.get("gateway_url"):
        return {}
    base = mcp["gateway_url"].rstrip("/")
    return {
        name: {
            "type": "http",
            "url": f"{base}/mcp/{name}",
            "headers": {
                "Authorization": f"Bearer {token}",
                # Audit only. Authorization is decided by the token's team scope.
                "X-Agent-Run-Id": spec["run_id"],
                "X-Agent-Requested-By": spec.get("requested_by", ""),
            },
        }
        for name in mcp.get("servers", [])
    }


async def run_agent(
    spec: dict[str, Any], resume: str | None, mcp_token: str | None
) -> AgentOutcome:
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ResultMessage,
        SystemMessage,
        ToolUseBlock,
        query,
    )

    servers = mcp_servers(spec, mcp_token)
    plugins = [{"type": "local", "path": str(PLATFORM_PLUGIN)}]
    team_plugin = team_plugin_dir(spec)
    if team_plugin:
        plugins.append({"type": "local", "path": str(team_plugin)})

    options = ClaudeAgentOptions(
        cwd=str(REPO_DIR),
        model=spec["model"],
        system_prompt={"type": "preset", "preset": "claude_code", "append": prompts.SYSTEM_APPEND},
        # "project" loads the repo's CLAUDE.md and .claude/ (restored from the
        # base branch). Managed settings in /etc/claude-code always apply.
        setting_sources=["user", "project"],
        skills="all",
        plugins=plugins,
        allowed_tools=[*prompts.ALLOWED_TOOLS, *(f"mcp__{name}" for name in servers)],
        disallowed_tools=prompts.DISALLOWED_TOOLS,
        permission_mode="dontAsk",  # unattended: anything not allowed is denied
        mcp_servers=servers,
        strict_mcp_config=True,  # ignore any .mcp.json committed to the repo
        max_turns=spec["limits"]["max_turns"],
        max_budget_usd=spec["limits"]["max_budget_usd"],
        resume=resume,
    )

    outcome = AgentOutcome()
    async for message in query(prompt=prompts.build_prompt(spec), options=options):
        if isinstance(message, SystemMessage) and message.subtype == "init":
            outcome.session_id = (message.data or {}).get("session_id", outcome.session_id)
        elif isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    outcome.tools_used[block.name] = outcome.tools_used.get(block.name, 0) + 1
                    print(f"[agent] tool {block.name}", flush=True)
        elif isinstance(message, ResultMessage):
            outcome.session_id = message.session_id
            outcome.is_error = message.is_error
            outcome.subtype = message.subtype
            outcome.result_text = message.result
            outcome.cost_usd = message.total_cost_usd
            outcome.num_turns = message.num_turns
    return outcome


def fallback_title(spec: dict[str, Any]) -> str:
    ticket = spec.get("ticket") or {}
    if ticket.get("key"):
        return f"{ticket['key']}: {ticket.get('summary') or 'agent changes'}"[:72]
    return "Coding agent changes"


def pr_body(spec: dict[str, Any], description: str) -> str:
    ticket = spec.get("ticket") or {}
    source = ""
    if ticket.get("key"):
        source = (
            f" from [{ticket['key']}]({ticket['url']})"
            if ticket.get("url")
            else f" from {ticket['key']}"
        )
    footer = (
        f"Opened by the coding agent for {spec.get('requested_by', 'unknown')}{source}. "
        f"Run `{spec['run_id']}`, model `{spec['model']}`.\n\n"
        "Comment `/agent <what to change>` on this PR to ask for changes. "
        "A human must review and approve this PR before it is merged."
    )
    return f"{description.strip()}\n\n---\n{footer}" if description.strip() else footer


def commit_message(spec: dict[str, Any], title: str, description: str) -> str:
    trailers = [
        f"Requested-by: {spec.get('requested_by', 'unknown')}",
        f"Agent-run: {spec['run_id']}",
    ]
    ticket = spec.get("ticket") or {}
    if ticket.get("key"):
        trailers.insert(1, f"Ticket: {ticket['key']}")
    body = description.strip()
    return "\n\n".join(part for part in (title, body, "\n".join(trailers)) if part)


def execute(
    spec: dict[str, Any], github_token: str | None, mcp_token: str | None
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "failed", "branch": spec["work_branch"], "warnings": []}
    git = gitops.Git(REPO_DIR, github_url=spec["github_url"], token=github_token)

    # 1-3. Repository
    if spec["open_pull_request"]:
        git.clone(spec["repo"], spec["base_branch"])
        git.checkout_new_branch(spec["work_branch"])
    else:
        git.clone(spec["repo"], spec["work_branch"])
        git.fetch(spec["base_branch"])
    git.configure_identity(spec["git"]["author_name"], spec["git"]["author_email"])
    git.restore_protected_from(spec["base_branch"])
    protected_before = git.protected_status()
    start_sha = git.head()

    # 4. Session to resume
    resume = spec.get("resume_session_id")
    if resume:
        if TRANSCRIPT_IN.exists():
            target = transcript_path(resume)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(TRANSCRIPT_IN, target)
        else:
            result["warnings"].append("The previous session was not found; started a new one.")
            resume = None

    # 5. Agent
    outcome = asyncio.run(run_agent(spec, resume, mcp_token))
    result.update(
        session_id=outcome.session_id,
        cost_usd=outcome.cost_usd,
        num_turns=outcome.num_turns,
    )
    if outcome.session_id and transcript_path(outcome.session_id).exists():
        shutil.copyfile(transcript_path(outcome.session_id), OUT_DIR / "transcript.jsonl")

    if git.protected_status() != protected_before:
        result["warnings"].append(
            "The agent changed protected files (CLAUDE.md, .claude/, CI workflows); "
            "those changes were discarded."
        )
    if outcome.is_error:
        result["summary"] = (
            f"The agent stopped with `{outcome.subtype}` and nothing was pushed.\n\n"
            f"{outcome.result_text or ''}"
        ).strip()
        return result

    # 6. Publish
    title, description = prompts.parse_summary(outcome.result_text, fallback_title(spec))
    result["summary"] = f"{title}\n\n{description}".strip()
    sha = git.commit_all_except_protected(commit_message(spec, title, description), since=start_sha)
    if sha is None:
        result["status"] = "no_changes"
        return result
    git.push(spec["work_branch"])
    result["commit_sha"] = sha

    if spec["open_pull_request"]:
        number, url = gitops.open_draft_pull_request(
            api_url=spec["github_api_url"],
            token=github_token or "",
            repo=spec["repo"],
            head=spec["work_branch"],
            base=spec["base_branch"],
            title=title,
            body=pr_body(spec, description),
        )
    else:
        number = spec["pr_number"]
        url = f"{spec['github_url'].rstrip('/')}/{spec['repo']}/pull/{number}"
    result.update(status="succeeded", pr_number=number, pr_url=url)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--task", required=True, help="path to the task spec written by the worker")
    args = parser.parse_args(argv)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    github_token = take_secret(GITHUB_TOKEN_FILE)
    mcp_token = os.environ.pop("MCP_GATEWAY_TOKEN", None)
    spec = json.loads(Path(args.task).read_text())

    try:
        result = execute(spec, github_token, mcp_token)
    except Exception as exc:  # report every failure as a result the worker can read
        message = f"{type(exc).__name__}: {exc}"
        for secret in (github_token, mcp_token):
            if secret:
                message = message.replace(secret, "***")
        result = {"status": "failed", "summary": message, "branch": spec.get("work_branch")}

    (OUT_DIR / "result.json").write_text(json.dumps(result, indent=2))
    print(f"[runner] {result['status']}", flush=True)
    return 0 if result["status"] in ("succeeded", "no_changes") else 1


if __name__ == "__main__":
    sys.exit(main())
