"""校验初始迁移与 ORM 模型一致，避免模型与数据库结构漂移。"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

from packages.db import models  # noqa: F401  # 注册模型
from packages.db.base import Base

MIGRATION_PATH = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0001_initial.py"


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0001", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _table_block(sql: str, table: str) -> str:
    match = re.search(rf"CREATE TABLE {table} \((.*?)\n    \)", sql, re.DOTALL)
    assert match is not None, f"迁移中缺少表 {table}"
    return match.group(1)


def test_every_model_table_exists_in_migration() -> None:
    sql = "\n".join(_load_migration().UPGRADE_STATEMENTS)
    for table in Base.metadata.tables:
        _table_block(sql, table)


def test_every_model_column_exists_in_migration() -> None:
    sql = "\n".join(_load_migration().UPGRADE_STATEMENTS)
    for table_name, table in Base.metadata.tables.items():
        block = _table_block(sql, table_name)
        for column in table.columns:
            assert re.search(rf"\b{re.escape(column.name)}\b", block), (
                f"{table_name}.{column.name} 未出现在初始迁移中"
            )


def test_named_indexes_and_constraints_exist_in_migration() -> None:
    sql = "\n".join(_load_migration().UPGRADE_STATEMENTS)
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.name:
                assert index.name in sql, f"索引 {index.name} 未出现在初始迁移中"
        for constraint in table.constraints:
            if constraint.name and constraint.__class__.__name__ in {"UniqueConstraint"}:
                assert constraint.name in sql, f"约束 {constraint.name} 未出现在初始迁移中"


def test_downgrade_drops_every_table() -> None:
    module = _load_migration()
    downgrade_sql = "\n".join(module.DOWNGRADE_STATEMENTS)
    for table in Base.metadata.tables:
        assert f"DROP TABLE IF EXISTS {table}" in downgrade_sql
