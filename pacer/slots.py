"""Concurrency slots: one slot == one SIP channel on the trunk."""
import asyncio


class SlotPool:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.in_use = 0
        self._sem = asyncio.Semaphore(capacity)

    @property
    def free(self) -> int:
        return self.capacity - self.in_use

    async def acquire(self) -> None:
        await self._sem.acquire()
        self.in_use += 1

    def release(self) -> None:
        if self.in_use <= 0:
            raise RuntimeError("SlotPool.release() without a matching acquire()")
        self.in_use -= 1
        self._sem.release()
