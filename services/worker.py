"""按项目领取可执行阶段。空闲时短轮询，收到退出信号后完成当前阶段。"""

from __future__ import annotations

import asyncio
import signal
import sys

from packages.common.config import get_settings
from packages.db.session import dispose_engine, get_session_factory
from services.context.jobs import consume_index
from services.observability import configure_logging, get_logger
from services.orchestrator.runner import consume_one


async def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    logger = get_logger("services.worker")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        if sys.platform == "win32":
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
        else:
            loop.add_signal_handler(sig, stop.set)
    sessions = get_session_factory()
    logger.info("worker_started", env=settings.env)
    try:
        while not stop.is_set():
            delay = 1.0
            try:
                indexed = await consume_index(sessions)
                if stop.is_set() or await consume_one(sessions) or indexed:
                    continue
            except Exception as exc:
                delay = 5.0
                logger.error("worker_poll_failed", error=type(exc).__name__, retry_in=delay)
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                continue
    finally:
        await dispose_engine()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
