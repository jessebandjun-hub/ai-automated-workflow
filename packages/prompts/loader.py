"""Prompt 加载与版本解析（docs/02 第 3 节）。

Prompt 存于本目录，按 agent 命名；文件头部 YAML front matter 声明 version。
通用「不可违反条款」由平台在运行时统一拼接在 Agent Prompt 之前，不由 Agent 自行修改。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from packages.common.errors import InvalidArgumentError, NotFoundError

PROMPTS_DIR = Path(__file__).resolve().parent
COMMON_PROMPT_FILE = "common.md"
_FRONTMATTER = "---"


@dataclass(frozen=True)
class PromptDocument:
    agent: str
    version: str
    body: str


def _ensure_safe_agent(agent: str) -> None:
    if not agent or "/" in agent or "\\" in agent or agent.startswith("."):
        raise InvalidArgumentError("Agent 名称非法", details={"agent": agent})


def _split_front_matter(text: str, *, source: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FRONTMATTER:
        raise InvalidArgumentError("Prompt 缺少 front matter", details={"file": source})

    end = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == _FRONTMATTER), None
    )
    if end is None:
        raise InvalidArgumentError("Prompt front matter 未闭合", details={"file": source})

    try:
        meta = yaml.safe_load("\n".join(lines[1:end])) or {}
    except yaml.YAMLError as exc:
        raise InvalidArgumentError(
            "Prompt front matter 不是合法的 YAML",
            details={"file": source, "reason": str(exc)},
        ) from exc
    if not isinstance(meta, dict):
        raise InvalidArgumentError("Prompt front matter 必须是映射", details={"file": source})
    return meta, "\n".join(lines[end + 1 :]).strip()


def load_common_clauses(directory: Path = PROMPTS_DIR) -> str:
    path = directory / COMMON_PROMPT_FILE
    if not path.is_file():
        raise NotFoundError("缺少通用不可违反条款", details={"file": path.name})
    return path.read_text(encoding="utf-8").strip()


def load_prompt(agent: str, directory: Path = PROMPTS_DIR) -> PromptDocument:
    """读取单个 Agent 的 Prompt；文件缺失、缺少 version 或正文为空均报错。"""
    _ensure_safe_agent(agent)
    path = directory / f"{agent}.md"
    if not path.is_file():
        raise NotFoundError("Prompt 不存在", details={"agent": agent, "file": path.name})

    meta, body = _split_front_matter(path.read_text(encoding="utf-8"), source=path.name)
    version = meta.get("version")
    if not isinstance(version, str) or not version.strip():
        raise InvalidArgumentError("Prompt front matter 缺少 version", details={"file": path.name})
    if not body:
        raise InvalidArgumentError("Prompt 正文为空", details={"file": path.name})
    return PromptDocument(agent=agent, version=version.strip(), body=body)


def build_system_prompt(agent: str, directory: Path = PROMPTS_DIR) -> PromptDocument:
    """通用条款 + Agent Prompt；版本取 Agent Prompt 的 version。"""
    document = load_prompt(agent, directory)
    clauses = load_common_clauses(directory)
    return PromptDocument(
        agent=agent, version=document.version, body=f"{clauses}\n\n{document.body}"
    )
