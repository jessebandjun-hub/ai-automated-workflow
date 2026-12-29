"""Worker 基线进程：连接依赖并保持运行，事件消费者在 P2 接入。"""

from __future__ import annotations

import asyncio
import signal

from packages.common.config import get_settings
from packages.common.redis_client import create_redis_client
from services.observability import configure_logging, get_logger

HEARTBEAT_SECONDS = 30


async def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    logger = get_logger("services.worker")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    client = create_redis_client(settings.redis_url)
    logger.info("worker_started", env=settings.env)
    try:
        while not stop.is_set():
            try:
                await client.ping()
            except Exception as exc:
                logger.warning("redis_unavailable", error=str(exc))
            try:
                await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                continue
    finally:
        await client.aclose()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
