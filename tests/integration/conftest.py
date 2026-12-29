"""集成测试夹具：使用临时 PostgreSQL 容器，无 Docker 时自动跳过。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from testcontainers.community.postgres import PostgresContainer

from packages.common.config import get_settings
from packages.db.session import dispose_engine


@pytest.fixture(scope="module")
def postgres_dsn() -> Iterator[str]:
    try:
        container = PostgresContainer(
            "postgres:16.4",
            username="dev_agent",
            password="dev_agent",
            dbname="dev_agent",
        )
        container.start()
    except Exception as exc:  # Docker 不可用
        pytest.skip(f"无法启动 PostgreSQL 容器：{exc}")

    dsn = container.get_connection_url().replace("postgresql+psycopg2", "postgresql+asyncpg")
    try:
        yield dsn
    finally:
        asyncio.run(dispose_engine())
        container.stop()
        get_settings.cache_clear()
