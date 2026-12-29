"""项目类只读工具：project_list、project_info（docs/02 第 4.1 节）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from packages.permissions.roles import PermissionLevel
from services.tool_gateway.registry import ToolContext, ToolSpec


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def project_list(ctx: ToolContext, _args: EmptyArgs) -> dict[str, Any]:
    """只返回可见项目：配置已审核生效且未停用。"""
    projects = await ctx.projects.list(active_only=True)
    return {
        "projects": [
            {
                "project_id": item.project_key,
                "name": item.name,
                "description": item.description,
                "default_branch": item.default_branch,
                "privacy_level": item.privacy_level,
            }
            for item in projects
        ],
        "total": len(projects),
    }


async def project_info(ctx: ToolContext, _args: EmptyArgs) -> dict[str, Any]:
    """项目配置；凭证不写入配置，因此也不返回。"""
    project = ctx.project
    return {
        "project_id": project.project_key,
        "name": project.name,
        "description": project.description,
        "repository": {
            "provider": project.repo_provider,
            "url": project.repository_url,
            "default_branch": project.default_branch,
            "protected_branches": list(project.protected_branches),
        },
        "tech_stack": dict(project.tech_stack),
        "commands": dict(project.commands),
        "context": dict(project.context_config),
        "permissions": dict(project.permissions),
        "limits": dict(project.limits),
        "privacy_level": project.privacy_level,
        "config_version": project.config_version,
    }


PROJECT_LIST = ToolSpec(
    name="project_list",
    permission_level=PermissionLevel.READ,
    args_model=EmptyArgs,
    handler=project_list,
    requires_snapshot=False,
)

PROJECT_INFO = ToolSpec(
    name="project_info",
    permission_level=PermissionLevel.READ,
    args_model=EmptyArgs,
    handler=project_info,
    requires_snapshot=False,
)
