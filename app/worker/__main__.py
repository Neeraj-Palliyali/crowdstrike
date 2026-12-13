"""Run a scan worker: python -m app.worker"""

import asyncio
import logging
import signal

from app.config import get_settings
from app.db import get_async_engine, get_async_sessionmaker
from app.worker.runner import Worker


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    worker = Worker(settings, get_async_sessionmaker())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.stop)
    try:
        await worker.run()
    finally:
        await get_async_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
