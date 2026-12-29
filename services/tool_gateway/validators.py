"""路径与范围校验（docs/04 第 5.3 节）。

Agent 传入的路径参数一律先规范化再校验：禁止绝对路径、家目录、父目录跳转与以 `-` 开头的
参数；命中敏感路径或 ignore 规则的路径直接拒绝。结果层面仍按项目路径规则二次过滤，
保证越界内容不会进入返回结果。
"""

from __future__ import annotations

from services.project.ignore_rules import PathRules, normalize_rel_path
from services.tool_gateway.errors import PATH_NOT_AUTHORIZED, ToolError


def ensure_path_argument(path: str, rules: PathRules) -> str:
    """校验单个路径参数（通配或具体路径），返回规范化后的相对路径。"""
    text = path.strip()
    if not text or "\x00" in text or text.startswith(("/", "~", "-")):
        raise ToolError(PATH_NOT_AUTHORIZED, "路径越权", details={"path": path})
    if ".." in text.replace("\\", "/").split("/"):
        raise ToolError(PATH_NOT_AUTHORIZED, "路径越权", details={"path": path})

    normalized = normalize_rel_path(text)
    if rules.is_sensitive(normalized) or rules.is_ignored(normalized):
        raise ToolError(
            PATH_NOT_AUTHORIZED,
            "路径命中敏感文件或 ignore 规则",
            details={"path": path},
        )
    return normalized
