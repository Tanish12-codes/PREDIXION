"""Concurrency slots: one slot == one SIP channel on the trunk."""
import asyncio


class SlotPool:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.in_use = 0
        self._cond = asyncio.Condition()

    @property
    def free(self) -> int:
        return self.capacity - self.in_use

    async def acquire(self) -> None:
        async with self._cond:
            while self.in_use >= self.capacity:
                await self._cond.wait()
            self.in_use += 1

    def release(self) -> None:
        self.in_use -= 1
        asyncio.get_event_loop().create_task(self._notify())

    async def _notify(self) -> None:
        async with self._cond:
            self._cond.notify()
