"""基线集成测试：迁移、认证、审计写入。"""

from __future__ import annotations

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from apps.api.main import app
from packages.common.config import get_settings
from packages.db.models.audit import AuditLog
from packages.db.models.user import User
from packages.db.session import dispose_engine, get_session_factory

pytestmark = pytest.mark.integration


def _apply_migrations(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDA_DB_DSN", dsn)
    monkeypatch.setenv("EDA_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("EDA_AUDIT_ENABLED", "true")
    asyncio.run(dispose_engine())
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")


def test_migrations_upgrade_and_downgrade(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)

    async def count_users() -> int:
        async with get_session_factory()() as session:
            result = await session.execute(select(func.count()).select_from(User))
            return int(result.scalar_one())

    assert asyncio.run(count_users()) == 0

    command.downgrade(Config("alembic.ini"), "base")
    command.upgrade(Config("alembic.ini"), "head")


def test_login_writes_user_and_audit_log(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login",
            json={"external_id": "ding_user_001", "name": "张三"},
        )
        assert response.status_code == 200
        token = response.json()["access_token"]

        me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.json()["external_id"] == "ding_user_001"

    async def fetch_audit() -> list[AuditLog]:
        async with get_session_factory()() as session:
            result = await session.execute(select(AuditLog).order_by(AuditLog.id))
            return list(result.scalars())

    records = asyncio.run(fetch_audit())
    assert len(records) == 1
    assert records[0].action == "http.post"
    assert records[0].actor_type == "system"
    assert records[0].decision == "allow"
