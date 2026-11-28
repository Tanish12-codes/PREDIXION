import asyncio

from pacer.slots import SlotPool


def test_acquire_release():
    async def go():
        pool = SlotPool(2)
        await pool.acquire()
        await pool.acquire()
        assert pool.free == 0
        pool.release()
        await asyncio.sleep(0)
        assert pool.free == 1
    asyncio.run(go())
