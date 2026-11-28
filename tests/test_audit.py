"""Second-pass audit findings. Each test fails on main @ 75f20a6."""
import asyncio
import logging
import os
import tempfile
from datetime import timedelta

from pacer.logging_utils import setup_logging
from pacer.scheduler import Scheduler
from pacer.telephony import CallResult
from tests.test_regressions import FakeVendor, at, make, row


def test_stale_owner_cannot_overwrite_the_new_owners_call():
    """Pod A freezes past its lease; pod B re-claims and dials; A wakes and writes.
    A's write must be fenced off (claim token), not mark B's live call done."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1)
        await store.claim_due(clock.now(), 3, 10, clock.now() + timedelta(minutes=30))
        a = await store.start_call(1, clock.now() + timedelta(minutes=12))
        clock.t += timedelta(minutes=13)
        await store.claim_due(clock.now(), 3, 10, clock.now() + timedelta(minutes=30))
        b = await store.start_call(1, clock.now() + timedelta(minutes=12))
        assert b is not None
        await store.close(1, "ptp", claim=a.claim)                 # stale writer
        await store.record_placed(1, claim=a.claim, day=clock.now().date())
        r = row(store, 1)
        assert r["status"] == "in_progress" and r["attempts"] == 0
        await store.close(1, "refused", claim=b.claim)              # the real owner
        assert row(store, 1)["status"] == "done"
    asyncio.run(go())


def test_tracebacks_do_not_leak_phone_numbers():
    path = os.path.join(tempfile.mkdtemp(), "p.log")
    setup_logging(path)
    try:
        raise RuntimeError("vendor rejected 9526018159")
    except RuntimeError:
        logging.getLogger("pacer.x").exception("worker failed")
    for h in logging.getLogger("pacer").handlers:
        h.flush()
    text = open(path).read()
    assert "9526018159" not in text and "8159" in text


def test_vendor_429_is_logged_for_the_storm_alarm(caplog):
    """infra/alarms.tf counts log lines containing 'vendor 429'. Nothing wrote one."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, script=["429"])
        await Scheduler("s", store, queue, clock, cfg).tick()
        await d.handle(await queue.get())
    logging.getLogger("pacer").propagate = True
    with caplog.at_level(logging.WARNING, logger="pacer"):
        asyncio.run(go())
    assert "vendor 429" in caplog.text


def test_attempt_cap_resets_on_a_new_day():
    """'max 3 attempts per day': a borrower who used 3 yesterday is callable today."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=1, script=["no_answer"] * 4)
        for _ in range(3):
            await Scheduler("s", store, queue, clock, cfg).tick()
            while not queue.empty():
                await d.handle(queue.get_nowait())
            clock.t += timedelta(hours=2)
        assert row(store, 1)["attempts"] == 3
        clock.t = at(10) + timedelta(days=1)
        await Scheduler("s", store, queue, clock, cfg).tick()
        assert queue.qsize() == 1
        await d.handle(queue.get_nowait())
        assert len(vendor.placed) == 4 and row(store, 1)["attempts"] == 1
    asyncio.run(go())


def test_scheduler_stops_claiming_after_the_last_start_time():
    """18:50-19:00: no call may start, so claiming only burns start tokens and channels."""
    async def go():
        cfg, clock, store, queue, vendor, slots, d = make(n=3, now=at(18, 55))
        n = await Scheduler("s", store, queue, clock, cfg).tick()
        assert n == 0 and queue.empty()
    asyncio.run(go())


def test_service_log_survives_a_restart_but_sim_starts_fresh():
    path = os.path.join(tempfile.mkdtemp(), "p.log")
    for run in ("before restart", "after restart"):
        setup_logging(path)                       # service default: append
        logging.getLogger("pacer.x").info(run)
    for h in logging.getLogger("pacer").handlers:
        h.flush()
    text = open(path).read()
    assert "before restart" in text and "after restart" in text
    setup_logging(path, append=False)             # simulator: one day per file
    logging.getLogger("pacer.x").info("fresh day")
    for h in logging.getLogger("pacer").handlers:
        h.flush()
    assert "before restart" not in open(path).read()
