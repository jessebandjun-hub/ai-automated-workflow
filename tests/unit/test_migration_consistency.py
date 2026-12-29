"""校验迁移脚本与 ORM 模型一致，避免模型与数据库结构漂移。"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

from packages.db import models  # noqa: F401  # 注册模型
from packages.db.base import Base

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load_migration(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _all_migrations() -> list[ModuleType]:
    paths = sorted(MIGRATIONS_DIR.glob("*.py"))
    assert paths, "未找到迁移脚本"
    return [_load_migration(path) for path in paths]


def _upgrade_sql() -> str:
    return "\n".join(
        statement for module in _all_migrations() for statement in module.UPGRADE_STATEMENTS
    )


def _downgrade_sql() -> str:
    return "\n".join(
        statement for module in _all_migrations() for statement in module.DOWNGRADE_STATEMENTS
    )


def _table_block(sql: str, table: str) -> str:
    match = re.search(rf"CREATE TABLE {table} \((.*?)\n    \)", sql, re.DOTALL)
    assert match is not None, f"迁移中缺少表 {table}"
    return match.group(1)


def test_every_model_table_exists_in_migration() -> None:
    sql = _upgrade_sql()
    for table in Base.metadata.tables:
        _table_block(sql, table)


def test_every_model_column_exists_in_migration() -> None:
    sql = _upgrade_sql()
    for table_name, table in Base.metadata.tables.items():
        block = _table_block(sql, table_name)
        for column in table.columns:
            assert re.search(rf"\b{re.escape(column.name)}\b", block), (
                f"{table_name}.{column.name} 未出现在迁移中"
            )


def test_named_indexes_and_constraints_exist_in_migration() -> None:
    sql = _upgrade_sql()
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.name:
                assert index.name in sql, f"索引 {index.name} 未出现在迁移中"
        for constraint in table.constraints:
            if constraint.name and constraint.__class__.__name__ in {"UniqueConstraint"}:
                assert constraint.name in sql, f"约束 {constraint.name} 未出现在迁移中"


def test_downgrade_drops_every_table() -> None:
    downgrade_sql = _downgrade_sql()
    for table in Base.metadata.tables:
        assert f"DROP TABLE IF EXISTS {table}" in downgrade_sql


def test_migration_chain_is_linear() -> None:
    modules = _all_migrations()
    revisions = [str(module.revision) for module in modules]
    assert len(set(revisions)) == len(revisions), "迁移版本号重复"
    parents = {str(module.revision): module.down_revision for module in modules}
    assert parents[revisions[0]] is None, "首个迁移不应有父版本"
    for revision in revisions[1:]:
        assert parents[revision] in revisions, f"迁移 {revision} 的父版本不在迁移链上"
