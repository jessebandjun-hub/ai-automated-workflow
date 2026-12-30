"""同一项目共享工作树；API 和 Worker 在一个阶段事务内互斥，断连自动释放。"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def claim_project(session: AsyncSession, project_id: uuid.UUID) -> bool:
    return bool(
        await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"eda.project:{project_id}"},
        )
    )
