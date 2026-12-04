# Copyright 2026 Marimo. All rights reserved.
"""Serve marimo's bundled Agent Skills over MCP (SEP-2640)."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from mcp import MCPError, types
from mcp.types import INVALID_PARAMS, RequestParams, Result

from marimo._server.ai.skills import utils as skills_utils

if TYPE_CHECKING:
    from mcp.server.context import ServerRequestContext
    from mcp.server.lowlevel.server import Server

EXTENSION = "io.modelcontextprotocol/skills"
_SKILLS_ROOT = Path(skills_utils.__file__).parent
_BUNDLED_SKILLS = ("marimo-pair",)


class _SkillGetParams(RequestParams):
    uri: str | None = None
    name: str | None = None


class _ListSkillsResult(Result):
    skills: list[dict[str, Any]]


class _GetSkillResult(Result):
    skill: dict[str, Any]


@cache
def _load_skills() -> tuple[dict[str, dict[str, Any]], dict[str, Path]]:
    skills: dict[str, dict[str, Any]] = {}
    resources: dict[str, Path] = {}
    for skill_dir_name in _BUNDLED_SKILLS:
        skill_dir = _SKILLS_ROOT / skill_dir_name
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            continue
        meta = _frontmatter(skill_file.read_text(encoding="utf-8"))
        name = str(meta.get("name") or skill_dir_name)
        description = str(meta.get("description") or "").strip()
        skill_uri = f"skill://{name}/SKILL.md"
        skill_resources: list[str] = []
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(skill_dir).as_posix()
            uri = f"skill://{name}/{rel}"
            resources[uri] = path
            skill_resources.append(uri)
        skills[name] = {
            "name": name,
            "description": description,
            "uri": skill_uri,
            "resources": skill_resources,
        }
    return skills, resources


def _frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    parsed = yaml.safe_load(parts[1])
    return parsed if isinstance(parsed, dict) else {}


def serve_skills(server: Server[Any]) -> None:
    """Register SEP-2640 Skills over MCP handlers and resources on `server`."""
    skills, resources = _load_skills()

    async def list_skills(
        ctx: ServerRequestContext[Any], params: RequestParams
    ) -> _ListSkillsResult:
        del ctx, params
        return _ListSkillsResult(
            skills=[
                {
                    "name": item["name"],
                    "description": item["description"],
                    "uri": item["uri"],
                }
                for item in skills.values()
            ]
        )

    async def get_skill(
        ctx: ServerRequestContext[Any], params: _SkillGetParams
    ) -> _GetSkillResult:
        del ctx
        found = next(
            (
                item
                for item in skills.values()
                if (params.name and item["name"] == params.name)
                or (params.uri and item["uri"] == params.uri)
            ),
            None,
        )
        if found is None:
            raise MCPError(INVALID_PARAMS, "Unknown skill")
        return _GetSkillResult(skill=found)

    async def list_resources(
        ctx: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListResourcesResult:
        del ctx, params
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    name=uri.removeprefix("skill://"),
                    uri=uri,
                    mime_type="text/markdown",
                )
                for uri in resources
            ]
        )

    async def read_resource(
        ctx: ServerRequestContext[Any],
        params: types.ReadResourceRequestParams,
    ) -> types.ReadResourceResult:
        del ctx
        uri = str(params.uri)
        path = resources.get(uri)
        if path is None:
            raise MCPError(INVALID_PARAMS, f"Unknown resource: {uri}")
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=uri,
                    mime_type="text/markdown",
                    text=path.read_text(encoding="utf-8"),
                )
            ]
        )

    server.extensions[EXTENSION] = {}
    server.add_request_handler("skills/list", RequestParams, list_skills)
    server.add_request_handler("skills/get", _SkillGetParams, get_skill)
    server.add_request_handler(
        "resources/list", types.PaginatedRequestParams, list_resources
    )
    server.add_request_handler(
        "resources/read", types.ReadResourceRequestParams, read_resource
    )
