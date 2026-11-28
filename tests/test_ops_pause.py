"""Ops kill switch: pause new calls on every pod without cutting live ones."""
import asyncio
import time

from pacer.health import evaluate
from pacer.scheduler import Scheduler
from tests.test_regressions import make, row


def test_pause_stops_new_calls_lets_live_ones_finish_and_hands_back_queue():
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=3, capacity=1, script=["hang"])
        await Scheduler("s", store, queue, clock, cfg).tick()
        live = asyncio.create_task(d.handle(queue.get_nowait()))   # borrower 1 on a call
        for _ in range(200):
            if d.in_flight:
                break
            await asyncio.sleep(0.005)
        await store.set_paused(True)                                # ops flips the switch
        stop = asyncio.Event()
        w = asyncio.create_task(d.worker(0, stop))
        await live                                                  # the live call ends normally
        for _ in range(100):
            if queue.empty():
                break
            await asyncio.sleep(0.005)
        stop.set(); await w
        assert vendor.placed == [1]                                 # nothing new dialed
        assert row(store, 2)["status"] == row(store, 3)["status"] == "pending"   # handed back
        assert await Scheduler("s", store, queue, clock, cfg).tick() == 0        # no new claims
        await store.set_paused(False)
        assert await Scheduler("s", store, queue, clock, cfg).tick() == 2
    asyncio.run(go())


def _state(**kw):
    now = time.time()
    s = {"ts": now, "started_ts": now - 3600, "capacity": 40, "in_flight": 0, "free_slots": 40,
         "slots_zero_since": None, "backlog": 50, "in_window": True, "last_dial_ts": now - 3600}
    s.update(kw)
    return s


def test_paused_task_stays_healthy():
    ok, _ = evaluate(_state(paused=True), time.time())
    assert ok


def test_waiting_for_a_trunk_channel_held_by_other_pods_is_not_unhealthy():
    """Shared trunk budget: a pod may legitimately not dial while others hold all channels."""
    ok, _ = evaluate(_state(last_progress_ts=time.time() - 5), time.time())
    assert ok
    ok, why = evaluate(_state(), time.time())        # genuinely stuck: still caught
    assert not ok and "no dial" in why[0]
