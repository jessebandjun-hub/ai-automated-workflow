"""Redis 客户端工厂。"""

from __future__ import annotations

import redis.asyncio as redis
from redis.asyncio import Redis


def create_redis_client(url: str) -> Redis:
    client: Redis = redis.from_url(url)  # type: ignore[no-untyped-call]
    return client
