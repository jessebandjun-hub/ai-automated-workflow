"""Git 仓库缓存：增量 fetch、只读基线检出与提交元信息。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from packages.common.errors import InvalidArgumentError, NotFoundError
from services.context.repo_cache import RepoCache

GIT_AUTHOR = ["-c", "user.name=EDA Test", "-c", "user.email=eda@example.com"]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *GIT_AUTHOR, *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """本地源仓库：两个提交，第二个提交新增文件并修改第一个文件。"""
    repo = tmp_path / "origin"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def handler():\n    return 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# 项目\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: 初始提交")

    (repo / "src" / "app.py").write_text("def handler():\n    return 2\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# 指南\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: 调整返回值并补充文档")
    return repo


@pytest.fixture
def cache(origin: Path, tmp_path: Path) -> RepoCache:
    return RepoCache(
        project_key="project-a",
        repository_url=str(origin),
        cache_root=tmp_path / "cache",
        mirror_root=tmp_path / "mirror",
    )


async def test_sync_resolves_branch_and_lists_files(cache: RepoCache) -> None:
    await cache.ensure_bare()

    commit = await cache.resolve_commit("develop")
    assert len(commit) == 40
    assert await cache.commit_exists(commit)

    entries = {entry.path: entry for entry in await cache.list_files(commit)}
    assert set(entries) == {"README.md", "docs/guide.md", "src/app.py"}
    assert entries["src/app.py"].size > 0
    assert len(entries["src/app.py"].blob_hash) == 40


async def test_incremental_fetch_picks_up_new_commit(cache: RepoCache, origin: Path) -> None:
    await cache.ensure_bare()
    first = await cache.resolve_commit("develop")

    (origin / "src" / "new.py").write_text("value = 1\n", encoding="utf-8")
    _git(origin, "add", ".")
    _git(origin, "commit", "-m", "feat: 新增模块")

    await cache.fetch()
    second = await cache.resolve_commit("develop")

    assert second != first
    assert await cache.is_ancestor(first, second)
    assert not await cache.is_ancestor(second, first)
    assert "src/new.py" in {entry.path for entry in await cache.list_files(second)}


async def test_changed_files_log_and_diff(cache: RepoCache) -> None:
    await cache.ensure_bare()
    commits = await cache.log(ref="develop", max_count=10)
    assert [commit.subject for commit in commits] == [
        "feat: 调整返回值并补充文档",
        "feat: 初始提交",
    ]

    head, base = commits[0].sha, commits[1].sha
    changes = {change.path: change.status for change in await cache.changed_files(base, head)}
    assert changes == {"src/app.py": "M", "docs/guide.md": "A"}

    diff = await cache.diff(base=base, head=head, path_globs=["src/**"])
    assert "src/app.py" in diff.text
    assert not diff.truncated


async def test_tree_hash_and_materialize_is_clean(cache: RepoCache) -> None:
    await cache.ensure_bare()
    commits = await cache.log(ref="develop", max_count=10)
    head, base = commits[0].sha, commits[1].sha

    tree = await cache.tree_hash(head)
    assert len(tree) == 40
    assert tree != await cache.tree_hash(base)

    root = await cache.materialize(head)
    assert (root / "docs" / "guide.md").is_file()

    # 切回旧 Commit 时，上一个 Commit 引入的文件不应残留
    root = await cache.materialize(base)
    assert not (root / "docs" / "guide.md").exists()
    assert "return 1" in (root / "src" / "app.py").read_text(encoding="utf-8")


async def test_invalid_and_missing_refs(cache: RepoCache) -> None:
    await cache.ensure_bare()

    with pytest.raises(InvalidArgumentError):
        await cache.resolve_commit("--upload-pack=evil")
    with pytest.raises(NotFoundError):
        await cache.resolve_commit("no-such-branch")
    with pytest.raises(InvalidArgumentError):
        await cache.log(ref="develop", max_count=1, path_globs=["../outside"])
