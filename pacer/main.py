"""Service entrypoint (what the container runs).

Wires the same components as the simulator. In this repo the queue and store
are in-memory stand-ins for SQS and RDS. Runs until the process is killed.
"""
import asyncio
import os
from datetime import datetime

from .clock import IST, SimClock
from .config import PacerConfig
from .dispatcher import Dispatcher
from .logging_utils import setup_logging
from .scheduler import Scheduler
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony


async def serve() -> None:
    cfg = PacerConfig(max_concurrency=int(os.getenv("MAX_CONCURRENCY", "40")))
    clock = SimClock(datetime.now(IST), speed=1.0)
    setup_logging(os.getenv("LOG_PATH", "logs/pacer.log"))
    store = Store(clock)
    queue: asyncio.Queue = asyncio.Queue()
    slots = SlotPool(cfg.max_concurrency)
    dispatcher = Dispatcher(store, queue, MockTelephony(clock), slots, clock, cfg)
    stop = asyncio.Event()

    tasks = [asyncio.create_task(dispatcher.worker(i, stop)) for i in range(cfg.workers)]
    if os.getenv("RUN_SCHEDULER", "true") == "true":
        tasks.append(asyncio.create_task(Scheduler("sched", store, queue, clock, cfg).run(stop)))
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(serve())
