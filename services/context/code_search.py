"""代码检索：ripgrep 子进程封装，结果统一为 Evidence（docs/04 第 6 节）。

约束：限制并发、输出大小与超时；命中结果按项目路径规则二次过滤（ignore 与敏感路径硬拦截）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from packages.common.config import get_settings
from packages.common.errors import InvalidArgumentError, UpstreamError
from packages.schemas.evidence import Evidence, compute_snippet_hash, make_evidence_id
from services.project.ignore_rules import DEFAULT_IGNORE_PATTERNS, PathRules

MAX_PATTERN_LENGTH = 200
MAX_RESULTS_LIMIT = 200
MAX_CONTEXT_LINES = 20

_CONCURRENCY = asyncio.Semaphore(4)


@dataclass(frozen=True)
class CodeQuery:
    pattern: str
    regex: bool = False
    word_boundary: bool = False
    case_sensitive: bool = True
    file_globs: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    max_results: int = 50
    context_lines: int = 2

    def validate(self) -> None:
        if not self.pattern or not self.pattern.strip():
            raise InvalidArgumentError("检索关键词不能为空")
        if len(self.pattern) > MAX_PATTERN_LENGTH:
            raise InvalidArgumentError("检索关键词过长", details={"max_length": MAX_PATTERN_LENGTH})
        if not 1 <= self.max_results <= MAX_RESULTS_LIMIT:
            raise InvalidArgumentError("max_results 超出范围", details={"max": MAX_RESULTS_LIMIT})
        if not 0 <= self.context_lines <= MAX_CONTEXT_LINES:
            raise InvalidArgumentError("context_lines 超出范围", details={"max": MAX_CONTEXT_LINES})
        for glob in (*self.file_globs, *self.paths):
            path = PureWindowsPath(glob)
            if glob.startswith("-") or path.anchor or ".." in path.parts:
                raise InvalidArgumentError("路径范围非法", details={"path": glob})


@dataclass
class CodeSearchResult:
    matches: list[Evidence] = field(default_factory=list)
    total: int = 0
    truncated: bool = False


class CodeSearcher:
    """在只读基线目录上执行 ripgrep 检索。"""

    def __init__(
        self,
        *,
        ripgrep_bin: str | None = None,
        max_file_bytes: int = 1_048_576,
        max_output_bytes: int = 8 * 1024 * 1024,
        timeout: float = 30.0,
    ) -> None:
        self._bin = ripgrep_bin if ripgrep_bin is not None else get_settings().ripgrep_bin
        self._max_file_bytes = max_file_bytes
        self._max_output_bytes = max_output_bytes
        self._timeout = timeout

    async def search(
        self,
        *,
        root: Path,
        commit: str,
        query: CodeQuery,
        rules: PathRules,
        path_filter: Callable[[str], bool] | None = None,
    ) -> CodeSearchResult:
        """在基线目录上检索；path_filter 缺省按代码检索范围过滤（文档检索由调用方传入）。"""
        query.validate()
        args = [
            self._bin,
            "--json",
            "--no-messages",
            "--max-columns=4096",
            f"--max-filesize={self._max_file_bytes}",
            f"--context={query.context_lines}",
        ]
        if not query.regex:
            args.append("--fixed-strings")
        if query.word_boundary:
            args.append("--word-regexp")
        if not query.case_sensitive:
            args.append("--ignore-case")
        for pattern in DEFAULT_IGNORE_PATTERNS:
            args.extend(["--glob", f"!{pattern}"])
        for glob in query.file_globs:
            args.extend(["--glob", glob])
        args.extend(["--regexp", query.pattern, "--"])
        args.extend(query.paths or ["."])

        async with _CONCURRENCY:
            output, output_truncated = await self._run(args, root)

        lines_by_path: dict[str, dict[int, str]] = {}
        match_lines: list[tuple[str, int]] = []
        for raw_line in output.splitlines():
            if not raw_line:
                continue
            try:
                event = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            event_type = event.get("type")
            if event_type not in {"match", "context"}:
                continue
            data = event.get("data", {})
            path = data.get("path", {}).get("text")
            line_number = data.get("line_number")
            text = data.get("lines", {}).get("text")
            if not path or not isinstance(line_number, int) or text is None:
                continue
            lines_by_path.setdefault(path, {})[line_number] = text
            if event_type == "match":
                match_lines.append((path, line_number))

        result = CodeSearchResult(truncated=output_truncated)
        seen: set[tuple[str, int]] = set()
        allowed = path_filter or rules.is_searchable
        for path, line_number in match_lines:
            if (path, line_number) in seen:
                continue
            seen.add((path, line_number))

            # Windows 的 rg 目录搜索返回 .\src\...，快照和 Git 索引使用 src/...。
            relative = Path(path).as_posix()
            if not allowed(relative):
                continue

            available = lines_by_path[path]
            start = line_number
            while start - 1 >= line_number - query.context_lines and (start - 1) in available:
                start -= 1
            end = line_number
            while end + 1 <= line_number + query.context_lines and (end + 1) in available:
                end += 1
            snippet = "".join(available[index] for index in range(start, end + 1)).rstrip("\n")
            snippet_hash = compute_snippet_hash(snippet)

            result.total += 1
            if len(result.matches) >= query.max_results:
                result.truncated = True
                continue
            result.matches.append(
                Evidence(
                    evidence_id=make_evidence_id(relative, str(start), str(end), snippet_hash),
                    type="code",
                    path=relative,
                    line_start=start,
                    line_end=end,
                    commit=commit,
                    snippet_hash=snippet_hash,
                    snippet=snippet,
                    source="keyword",
                )
            )
        return result

    async def _spawn(self, *args: str, root: Path | None = None) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(
                *args,
                cwd=root,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            if root is not None and not await asyncio.to_thread(root.is_dir):
                raise UpstreamError("检索基线目录不存在，请重新同步项目") from exc
            raise UpstreamError(
                "找不到 ripgrep，请安装 rg 或配置 EDA_RIPGREP_BIN 后重启 Worker",
                details={"reason": "ripgrep_missing"},
            ) from exc

    async def _run(self, args: list[str], root: Path) -> tuple[str, bool]:
        process = await self._spawn(*args, root=root)
        stdout_stream = process.stdout
        stderr_stream = process.stderr
        if stdout_stream is None or stderr_stream is None:
            process.kill()
            await process.wait()
            raise UpstreamError("代码检索子进程创建失败")

        chunks: list[bytes] = []
        size = 0
        truncated = False
        stderr_task = asyncio.create_task(stderr_stream.read())

        async def _read_stdout() -> None:
            nonlocal size, truncated
            while True:
                chunk = await stdout_stream.read(65536)
                if not chunk:
                    return
                size += len(chunk)
                if size > self._max_output_bytes:
                    truncated = True
                    process.kill()
                    return
                chunks.append(chunk)

        try:
            await asyncio.wait_for(_read_stdout(), timeout=self._timeout)
        except TimeoutError:
            process.kill()
            await process.wait()
            await stderr_task
            raise UpstreamError("代码检索超时", details={"timeout": self._timeout}) from None

        stderr = await stderr_task
        await process.wait()
        exit_code = process.returncode
        # rg 退出码 1 表示无匹配；2 表示执行错误
        if exit_code not in (0, 1) and not truncated:
            raise UpstreamError(
                "代码检索执行失败",
                details={
                    "exit_code": exit_code,
                    "stderr": stderr.decode("utf-8", errors="replace")[-1000:],
                },
            )
        return b"".join(chunks).decode("utf-8", errors="replace"), truncated

    async def version(self) -> str:
        process = await self._spawn(self._bin, "--version")
        stdout, _ = await process.communicate()
        if process.returncode != 0:
            raise UpstreamError("ripgrep 不可用", details={"bin": self._bin})
        return stdout.decode("utf-8", errors="replace").splitlines()[0].strip()
