"""命令白名单校验（docs/01 第 6.2 节）。

命令只允许出现在固定的键集合中，且必须以受信任的程序开头；任何 shell 元字符、
绝对路径与父目录跳转都直接拒绝，避免命令注入与越权读写。
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping

from packages.common.errors import InvalidArgumentError

# 允许声明的命令键；执行类工具只接受这些键，不接受自由命令字符串
ALLOWED_COMMAND_KEYS = frozenset({"install", "lint", "test", "build"})

# 允许作为命令首个词的程序
ALLOWED_PROGRAMS = frozenset(
    {
        "pnpm",
        "npm",
        "yarn",
        "npx",
        "node",
        "tsc",
        "vue-tsc",
        "vite",
        "eslint",
        "python",
        "python3",
        "pytest",
        "ruff",
        "mypy",
        "uv",
        "mvn",
        "gradle",
        "go",
        "cargo",
        "dotnet",
    }
)

# 一旦出现即拒绝的 shell 元字符与组合形态
FORBIDDEN_FRAGMENTS = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r", "&")

# 可直接执行任意代码的参数
BLOCKED_ARGS: dict[str, frozenset[str]] = {
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "python": frozenset({"-c"}),
    "python3": frozenset({"-c"}),
}


def _reject(command: str, reason: str) -> InvalidArgumentError:
    return InvalidArgumentError(
        "命令未通过白名单校验",
        details={"command": command, "reason": reason},
    )


def validate_command(key: str, command: str) -> None:
    """校验单条命令；不合法时抛出 InvalidArgumentError。"""
    if key not in ALLOWED_COMMAND_KEYS:
        raise InvalidArgumentError(
            "命令键不在白名单内",
            details={"key": key, "allowed": sorted(ALLOWED_COMMAND_KEYS)},
        )

    text = command.strip()
    if not text:
        raise _reject(command, "命令为空")
    if len(text) > 500:
        raise _reject(command, "命令过长")

    for fragment in FORBIDDEN_FRAGMENTS:
        if fragment in text:
            raise _reject(command, f"包含被禁止的字符或组合：{fragment!r}")

    try:
        tokens = shlex.split(text)
    except ValueError as exc:
        raise _reject(command, f"命令无法解析：{exc}") from exc

    if not tokens:
        raise _reject(command, "命令为空")

    program = tokens[0]
    if program not in ALLOWED_PROGRAMS:
        raise _reject(command, f"程序不在白名单内：{program}")

    blocked = BLOCKED_ARGS.get(program, frozenset())
    for token in tokens[1:]:
        if token in blocked:
            raise _reject(command, f"参数被禁止：{token}")
        if token.startswith("/") or token.startswith("~"):
            raise _reject(command, f"不允许绝对路径或家目录：{token}")
        if ".." in token.split("/"):
            raise _reject(command, f"不允许父目录跳转：{token}")


def validate_commands(commands: Mapping[str, str]) -> dict[str, str]:
    """校验 project.yaml 的 commands 段，返回规范化后的命令字典。"""
    if not isinstance(commands, Mapping):
        raise InvalidArgumentError("commands 必须是映射", details={"type": type(commands).__name__})

    unknown = sorted(set(commands) - ALLOWED_COMMAND_KEYS)
    if unknown:
        raise InvalidArgumentError(
            "命令键不在白名单内",
            details={"keys": unknown, "allowed": sorted(ALLOWED_COMMAND_KEYS)},
        )

    normalized: dict[str, str] = {}
    for key, command in commands.items():
        if not isinstance(command, str):
            raise InvalidArgumentError(
                "命令必须是字符串", details={"key": key, "type": type(command).__name__}
            )
        validate_command(key, command)
        normalized[key] = command.strip()
    return normalized
