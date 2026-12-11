"""Who owns a repository, and what that team's agent is allowed to do.

Two backends:

* ``StaticCatalog``: a YAML file, handy for a pilot and for tests.
* ``BackstageCatalog``: reads ownership and settings from the Backstage
  software catalog. Onboarding a repo is then a Backstage self-service
  template that adds annotations to ``catalog-info.yaml`` (see
  ``examples/backstage``), with no change to the platform.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

import httpx
import yaml

from .models import DataClassification, TaskType, Team

ANNOTATION_PREFIX = "coding-agent/"


class Catalog(Protocol):
    def team_for_repo(self, repo: str) -> Team | None: ...

    def repo_for_jira_project(self, project_key: str) -> str | None: ...


def _team_from_mapping(name: str, cfg: Mapping[str, Any], repos: frozenset[str]) -> Team:
    task_types = cfg.get("enabled_task_types")
    return Team(
        name=name,
        litellm_team_id=str(cfg["litellm_team_id"]),
        repos=repos,
        enabled_task_types=(
            frozenset(TaskType(t) for t in task_types) if task_types else frozenset(TaskType)
        ),
        data_classification=DataClassification(cfg.get("data_classification", "internal")),
        max_concurrent_runs=int(cfg.get("max_concurrent_runs", 3)),
        max_run_budget_usd=float(cfg.get("max_run_budget_usd", 5.0)),
        max_turns=int(cfg.get("max_turns", 80)),
        skills_repo=cfg.get("skills_repo"),
        skills_ref=str(cfg.get("skills_ref", "main")),
        mcp_servers=tuple(cfg.get("mcp_servers") or ()),
    )


class StaticCatalog:
    def __init__(self, data: Mapping[str, Any]):
        self._teams: dict[str, Team] = {}
        self._repo_owner: dict[str, str] = {}
        for name, cfg in (data.get("teams") or {}).items():
            repos = frozenset(cfg.get("repos") or ())
            self._teams[name] = _team_from_mapping(name, cfg, repos)
            for repo in repos:
                if repo in self._repo_owner:
                    raise ValueError(f"{repo} is listed under two teams")
                self._repo_owner[repo] = name
        self._jira_projects: dict[str, str] = dict(data.get("jira_projects") or {})

    @classmethod
    def from_file(cls, path: str | Path) -> StaticCatalog:
        return cls(yaml.safe_load(Path(path).read_text()) or {})

    def team_for_repo(self, repo: str) -> Team | None:
        owner = self._repo_owner.get(repo)
        return self._teams[owner] if owner else None

    def repo_for_jira_project(self, project_key: str) -> str | None:
        return self._jira_projects.get(project_key)


class BackstageCatalog:
    """Ownership from Backstage.

    A component is onboarded when its entity has the annotations
    ``github.com/project-slug: org/repo`` and ``coding-agent/enabled: "true"``.
    The owning Group entity carries the team settings as ``coding-agent/*``
    annotations (``litellm-team-id``, ``task-types``, ``max-concurrent-runs``...).
    """

    def __init__(self, base_url: str, token: str, *, http: httpx.Client | None = None):
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._http = http or httpx.Client(timeout=10)

    def _query(self, *filters: str) -> list[dict[str, Any]]:
        resp = self._http.get(
            f"{self._base}/api/catalog/entities/by-query",
            headers=self._headers,
            params=[("filter", ",".join(filters))],
        )
        resp.raise_for_status()
        return resp.json().get("items", [])

    def _component_for_repo(self, repo: str) -> dict[str, Any] | None:
        items = self._query(
            "kind=component",
            f"metadata.annotations.github.com/project-slug={repo}",
            f"metadata.annotations.{ANNOTATION_PREFIX}enabled=true",
        )
        return items[0] if len(items) == 1 else None

    def team_for_repo(self, repo: str) -> Team | None:
        component = self._component_for_repo(repo)
        if component is None:
            return None
        owner_ref = (component.get("spec") or {}).get("owner", "")
        group = owner_ref.split("/")[-1].split(":")[-1]
        if not group:
            return None
        resp = self._http.get(
            f"{self._base}/api/catalog/entities/by-name/group/default/{group}",
            headers=self._headers,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        ann = (resp.json().get("metadata") or {}).get("annotations") or {}
        cfg = _annotations_to_config(ann)
        if "litellm_team_id" not in cfg:
            return None  # group not set up for the platform yet
        return _team_from_mapping(group, cfg, frozenset({repo}))

    def repo_for_jira_project(self, project_key: str) -> str | None:
        items = self._query(
            "kind=component",
            f"metadata.annotations.jira/project-key={project_key}",
            f"metadata.annotations.{ANNOTATION_PREFIX}jira-default=true",
        )
        if len(items) != 1:
            return None
        return ((items[0].get("metadata") or {}).get("annotations") or {}).get(
            "github.com/project-slug"
        )


def _annotations_to_config(ann: Mapping[str, str]) -> dict[str, Any]:
    def get(key: str) -> str | None:
        return ann.get(ANNOTATION_PREFIX + key)

    def csv(key: str) -> list[str] | None:
        value = get(key)
        return [v.strip() for v in value.split(",") if v.strip()] if value else None

    cfg: dict[str, Any] = {}
    for key, field in [
        ("litellm-team-id", "litellm_team_id"),
        ("data-classification", "data_classification"),
        ("max-concurrent-runs", "max_concurrent_runs"),
        ("max-run-budget-usd", "max_run_budget_usd"),
        ("max-turns", "max_turns"),
        ("skills-repo", "skills_repo"),
        ("skills-ref", "skills_ref"),
    ]:
        if get(key) is not None:
            cfg[field] = get(key)
    if csv("task-types"):
        cfg["enabled_task_types"] = csv("task-types")
    if csv("mcp-servers"):
        cfg["mcp_servers"] = csv("mcp-servers")
    return cfg
