"""Simulated clock.

The simulator compresses a full calling day into ~40 real seconds.
All times are IST (Asia/Kolkata). Use clock.now() / clock.sleep() everywhere
instead of datetime.now() / asyncio.sleep() so the simulation stays consistent.
"""
import asyncio
import time as _time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


class SimClock:
    def __init__(self, start: datetime, speed: float = 1200.0):
        if start.tzinfo is None:
            start = start.replace(tzinfo=IST)
        self._start_sim = start
        self._start_real = _time.monotonic()
        self.speed = speed  # sim seconds per real second

    def now(self) -> datetime:
        elapsed_real = _time.monotonic() - self._start_real
        return self._start_sim + timedelta(seconds=elapsed_real * self.speed)

    async def sleep(self, sim_seconds: float) -> None:
        await asyncio.sleep(max(sim_seconds, 0) / self.speed)
