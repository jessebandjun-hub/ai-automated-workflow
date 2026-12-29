"""Git 类只读工具：git_log、git_diff（docs/02 第 4.1、4.5 节）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from packages.permissions.roles import PermissionLevel
from services.project.ignore_rules import GlobMatcher
from services.tool_gateway.errors import (
    INVALID_ARGUMENT,
    RESULT_TOO_LARGE,
    SNAPSHOT_MISMATCH,
    ToolError,
)
from services.tool_gateway.registry import ToolContext, ToolSpec, require_snapshot

MAX_LOG_SPAN = timedelta(days=730)
MAX_DIFF_PATHS = 500
DEFAULT_DIFF_BYTES = 2 * 1024 * 1024


class GitLogArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: str | None = Field(default=None, max_length=200)
    since: str | None = None
    until: str | None = None
    path_globs: list[str] = Field(default_factory=list)
    max_count: int = Field(default=50, ge=1, le=200)


class GitDiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base: str = Field(min_length=1, max_length=200)
    head: str | None = Field(default=None, max_length=200)
    path_globs: list[str] = Field(default_factory=list)
    max_bytes: int = Field(default=DEFAULT_DIFF_BYTES, ge=1024, le=DEFAULT_DIFF_BYTES)


def _parse_time(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(
            INVALID_ARGUMENT, "时间格式非法", details={"field": field, "value": value}
        ) from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


async def git_log(ctx: ToolContext, args: GitLogArgs) -> dict[str, Any]:
    """提交记录：限制返回条数与时间跨度（≤ 2 年）。"""
    snapshot = require_snapshot(ctx)
    if args.since and args.until:
        span = _parse_time(args.until, "until") - _parse_time(args.since, "since")
        if span > MAX_LOG_SPAN:
            raise ToolError(
                INVALID_ARGUMENT,
                "时间跨度不得超过 2 年",
                details={"max_days": MAX_LOG_SPAN.days},
            )

    branch = args.branch or snapshot.branch
    commits = await ctx.git.log(
        ref=branch,
        max_count=args.max_count,
        since=args.since,
        until=args.until,
        path_globs=args.path_globs,
    )
    return {
        "branch": branch,
        "commits": [
            {
                "sha": commit.sha,
                "author": commit.author,
                "authored_at": commit.authored_at,
                "subject": commit.subject,
            }
            for commit in commits
        ],
        "total": len(commits),
        "truncated": len(commits) >= args.max_count,
    }


async def git_diff(ctx: ToolContext, args: GitDiffArgs) -> dict[str, Any]:
    """代码变更：base/head 必须在快照历史内；diff 只包含检索范围内的文件。"""
    snapshot = require_snapshot(ctx)
    head = args.head or snapshot.commit
    for ref in (args.base, head):
        if not await ctx.git.is_ancestor(ref, snapshot.commit):
            raise ToolError(
                SNAPSHOT_MISMATCH,
                "base/head 必须是快照内的 Commit",
                details={"ref": ref, "snapshot_commit": snapshot.commit},
            )

    paths: list[str] = []
    for change in await ctx.git.changed_files(args.base, head):
        for candidate in (change.path, change.old_path):
            if candidate and candidate not in paths and ctx.rules.is_searchable(candidate):
                paths.append(candidate)
    if args.path_globs:
        matcher = GlobMatcher(args.path_globs)
        paths = [path for path in paths if matcher.matches(path)]

    if len(paths) > MAX_DIFF_PATHS:
        raise ToolError(
            RESULT_TOO_LARGE,
            "变更文件过多，请缩小范围",
            details={"files": len(paths), "max_files": MAX_DIFF_PATHS},
        )
    if not paths:
        return {
            "base": args.base,
            "head": head,
            "files": 0,
            "diff": "",
            "truncated": False,
            "size_bytes": 0,
        }

    result = await ctx.git.diff(
        base=args.base, head=head, path_globs=paths, max_bytes=args.max_bytes
    )
    return {
        "base": args.base,
        "head": head,
        "files": len(paths),
        "diff": result.text,
        "truncated": result.truncated,
        "size_bytes": result.size_bytes,
    }


GIT_LOG = ToolSpec(
    name="git_log",
    permission_level=PermissionLevel.READ,
    args_model=GitLogArgs,
    handler=git_log,
    path_fields=("path_globs",),
)

GIT_DIFF = ToolSpec(
    name="git_diff",
    permission_level=PermissionLevel.READ,
    args_model=GitDiffArgs,
    handler=git_diff,
    path_fields=("path_globs",),
)
