"""路径规则：ignore、敏感路径硬拦截与包含范围匹配。

所有路径都是相对仓库根的 POSIX 路径。匹配语义接近 gitignore：无 `/` 的模式匹配任意层级，
带 `/` 的模式匹配完整相对路径，命中目录即命中其全部子路径。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from packages.common.errors import InvalidArgumentError

# 默认不入索引的路径：依赖目录、构建产物、锁文件与二进制
DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    ".git",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "vendor",
    "__pycache__",
    ".venv",
    "*.min.js",
    "*.min.css",
    "*.map",
    "*.pyc",
    "*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
)

# 敏感路径：即使项目未声明 ignore，工具层也一律硬拦截（docs/04 第 5.3 节）
SENSITIVE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.secret",
    "id_rsa",
    "id_ed25519",
    ".npmrc",
    ".netrc",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets/**",
    ".git/config",
)

_CATCH_ALL_PATTERNS = frozenset({"*", "**", "**/*", "**/**"})


def normalize_rel_path(path: str) -> str:
    """规范化相对路径：去掉前导 `./` 与重复斜杠、去掉结尾斜杠。"""
    parts = [part for part in path.replace("\\", "/").split("/") if part not in ("", ".")]
    return "/".join(parts)


def _segment_regex(segment: str) -> str:
    return "".join(
        ".*" if char == "*" else "." if char == "?" else re.escape(char) for char in segment
    )


def _translate(pattern: str) -> str:
    """把 glob 模式翻译为匹配完整相对路径的正则。"""
    segments = pattern.split("/")
    parts: list[str] = []
    for index, segment in enumerate(segments):
        is_last = index == len(segments) - 1
        if segment == "**":
            parts.append(".*" if is_last else "(?:[^/]+/)*")
            continue
        body = _segment_regex(segment)
        parts.append(body if is_last else f"{body}/")
    return "".join(parts)


class _Pattern:
    def __init__(self, pattern: str, *, any_level: bool) -> None:
        self.raw = pattern
        # 无 `/` 的模式在 ignore 语义下匹配任意层级；在包含范围语义下只匹配根路径
        self._any_level = any_level and "/" not in pattern
        self._path_regex = re.compile(f"(?:{_translate(pattern)})")
        self._segment_regex = re.compile(f"(?:{_segment_regex(pattern)})")

    def matches(self, path: str) -> bool:
        segments = path.split("/")
        if self._any_level:
            return any(self._segment_regex.fullmatch(segment) for segment in segments)
        # 命中目录即命中其全部子路径
        return any(
            self._path_regex.fullmatch("/".join(segments[: index + 1]))
            for index in range(len(segments))
        )


def _compile(patterns: Iterable[str], *, any_level: bool) -> tuple[_Pattern, ...]:
    return tuple(
        _Pattern(normalize_rel_path(pattern), any_level=any_level)
        for pattern in patterns
        if pattern
    )


class GlobMatcher:
    """检索范围通配匹配：无 `/` 的模式匹配任意层级，带 `/` 的模式匹配完整相对路径。"""

    def __init__(self, patterns: Sequence[str]) -> None:
        self._patterns = _compile(patterns, any_level=True)

    def matches(self, path: str) -> bool:
        normalized = normalize_rel_path(path)
        return any(pattern.matches(normalized) for pattern in self._patterns)


def validate_patterns(patterns: Sequence[str], *, field: str) -> list[str]:
    """校验路径模式：禁止绝对路径、父目录跳转与全量排除。"""
    normalized: list[str] = []
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            raise InvalidArgumentError(
                f"{field} 中的模式必须是非空字符串", details={"field": field}
            )
        if "\x00" in pattern:
            raise InvalidArgumentError(
                f"{field} 中的模式包含非法字符", details={"pattern": pattern}
            )
        candidate = normalize_rel_path(pattern)
        if pattern.startswith("/") or pattern.startswith("~"):
            raise InvalidArgumentError(
                f"{field} 不允许绝对路径", details={"field": field, "pattern": pattern}
            )
        if ".." in candidate.split("/"):
            raise InvalidArgumentError(
                f"{field} 不允许父目录跳转", details={"field": field, "pattern": pattern}
            )
        if candidate in _CATCH_ALL_PATTERNS and field == "context.ignore":
            raise InvalidArgumentError(
                "ignore 规则不得排除全部文件", details={"field": field, "pattern": pattern}
            )
        normalized.append(candidate)
    return normalized


class PathRules:
    """项目路径规则：包含范围、ignore 与敏感路径。"""

    def __init__(
        self,
        *,
        code_include: Sequence[str] = (),
        documents: Sequence[str] = (),
        ignore: Sequence[str] = (),
    ) -> None:
        self._code_include_raw = tuple(code_include)
        self._documents_raw = tuple(documents)
        self._ignore_raw = tuple(ignore)
        self._code_include = _compile(code_include, any_level=False)
        self._documents = _compile(documents, any_level=False)
        self._ignore = _compile([*DEFAULT_IGNORE_PATTERNS, *ignore], any_level=True)
        self._sensitive = _compile(SENSITIVE_PATTERNS, any_level=True)

    @property
    def code_include_patterns(self) -> tuple[str, ...]:
        return self._code_include_raw

    @property
    def document_patterns(self) -> tuple[str, ...]:
        return self._documents_raw

    @property
    def ignore_patterns(self) -> tuple[str, ...]:
        return self._ignore_raw

    def is_sensitive(self, path: str) -> bool:
        normalized = normalize_rel_path(path)
        return any(pattern.matches(normalized) for pattern in self._sensitive)

    def is_ignored(self, path: str) -> bool:
        normalized = normalize_rel_path(path)
        return any(pattern.matches(normalized) for pattern in self._ignore)

    def is_code_included(self, path: str) -> bool:
        return self._included(path, self._code_include)

    def is_document_included(self, path: str) -> bool:
        return self._included(path, self._documents)

    def is_searchable(self, path: str) -> bool:
        """代码检索范围：命中包含范围，且未被 ignore 与敏感规则拦截。"""
        normalized = normalize_rel_path(path)
        if self.is_sensitive(normalized) or self.is_ignored(normalized):
            return False
        return not self._code_include or self._included(normalized, self._code_include)

    def is_document_searchable(self, path: str) -> bool:
        """文档检索范围：命中 context.documents，且未被 ignore 与敏感规则拦截。"""
        normalized = normalize_rel_path(path)
        if self.is_sensitive(normalized) or self.is_ignored(normalized):
            return False
        return self._included(normalized, self._documents)

    def _included(self, path: str, patterns: tuple[_Pattern, ...]) -> bool:
        normalized = normalize_rel_path(path)
        return any(pattern.matches(normalized) for pattern in patterns)


def build_path_rules(context_config: dict[str, object]) -> PathRules:
    """从项目 context 配置构造路径规则。"""

    def _patterns(key: str) -> list[str]:
        value = context_config.get(key) or []
        if not isinstance(value, list):
            raise InvalidArgumentError(
                f"context.{key} 必须是列表", details={"field": f"context.{key}"}
            )
        return validate_patterns([str(item) for item in value], field=f"context.{key}")

    return PathRules(
        code_include=_patterns("code_include"),
        documents=_patterns("documents"),
        ignore=_patterns("ignore"),
    )
