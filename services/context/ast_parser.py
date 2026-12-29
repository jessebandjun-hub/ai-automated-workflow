"""语法解析：Tree-sitter 按语言加载 grammar，提取函数、类、变量与导入（docs/04 第 6 节）。

Vue 单文件组件先定位 `<script>` 块，再按其中的语言解析，行号换算回原文件。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, cast

from tree_sitter import Node, Parser
from tree_sitter_language_pack import get_parser

LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".vue": "vue",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
}

# 语言 → 定义节点类型 → 符号种类
_DEFINITIONS: dict[str, dict[str, str]] = {
    "python": {"function_definition": "function", "class_definition": "class"},
    "javascript": {
        "function_declaration": "function",
        "generator_function_declaration": "function",
        "class_declaration": "class",
        "method_definition": "method",
        "variable_declarator": "variable",
    },
    "typescript": {
        "function_declaration": "function",
        "generator_function_declaration": "function",
        "class_declaration": "class",
        "abstract_class_declaration": "class",
        "method_definition": "method",
        "variable_declarator": "variable",
        "interface_declaration": "interface",
        "type_alias_declaration": "type",
        "enum_declaration": "enum",
    },
    "java": {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "method_declaration": "method",
        "constructor_declaration": "method",
        "field_declaration": "variable",
    },
    "go": {
        "function_declaration": "function",
        "method_declaration": "method",
        "type_declaration": "type",
    },
    "rust": {
        "function_item": "function",
        "struct_item": "class",
        "enum_item": "enum",
        "trait_item": "interface",
    },
}
_DEFINITIONS["tsx"] = _DEFINITIONS["typescript"]

_FUNCTION_VALUES = frozenset({"arrow_function", "function_expression", "function"})
_IMPORT_NODES = frozenset({"import_statement", "import_from_statement", "import_declaration"})


@dataclass(frozen=True)
class SymbolDefinition:
    name: str
    kind: str
    path: str
    line_start: int
    line_end: int


@dataclass
class ParsedFile:
    language: str
    symbols: list[SymbolDefinition] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)


def _walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _node_text(node: Node) -> str:
    return node.text.decode("utf-8", errors="replace") if node.text is not None else ""


def _end_line(node: Node, offset: int) -> int:
    row, column = node.end_point
    # 节点以换行结尾时 end_point 落在下一行行首，行号需要回退一行
    return row + offset if column == 0 and row > node.start_point[0] else row + 1 + offset


class AstParser:
    """按文件后缀选择 grammar 并提取符号定义。"""

    def __init__(self) -> None:
        self._parsers: dict[str, Parser | None] = {}

    def supports(self, path: str) -> bool:
        return PurePosixPath(path).suffix.lower() in LANGUAGE_BY_SUFFIX

    def parse(self, *, path: str, content: bytes) -> ParsedFile | None:
        language = LANGUAGE_BY_SUFFIX.get(PurePosixPath(path).suffix.lower())
        if language is None:
            return None

        if language == "vue":
            return self._parse_vue(path, content)

        parser = self._parser(language)
        if parser is None:
            return None
        return self._extract(parser.parse(content).root_node, language, path, offset=0)

    def _parser(self, language: str) -> Parser | None:
        if language not in self._parsers:
            try:
                # 语言名来自受控映射表，运行时按 grammar 名称解析
                self._parsers[language] = get_parser(cast(Any, language))
            except Exception:
                # grammar 缺失时按「该语言无符号索引」降级，不影响其他语言
                self._parsers[language] = None
        return self._parsers[language]

    def _parse_vue(self, path: str, content: bytes) -> ParsedFile | None:
        vue_parser = self._parser("vue")
        if vue_parser is None:
            return None

        parsed = ParsedFile(language="vue")
        for node in _walk(vue_parser.parse(content).root_node):
            if node.type != "script_element":
                continue
            script_language = "javascript"
            for child in node.children:
                if child.type != "start_tag":
                    continue
                for attribute in child.children:
                    if attribute.type != "attribute":
                        continue
                    text = _node_text(attribute)
                    if text.startswith("lang="):
                        value = text.partition("=")[2].strip("\"'")
                        script_language = (
                            "tsx"
                            if value == "tsx"
                            else "typescript"
                            if value in {"ts", "typescript"}
                            else "javascript"
                        )
            raw_text = next((child for child in node.children if child.type == "raw_text"), None)
            if raw_text is None or raw_text.text is None:
                continue
            parser = self._parser(script_language)
            if parser is None:
                continue
            extracted = self._extract(
                parser.parse(raw_text.text).root_node,
                script_language,
                path,
                offset=raw_text.start_point[0],
            )
            parsed.symbols.extend(extracted.symbols)
            parsed.imports.extend(extracted.imports)
        return parsed

    def _extract(self, root: Node, language: str, path: str, *, offset: int) -> ParsedFile:
        definitions = _DEFINITIONS.get(language, {})
        parsed = ParsedFile(language=language)
        for node in _walk(root):
            if node.type in _IMPORT_NODES:
                module = self._import_module(node, language)
                if module:
                    parsed.imports.append(module)
                continue

            kind = definitions.get(node.type)
            if kind is None:
                continue
            symbol = self._symbol(node, language, kind, path, offset)
            if symbol is not None:
                parsed.symbols.append(symbol)
        return parsed

    def _symbol(
        self, node: Node, language: str, kind: str, path: str, offset: int
    ) -> SymbolDefinition | None:
        name_node = node.child_by_field_name("name")

        if node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            kind = (
                "function" if value is not None and value.type in _FUNCTION_VALUES else "variable"
            )
        elif node.type == "field_declaration":
            declarator = next(
                (child for child in node.children if child.type == "variable_declarator"), None
            )
            name_node = declarator.child_by_field_name("name") if declarator else None
        elif node.type == "type_declaration":
            spec = next((child for child in node.children if child.type == "type_spec"), None)
            name_node = spec.child_by_field_name("name") if spec else None
        elif language == "python" and kind == "function" and self._inside_class(node):
            kind = "method"

        if name_node is None:
            return None
        name = _node_text(name_node).strip()
        if not name:
            return None

        return SymbolDefinition(
            name=name,
            kind=kind,
            path=path,
            line_start=node.start_point[0] + 1 + offset,
            line_end=_end_line(node, offset),
        )

    @staticmethod
    def _inside_class(node: Node) -> bool:
        parent = node.parent
        while parent is not None:
            if parent.type == "class_definition":
                return True
            if parent.type == "function_definition":
                return False
            parent = parent.parent
        return False

    @staticmethod
    def _import_module(node: Node, language: str) -> str | None:
        if language == "python":
            module = node.child_by_field_name("module_name")
            if module is not None:
                return _node_text(module)
            names = [_node_text(child) for child in node.children if child.type == "dotted_name"]
            return ", ".join(names) if names else None

        if language in {"javascript", "typescript", "tsx"}:
            source = node.child_by_field_name("source")
            if source is not None:
                return _node_text(source).strip("\"'`")
            return None

        text = _node_text(node).strip().rstrip(";")
        for prefix in ("import ", "from "):
            if text.startswith(prefix):
                return text[len(prefix) :].strip()
        return None
