"""文档加载：按项目 context.documents 范围读取文件并切分（docs/04 第 6 节）。

方法为同步实现，调用方（索引器）在异步上下文中用线程池执行，避免阻塞事件循环。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from services.context.chunker import Chunk, chunk_code, chunk_markdown
from services.context.repo_cache import TreeEntry
from services.project.ignore_rules import PathRules

DOC_TYPE_BY_SUFFIX: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".rst": "text",
    ".yaml": "api_spec",
    ".yml": "api_spec",
    ".json": "api_spec",
}

_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class LoadedDocument:
    path: str
    title: str | None
    doc_type: str
    blob_hash: str
    commit_sha: str
    chunks: list[Chunk]


class DocumentLoader:
    """从只读基线目录加载文档与代码文件并切分。"""

    def __init__(self, *, max_file_bytes: int = 1_048_576) -> None:
        self._max_file_bytes = max_file_bytes

    @property
    def max_file_bytes(self) -> int:
        return self._max_file_bytes

    def read_text(self, mirror_root: Path, path: str) -> str | None:
        """读取基线内的文本文件；越界、符号链接、二进制与超大文件一律跳过。"""
        candidate = mirror_root / path
        # realpath 会消解符号链接，因此必须先按原路径判断，否则仓库内符号链接会被静默跟随
        if candidate.is_symlink():
            return None
        resolved = Path(os.path.realpath(candidate))
        root = Path(os.path.realpath(mirror_root))
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        if resolved.stat().st_size > self._max_file_bytes:
            return None
        content = resolved.read_bytes()
        if b"\x00" in content:
            return None
        return content.decode("utf-8", errors="replace")

    def load_document(
        self, *, mirror_root: Path, entry: TreeEntry, commit_sha: str
    ) -> LoadedDocument | None:
        doc_type = DOC_TYPE_BY_SUFFIX.get(PurePosixPath(entry.path).suffix.lower())
        if doc_type is None:
            return None
        text = self.read_text(mirror_root, entry.path)
        if text is None:
            return None

        title_match = _H1.search(text)
        title = title_match.group(1).strip() if title_match else PurePosixPath(entry.path).name
        chunks = (
            chunk_markdown(path=entry.path, text=text, blob_hash=entry.blob_hash)
            if doc_type == "markdown"
            else chunk_code(path=entry.path, text=text, blob_hash=entry.blob_hash, symbols=[])
        )
        return LoadedDocument(
            path=entry.path,
            title=title,
            doc_type=doc_type,
            blob_hash=entry.blob_hash,
            commit_sha=commit_sha,
            chunks=chunks,
        )

    def iter_documents(
        self,
        *,
        mirror_root: Path,
        entries: Sequence[TreeEntry],
        rules: PathRules,
        commit_sha: str,
    ) -> Iterator[LoadedDocument]:
        for entry in entries:
            if entry.size > self._max_file_bytes:
                continue
            if rules.is_sensitive(entry.path) or rules.is_ignored(entry.path):
                continue
            if not rules.is_document_included(entry.path):
                continue
            document = self.load_document(
                mirror_root=mirror_root, entry=entry, commit_sha=commit_sha
            )
            if document is not None:
                yield document
