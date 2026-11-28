"""SIGTERM drain (INC-2411: calls cut off at the 18:00 scale-in).

Runs the real Dispatcher/Scheduler/Store against the frozen MockTelephony on a
fast SimClock (1200x: a 600 s call takes 0.5 s of real time).
"""
import asyncio
import signal
from datetime import datetime, timedelta

import pytest

from pacer.clock import IST, SimClock
from pacer.config import PacerConfig
from pacer.main import Service
from pacer.shutdown import TaskProtection, drain, install_signal_handlers
from pacer.store import Store
from pacer.telephony import MockTelephony

START = datetime(2026, 11, 24, 10, 0, tzinfo=IST)


def _service(hang_rate=0.0, n=60, concurrency=10):
    clock = SimClock(START, speed=1200.0)
    cfg = PacerConfig(max_concurrency=concurrency, workers=concurrency)
    store = Store(clock)
    due = (START - timedelta(minutes=1)).isoformat()
    store.seed([{"id": i, "lender_id": "LENDER_A", "name": f"Test {i}", "phone": f"90000{i:05d}",
                 "amount_due": 1000, "next_attempt_at": due} for i in range(1, n + 1)])
    tel = MockTelephony(clock, seed=7, hang_rate=hang_rate)
    svc = Service(cfg, clock, store, tel, run_scheduler=True, health_path=None,
                  protection=TaskProtection(agent_uri=""))
    return svc, tel, store, clock


async def _wait_for_live_calls(svc, n=1, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while svc.in_flight() < n:
        assert loop.time() < end, "no calls started"
        await asyncio.sleep(0.01)


def _statuses(store):
    return {r["status"] for r in store.snapshot()}


def test_sigterm_stops_new_dials_and_drains_in_flight_calls():
    async def go():
        svc, tel, store, clock = _service(hang_rate=0.0)
        install_signal_handlers(asyncio.get_running_loop(), svc.shutdown)
        runner = asyncio.create_task(svc.run(drain_timeout_s=5.0))
        await _wait_for_live_calls(svc, n=3)
        live_at_term = svc.in_flight()
        signal.raise_signal(signal.SIGTERM)  # same path ECS uses
        term_at = clock.now()
        clean = await asyncio.wait_for(runner, timeout=10)
        return svc, tel, store, term_at, live_at_term, clean

    svc, tel, store, term_at, live_at_term, clean = asyncio.run(go())
    assert live_at_term > 0
    assert clean is True
    assert svc.in_flight() == 0
    # No new call starts after SIGTERM. Grace of 1 sim-second covers a worker that
    # had already dequeued an item and was mid-DB-roundtrip (~4 x 20 ms) when the
    # signal landed; Lane A's dispatcher re-checks stop before dialing.
    late = [c for c in tel.cdrs if c.started_at > term_at + timedelta(seconds=1)]
    assert late == []
    # Calls that were live at SIGTERM finished and were written back.
    assert "in_progress" not in _statuses(store)
    assert all(a["ended_at"] for a in store.attempts_snapshot())


def test_drain_times_out_and_cancels_when_calls_outlive_the_budget():
    # Every INVITE hangs; the drain budget (0.1 s real = 120 sim-s) is shorter than
    # the 600 s dial timeout: the Fargate 120 s vs 10-min call gap in miniature.
    async def go():
        svc, *_ = _service(hang_rate=1.0)
        runner = asyncio.create_task(svc.run(drain_timeout_s=0.1))
        await _wait_for_live_calls(svc, n=3)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        svc.shutdown.set()
        clean = await asyncio.wait_for(runner, timeout=5)
        return clean, loop.time() - t0, svc

    clean, elapsed, svc = asyncio.run(go())
    assert clean is False          # reported, not hidden
    assert elapsed < 1.0           # exits inside the budget instead of hanging
    assert svc.tel.active == 0     # cancelled calls are no longer counted live


@pytest.mark.xfail(strict=False, reason=(
    "Needs Lane A: dispatcher catches the dial timeout and releases slot + claim in "
    "finally. On the baseline a hung call raises TimeoutError past handle() and the "
    "borrower stays in_progress forever (40 stuck in the seed-7 baseline)."))
def test_hung_calls_time_out_cleanly_and_leave_nothing_in_progress():
    async def go():
        svc, tel, store, _ = _service(hang_rate=1.0, n=10, concurrency=5)
        runner = asyncio.create_task(svc.run(drain_timeout_s=3.0))  # > 0.5 s dial timeout
        await _wait_for_live_calls(svc, n=3)
        svc.shutdown.set()
        clean = await asyncio.wait_for(runner, timeout=10)
        return clean, store, svc

    clean, store, svc = asyncio.run(go())
    assert clean is True
    assert svc.slots.free == svc.slots.capacity
    assert "in_progress" not in _statuses(store)


def test_drain_uses_lane_a_contract_when_present():
    calls = []

    class ContractDispatcher:
        in_flight = 0

        async def drain(self, timeout_s):
            calls.append(timeout_s)

    async def go():
        return await drain(ContractDispatcher(), [], 7.0, lambda: 0)

    assert asyncio.run(go()) is True
    assert calls == [7.0]


def test_task_protection_on_while_calls_live_and_off_when_idle():
    sent = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        sent.append((req.full_url, req.get_method(), req.data))
        return Resp()

    async def go():
        svc, *_ = _service()
        svc.protection = TaskProtection(agent_uri="http://agent", opener=opener)
        runner = asyncio.create_task(svc.run(drain_timeout_s=5.0))
        await _wait_for_live_calls(svc, n=1)
        svc._heartbeat_once()
        svc.shutdown.set()
        await runner

    asyncio.run(go())
    assert sent[0][0] == "http://agent/task-protection/v1/state"
    assert sent[0][1] == "PUT"
    assert b'"ProtectionEnabled": true' in sent[0][2]
    assert b'"ProtectionEnabled": false' in sent[-1][2]


def test_task_protection_is_noop_outside_ecs():
    TaskProtection(agent_uri="").set(True)  # must not raise or make a request
