"""Git 仓库缓存：每项目一个 bare repo 增量 fetch，按 Commit 检出只读基线（docs/04 第 6 节）。

凭证只通过环境变量注入 git（不落库、不落磁盘、不进命令行参数），日志与错误信息一律脱敏。
"""

from __future__ import annotations

import asyncio
import base64
import errno
import os
import re
import shutil
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from packages.common.errors import InvalidArgumentError, NotFoundError, UpstreamError

_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@^~-]{0,199}$")
_PATH_PATTERN = re.compile(r"^[^\x00]{1,4096}$")
_FIELD_SEPARATOR = "\x1f"


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    author: str
    authored_at: str
    subject: str


@dataclass(frozen=True)
class TreeEntry:
    path: str
    blob_hash: str
    size: int


@dataclass(frozen=True)
class ChangedFile:
    status: str
    path: str
    old_path: str | None = None


@dataclass(frozen=True)
class DiffResult:
    text: str
    truncated: bool
    size_bytes: int


def _validate_ref(ref: str) -> str:
    if not _REF_PATTERN.fullmatch(ref):
        raise InvalidArgumentError("非法的 Git 引用", details={"ref": ref})
    return ref


def _validate_pathspecs(path_globs: Sequence[str]) -> list[str]:
    for glob in path_globs:
        if not _PATH_PATTERN.fullmatch(glob) or glob.startswith("-") or ".." in glob.split("/"):
            raise InvalidArgumentError("非法的路径范围", details={"path": glob})
    return list(path_globs)


class RepoCache:
    """单个项目的 Git 缓存与只读基线。"""

    def __init__(
        self,
        *,
        project_key: str,
        repository_url: str,
        cache_root: Path,
        mirror_root: Path,
        git_bin: str = "git",
        username: str = "oauth2",
        token: str = "",
        fetch_timeout: float = 600.0,
        command_timeout: float = 120.0,
    ) -> None:
        self._project_key = project_key
        self._repository_url = repository_url
        self._bare_path = cache_root / f"{project_key}.git"
        self._mirror_path = mirror_root / project_key
        self._lock_path = cache_root / f"{project_key}.lock"
        self._git_bin = git_bin
        self._username = username
        self._token = token
        self._fetch_timeout = fetch_timeout
        self._command_timeout = command_timeout

    @property
    def bare_path(self) -> Path:
        return self._bare_path

    @property
    def mirror_path(self) -> Path:
        return self._mirror_path

    # ------------------------------------------------------------------ 基础
    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["LC_ALL"] = "C"
        if self._token and self._repository_url.startswith(("http://", "https://")):
            # 通过环境变量注入 Authorization 头，避免凭证出现在进程参数与仓库配置中
            credentials = base64.b64encode(f"{self._username}:{self._token}".encode()).decode()
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {credentials}"
        return env

    def _sanitize(self, text: str) -> str:
        return text.replace(self._token, "***") if self._token else text

    async def _run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        limit_seconds: float | None = None,
        check: bool = True,
    ) -> tuple[str, str]:
        command = [self._git_bin, "-c", "core.quotepath=false", *args]
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(cwd) if cwd is not None else None,
            env=self._env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        limit = limit_seconds or self._command_timeout
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=limit)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise UpstreamError(
                "Git 命令执行超时", details={"args": list(args), "timeout": limit}
            ) from None

        out = stdout.decode("utf-8", errors="replace")
        err = self._sanitize(stderr.decode("utf-8", errors="replace"))
        if check and process.returncode != 0:
            raise UpstreamError(
                "Git 命令执行失败",
                details={
                    "args": list(args),
                    "stderr": err[-2000:],
                    "exit_code": process.returncode,
                },
            )
        return out, err

    @asynccontextmanager
    async def _exclusive(self) -> AsyncIterator[None]:
        """跨进程互斥：同一项目的 fetch 与基线检出不能并发。"""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            # 非阻塞尝试，避免等待者取消后后台线程继续操作已关闭的描述符。
            while True:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                        raise
                    await asyncio.sleep(0.1)
            yield
        finally:
            os.close(descriptor)

    # ------------------------------------------------------------ 同步与检出
    async def ensure_bare(self) -> None:
        """首次克隆 bare repo，之后只做增量 fetch。"""
        async with self._exclusive():
            if not (self._bare_path / "HEAD").exists():
                if self._bare_path.exists():
                    shutil.rmtree(self._bare_path)
                self._bare_path.parent.mkdir(parents=True, exist_ok=True)
                await self._run(
                    ["clone", "--bare", "--", self._repository_url, str(self._bare_path)],
                    limit_seconds=self._fetch_timeout,
                )
                return
            await self._fetch()

    async def fetch(self) -> None:
        async with self._exclusive():
            await self._fetch()

    async def _fetch(self) -> None:
        await self._run(
            [
                "--git-dir",
                str(self._bare_path),
                "fetch",
                "--prune",
                "--force",
                "origin",
                "+refs/heads/*:refs/heads/*",
            ],
            limit_seconds=self._fetch_timeout,
        )

    async def resolve_commit(self, ref: str) -> str:
        """把分支名或引用解析为 Commit SHA；引用不存在时抛出 NotFoundError。"""
        _validate_ref(ref)
        candidates = [f"refs/heads/{ref}", ref] if not ref.startswith("refs/") else [ref]
        for candidate in candidates:
            out, _ = await self._run(
                [
                    "--git-dir",
                    str(self._bare_path),
                    "rev-parse",
                    "--verify",
                    f"{candidate}^{{commit}}",
                ],
                check=False,
            )
            sha = out.strip()
            if re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha
        raise NotFoundError("Git 引用不存在", details={"ref": ref})

    async def commit_exists(self, commit: str) -> bool:
        _validate_ref(commit)
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "rev-parse", "--verify", f"{commit}^{{commit}}"],
            check=False,
        )
        return bool(re.fullmatch(r"[0-9a-f]{40}", out.strip()))

    async def materialize(self, commit: str) -> Path:
        """把只读基线检出到指定 Commit，返回基线目录。"""
        _validate_ref(commit)
        async with self._exclusive():
            if await self._mirror_head() == commit:
                return self._mirror_path

            if not (self._mirror_path / ".git").exists():
                if self._mirror_path.exists():
                    shutil.rmtree(self._mirror_path)
                self._mirror_path.parent.mkdir(parents=True, exist_ok=True)
                await self._run(
                    [
                        "--git-dir",
                        str(self._bare_path),
                        "worktree",
                        "add",
                        "--detach",
                        str(self._mirror_path),
                        commit,
                    ],
                    limit_seconds=self._fetch_timeout,
                )
            else:
                await self._run(["checkout", "--detach", "--force", commit], cwd=self._mirror_path)
                # 清掉上一个 Commit 遗留的未跟踪文件，避免污染检索结果
                await self._run(["clean", "-fdx"], cwd=self._mirror_path)
            await self._run(["--git-dir", str(self._bare_path), "worktree", "prune"])
            return self._mirror_path

    async def _mirror_head(self) -> str | None:
        if not (self._mirror_path / ".git").exists():
            return None
        out, _ = await self._run(["rev-parse", "HEAD"], cwd=self._mirror_path, check=False)
        sha = out.strip()
        return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None

    # ------------------------------------------------------------------ 查询
    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]:
        _validate_ref(ref)
        pathspecs = _validate_pathspecs(path_globs)
        args = [
            "--git-dir",
            str(self._bare_path),
            "log",
            "-z",
            f"--max-count={max_count}",
            "--date=iso-strict",
            f"--pretty=format:%H{_FIELD_SEPARATOR}%an{_FIELD_SEPARATOR}%aI{_FIELD_SEPARATOR}%s%x00",
            ref,
        ]
        if since:
            args.append(f"--since={since}")
        if until:
            args.append(f"--until={until}")
        if pathspecs:
            args.extend(["--", *pathspecs])

        out, _ = await self._run(args)
        commits: list[CommitInfo] = []
        for record in out.split("\x00"):
            if not record.strip():
                continue
            fields = record.split(_FIELD_SEPARATOR)
            if len(fields) != 4:
                continue
            commits.append(
                CommitInfo(
                    sha=fields[0], author=fields[1], authored_at=fields[2], subject=fields[3]
                )
            )
        return commits

    async def diff(
        self,
        *,
        base: str,
        head: str,
        path_globs: Sequence[str] = (),
        max_bytes: int = 2 * 1024 * 1024,
    ) -> DiffResult:
        _validate_ref(base)
        _validate_ref(head)
        pathspecs = _validate_pathspecs(path_globs)
        args = ["--git-dir", str(self._bare_path), "diff", "--no-color", "--unified=3", base, head]
        if pathspecs:
            args.extend(["--", *pathspecs])

        out, _ = await self._run(args)
        raw = out.encode("utf-8")
        truncated = len(raw) > max_bytes
        if truncated:
            out = raw[:max_bytes].decode("utf-8", errors="ignore")
        return DiffResult(text=out, truncated=truncated, size_bytes=len(raw))

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]:
        """两个 Commit 之间的变更文件列表；base 为空时视为全部新增。"""
        _validate_ref(head)
        if not base:
            return [
                ChangedFile(status="A", path=entry.path) for entry in await self.list_files(head)
            ]

        _validate_ref(base)
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "diff", "--name-status", "-z", "-M", base, head]
        )
        tokens = [token for token in out.split("\x00") if token]
        changes: list[ChangedFile] = []
        index = 0
        while index < len(tokens):
            status = tokens[index][0]
            if status in {"R", "C"} and index + 2 < len(tokens):
                changes.append(
                    ChangedFile(status=status, path=tokens[index + 2], old_path=tokens[index + 1])
                )
                index += 3
                continue
            if index + 1 >= len(tokens):
                break
            changes.append(ChangedFile(status=status, path=tokens[index + 1]))
            index += 2
        return changes

    async def tree_hash(self, commit: str) -> str:
        """Commit 对应的 tree 对象哈希，用于快照校验。"""
        _validate_ref(commit)
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "rev-parse", "--verify", f"{commit}^{{tree}}"],
            check=False,
        )
        tree = out.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", tree):
            raise NotFoundError("Git Commit 不存在", details={"commit": commit})
        return tree

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """ancestor 是否在 descendant 的历史中（含两者相同）。"""
        _validate_ref(ancestor)
        _validate_ref(descendant)
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "merge-base", ancestor, descendant],
            check=False,
        )
        base = out.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            return False
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "rev-parse", "--verify", f"{ancestor}^{{commit}}"],
            check=False,
        )
        return out.strip() == base

    async def list_files(self, commit: str) -> list[TreeEntry]:
        """列出指定 Commit 下的全部文件（含 blob hash 与大小）。"""
        _validate_ref(commit)
        out, _ = await self._run(
            ["--git-dir", str(self._bare_path), "ls-tree", "-r", "-l", "-z", commit]
        )
        entries: list[TreeEntry] = []
        for record in out.split("\x00"):
            if not record:
                continue
            meta, _, path = record.partition("\t")
            fields = meta.split()
            if len(fields) < 4 or fields[1] != "blob":
                continue
            entries.append(TreeEntry(path=path, blob_hash=fields[2], size=int(fields[3])))
        return entries

    async def version(self) -> str:
        out, _ = await self._run(["--version"], limit_seconds=30.0)
        return out.strip()
