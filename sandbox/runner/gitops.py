"""Git and GitHub operations done by the runner, never by the agent.

The GitHub token is passed to git through per-process environment variables
(``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_n``), so it is never written to
``.git/config``, never on a command line, and never in the agent's environment.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

# Paths the agent may not change. Instructions come from the base branch, and
# CI definitions are off limits (the GitHub App also lacks "workflows" access).
PROTECTED_PATHS = ("CLAUDE.md", ".claude", ".github/workflows", ".mcp.json")


class GitError(RuntimeError):
    pass


class Git:
    def __init__(self, repo_dir: Path, *, github_url: str, token: str | None):
        self.repo_dir = repo_dir
        self._github_url = github_url.rstrip("/")
        self._token = token

    def _env(self, auth: bool) -> dict[str, str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        if auth and self._token:
            parts = urlsplit(self._github_url)
            basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            env.update(
                {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": f"http.{parts.scheme}://{parts.netloc}/.extraheader",
                    "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
                }
            )
        return env

    def run(self, *args: str, auth: bool = False, cwd: Path | None = None) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo_dir,
            env=self._env(auth),
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout).strip()
            if self._token:
                message = message.replace(self._token, "***")
            raise GitError(f"git {args[0]} failed: {message[-800:]}")
        return proc.stdout

    def clone(self, repo: str, branch: str) -> None:
        self.repo_dir.parent.mkdir(parents=True, exist_ok=True)
        self.run(
            "clone",
            "--filter=blob:none",
            "--no-tags",
            "--branch",
            branch,
            f"{self._github_url}/{repo}.git",
            str(self.repo_dir),
            auth=True,
            cwd=self.repo_dir.parent,
        )

    def fetch(self, branch: str) -> None:
        self.run(
            "fetch",
            "--no-tags",
            "origin",
            f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
            auth=True,
        )

    def configure_identity(self, name: str, email: str) -> None:
        self.run("config", "user.name", name)
        self.run("config", "user.email", email)

    def checkout_new_branch(self, branch: str) -> None:
        self.run("checkout", "-b", branch)

    def head(self) -> str:
        return self.run("rev-parse", "HEAD").strip()

    def restore_protected_from(self, base_branch: str) -> None:
        """Make CLAUDE.md, .claude/ etc. match the base branch.

        A pull request branch could carry edited instructions. The agent only
        follows the reviewed versions from the base branch.
        """
        ref = f"origin/{base_branch}"
        for path in PROTECTED_PATHS:
            in_base = (
                subprocess.run(
                    ["git", "cat-file", "-e", f"{ref}:{path}"],
                    cwd=self.repo_dir,
                    capture_output=True,
                    check=False,
                ).returncode
                == 0
            )
            target = self.repo_dir / path
            if in_base:
                if target.is_dir():
                    shutil.rmtree(target)
                self.run("checkout", ref, "--", path)
            elif target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()

    def protected_status(self) -> str:
        return self.run("status", "--porcelain=v1", "--untracked-files=all", "--", *PROTECTED_PATHS)

    def commit_all_except_protected(self, message: str, *, since: str) -> str | None:
        """Stage every change outside the protected paths and commit.

        ``since`` is the commit the run started from. If the agent made commits
        of its own despite the rules, they are folded back into the working
        tree first, so protected paths are filtered out of them too.

        Returns the new commit SHA, or None if there was nothing to commit.
        """
        if self.head() != since:
            self.run("reset", "--mixed", "-q", since)
        excludes = [f":(exclude){path}" for path in PROTECTED_PATHS]
        self.run("add", "--all", "--", ".", *excludes)
        staged = subprocess.run(
            ["git", "diff", "--cached", "--quiet"], cwd=self.repo_dir, check=False
        ).returncode
        if staged == 0:
            return None
        self.run("commit", "--no-verify", "-m", message)
        return self.head()

    def push(self, branch: str) -> None:
        self.run("push", "origin", f"HEAD:refs/heads/{branch}", auth=True)


def open_draft_pull_request(
    *, api_url: str, token: str, repo: str, head: str, base: str, title: str, body: str
) -> tuple[int, str]:
    """Open a draft PR, or return the one already open for ``head``."""
    if urlsplit(api_url).scheme != "https":
        raise GitError(f"refusing a non-https GitHub API URL: {api_url}")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    payload = {"title": title, "head": head, "base": base, "body": body, "draft": True}
    request = urllib.request.Request(  # noqa: S310 - scheme checked above
        f"{api_url.rstrip('/')}/repos/{repo}/pulls",
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:  # noqa: S310
            data = json.load(resp)
            return data["number"], data["html_url"]
    except urllib.error.HTTPError as exc:
        if exc.code != 422:
            raise
    owner = repo.split("/", 1)[0]
    lookup = urllib.request.Request(  # noqa: S310 - scheme checked above
        f"{api_url.rstrip('/')}/repos/{repo}/pulls?state=open&head={owner}:{head}",
        headers=headers,
    )
    with urllib.request.urlopen(lookup, timeout=30) as resp:  # noqa: S310
        existing = json.load(resp)
    if not existing:
        raise GitError(f"GitHub refused to open a PR for {head} and none is open")
    return existing[0]["number"], existing[0]["html_url"]
