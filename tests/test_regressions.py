"""Regression tests for INC-2411. Each one fails on the 24-Nov code (d14300a).

They drive the real Dispatcher / Scheduler / Store against a scripted fake
vendor and a frozen clock, so they are fast and deterministic.
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta

from pacer.clock import IST
from pacer.compliance import within_calling_window
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.scheduler import QueueItem, Scheduler
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import CallResult, RateLimited

PHONE_RE = re.compile(r"(?<!\d)[6-9]\d{9}(?!\d)")  # same pattern sim/report.py audits


class FrozenClock:
    """Sim clock whose wall time only moves when a test moves it."""

    def __init__(self, t: datetime, speed: float = 10_000.0):
        self.t = t
        self.speed = speed

    def now(self) -> datetime:
        return self.t

    async def sleep(self, sim_seconds: float) -> None:
        await asyncio.sleep(max(sim_seconds, 0) / self.speed)


class FakeVendor:
    """Scripted vendor. `script` is a list of 'ok' | 'hang' | '429' per dial."""

    def __init__(self, clock, script=None):
        self.clock = clock
        self.script = list(script or [])
        self.placed = []  # borrower ids the vendor actually placed (its CDRs)

    async def dial(self, borrower_id, phone):
        step = self.script.pop(0) if self.script else "ok"
        if step == "429":
            raise RateLimited("429 Too Many Requests")
        self.placed.append(borrower_id)
        if step == "hang":
            await self.clock.sleep(3600)  # vendor never answers, like telephony.py
            return CallResult("no_answer", 3600)
        await self.clock.sleep(5)
        return CallResult(step if step != "ok" else "no_answer", 5)


def at(h, m=0):
    return datetime(2026, 11, 24, h, m, tzinfo=IST)


def make(n=3, now=at(10), script=None, capacity=2):
    cfg = PacerConfig(max_concurrency=capacity, workers=capacity)
    clock = FrozenClock(now)
    store = Store(clock)
    store.seed([{"id": i, "lender_id": "L", "name": f"Test Person {i}", "phone": f"98765432{i:02d}",
                 "amount_due": 1000 * i, "next_attempt_at": at(8).isoformat()} for i in range(1, n + 1)])
    queue = asyncio.Queue()
    vendor = FakeVendor(clock, script)
    slots = SlotPool(capacity)
    d = Dispatcher(store, queue, vendor, slots, clock, cfg)
    return cfg, clock, store, queue, vendor, slots, d


def row(store, bid):
    return next(r for r in store.snapshot() if r["id"] == bid)


async def enqueue_via_scheduler(store, queue, clock, cfg, replicas=1):
    for i in range(replicas):
        await Scheduler(f"s{i}", store, queue, clock, cfg).tick()


# ---------------------------------------------------------------- throughput
def test_hung_call_releases_slot_and_borrower():
    """Symptom: dials/hour collapse; restart 'fixes' it. A vendor hang must not leak the slot."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, script=["hang"])
        await enqueue_via_scheduler(store, queue, clock, cfg)
        try:
            await d.handle(await queue.get())
        except BaseException:
            pass  # baseline lets TimeoutError escape; the assertions below are what matter
        assert slots.free == slots.capacity, "slot leaked by a hung call"
        assert row(store, 1)["status"] != "in_progress", "borrower stranded in_progress"
    asyncio.run(go())


# ---------------------------------------------------------------- duplicates
def test_two_scheduler_replicas_do_not_double_enqueue():
    """Symptom: borrowers called twice within minutes. HA replicas must not both enqueue a borrower."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=3)
        await enqueue_via_scheduler(store, queue, clock, cfg, replicas=2)
        ids = [queue.get_nowait().borrower_id for _ in range(queue.qsize())]
        assert sorted(ids) == [1, 2, 3]
    asyncio.run(go())


def test_duplicate_queue_items_dial_once():
    """Even if a message is delivered twice (SQS visibility timeout), only one dial happens."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1)
        await enqueue_via_scheduler(store, queue, clock, cfg)
        item = await queue.get()
        await asyncio.gather(d.handle(item), d.handle(QueueItem(item.borrower_id, clock.now())))
        assert vendor.placed == [1]
    asyncio.run(go())


def test_stale_item_for_closed_borrower_is_not_dialed():
    """Symptom: borrower who promised to pay was called again straight away."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, script=["ptp"])
        await enqueue_via_scheduler(store, queue, clock, cfg)
        item = await queue.get()
        await d.handle(item)
        assert row(store, 1)["status"] == "done"
        await d.handle(QueueItem(1, clock.now()))  # leftover duplicate in the queue
        assert vendor.placed == [1]
    asyncio.run(go())


# ---------------------------------------------------------------- attempts
def test_rate_limited_dial_does_not_burn_an_attempt():
    """Symptom: 3/3 attempts used with 0 rings. A 429 means the call was NOT placed."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, script=["429", "429", "429"])
        for _ in range(3):
            await enqueue_via_scheduler(store, queue, clock, cfg)
            while not queue.empty():
                await d.handle(queue.get_nowait())
            clock.t += timedelta(minutes=5)
        assert vendor.placed == []
        assert row(store, 1)["attempts"] == 0
    asyncio.run(go())


# ---------------------------------------------------------------- compliance
def test_window_end_is_exclusive():
    """Symptom: CDRs at 19:20 and 19:41. 19:00-19:59 must be blocked."""
    cfg = PacerConfig()
    assert not within_calling_window(at(19, 0), cfg)
    assert not within_calling_window(at(19, 41), cfg)
    assert within_calling_window(at(18, 0), cfg)


def test_queued_borrower_is_not_dialed_after_window_closes():
    """A borrower enqueued at 18:55 that reaches a worker at 19:05 must not be dialed."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, now=at(18, 30))
        await enqueue_via_scheduler(store, queue, clock, cfg)
        clock.t = at(19, 5)
        await d.handle(await queue.get())
        assert vendor.placed == []
        assert row(store, 1)["attempts"] == 0
        assert row(store, 1)["status"] == "pending"  # handed back, not lost
    asyncio.run(go())


# ---------------------------------------------------------------- PII
def test_dial_logs_do_not_contain_phone_numbers(caplog):
    """Symptom: log export contained names, full mobiles and amounts (DPDP Act)."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1)
        await enqueue_via_scheduler(store, queue, clock, cfg)
        await d.handle(await queue.get())
    logging.getLogger("pacer").propagate = True
    with caplog.at_level(logging.INFO, logger="pacer"):
        asyncio.run(go())
    text = caplog.text
    assert caplog.records, "expected dial logs"
    assert not PHONE_RE.search(text)
    assert "Test Person" not in text
    assert "INR" not in text


# ---------------------------------------------------------------- multi-pod / shutdown
def test_borrower_stranded_by_killed_task_is_recovered_after_lease():
    """A task killed mid-call (scale-in, 18:00) must not lock the borrower out for the day."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1)
        await enqueue_via_scheduler(store, queue, clock, cfg)
        assert await store.start_call(1, clock.now() + timedelta(minutes=12))  # then the task dies
        clock.t += timedelta(minutes=5)
        assert await store.claim_due(clock.now(), 3, 10, clock.now()) == []  # still leased: no double dial
        clock.t += timedelta(minutes=10)
        got = await store.claim_due(clock.now(), 3, 10, clock.now() + timedelta(minutes=30))
        assert [b.id for b in got] == [1]
    asyncio.run(go())


def test_drain_hands_back_queued_work_and_waits_for_calls():
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=3, capacity=1, script=["hang"])  # a live 10-min call
        await enqueue_via_scheduler(store, queue, clock, cfg)
        first = asyncio.create_task(d.handle(queue.get_nowait()))
        for _ in range(200):  # poll: Windows timers tick at ~15 ms
            if d.in_flight:
                break
            await asyncio.sleep(0.005)
        assert d.in_flight == 1
        assert await d.drain(timeout_s=2.0) is True
        await first
        statuses = sorted(r["status"] for r in store.snapshot())
        assert "in_progress" not in statuses and "queued" not in statuses
        assert vendor.placed == [1]
    asyncio.run(go())


def test_no_new_call_starts_after_drain_begins():
    """A worker holding a claim while waiting for a start token must not dial once
    shutdown has begun (found by Lane B's SIGTERM test: 10 CDRs after SIGTERM)."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1)
        await enqueue_via_scheduler(store, queue, clock, cfg)
        gate_open = asyncio.Event()

        class BlockedGate:
            async def acquire(self):
                await gate_open.wait()

            def on_rate_limited(self):
                pass

        d.rate_gate = BlockedGate()
        t = asyncio.create_task(d.handle(queue.get_nowait()))
        await asyncio.sleep(0.05)       # worker now owns borrower 1, waiting on the gate
        d.accepting = False             # SIGTERM -> drain()
        gate_open.set()
        await t
        assert vendor.placed == []
        assert row(store, 1)["status"] == "pending"
    asyncio.run(go())
