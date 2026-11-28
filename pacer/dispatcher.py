"""Dispatcher: workers pull borrowers off the queue and place calls.

Invariants (each one was broken on 24-Nov, see docs/LANE_A_RCA.md):
  * A borrower is dialed only by the worker that wins `store.start_call`
    (queued -> in_progress compare-and-set). Duplicate or stale queue items
    are dropped, so a re-delivered message can never cause a second call.
  * The calling window is checked at the moment of dialing, not at enqueue.
  * An attempt is counted only when the vendor actually placed the call.
  * The slot is released and the borrower leaves 'in_progress' on every path,
    including a vendor hang (TimeoutError) and task cancellation.
  * Logs carry the borrower id and a masked phone, never name/phone/amount.
"""
import asyncio
import logging
import random
import time
from datetime import timedelta
from typing import Optional

from .clock import SimClock
from .compliance import may_start_call
from .config import PacerConfig
from .logging_utils import mask_phone
from .ratelimit import SharedStartRateGate, StartRateGate
from .retry import RETRYABLE, next_attempt_at, next_window_open
from .scheduler import QueueItem
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony, RateLimited, TelephonyError

log = logging.getLogger("pacer.dispatcher")


class Dispatcher:
    def __init__(self, store: Store, queue: asyncio.Queue, telephony: MockTelephony,
                 slots: SlotPool, clock: SimClock, cfg: PacerConfig,
                 rate_gate: Optional[StartRateGate] = None):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg
        window = cfg.vendor_window_s + cfg.vendor_skew_margin_s
        if rate_gate is None:
            rate_gate = (SharedStartRateGate(store, clock, cfg.vendor_start_limit, window)
                         if cfg.shared_trunk_budget
                         else StartRateGate(clock, cfg.vendor_start_limit, window))
        self.rate_gate = rate_gate
        self.in_flight = 0          # calls currently placed with the vendor (Lane B drain contract)
        self.accepting = True       # False once draining: no new queue items are taken
        self._idle = asyncio.Event()
        self._idle.set()
        self._trunk_poll_lock = asyncio.Lock()
        self.paused = False                 # ops kill switch (store.trunk_state.paused)
        self._pause_checked_at = None
        self.last_progress = time.time()    # wall time of last dial / legitimate wait (health)
        self._stop: Optional[asyncio.Event] = None  # the workers' stop event, once running
        self.stats = {"dropped_not_owner": 0, "deferred_window": 0, "rate_limited": 0, "timeouts": 0,
                      "trunk_full_waits": 0}

    def _lease(self):
        return self.clock.now() + timedelta(seconds=self.cfg.dial_timeout_s + self.cfg.lease_margin_s)

    async def handle(self, item: QueueItem) -> None:
        # 1. Take ownership atomically. Losing means another worker/pod has it,
        #    or it was already closed (e.g. PTP): never dial it.
        #    With a shared trunk budget the same statement also checks that the
        #    trunk has a free channel (counted across all pods via leases).
        #    When the trunk is full, back off exponentially with jitter (capped)
        #    so many pods' workers don't poll the DB in lockstep.
        cap = self.cfg.max_concurrency if self.cfg.shared_trunk_budget else None
        b = await self.store.start_call(item.borrower_id, self._lease(), self.clock.now(), cap)
        if b == Store.TRUNK_FULL:
            # Trunk full. Only ONE worker per pod polls the DB (the others queue on
            # the lock), with jittered exponential backoff: DB load is one poller
            # per pod, not one per idle worker.
            async with self._trunk_poll_lock:
                backoff = self.cfg.trunk_full_retry_s
                while True:
                    if self._stopping():
                        await self.store.release(item.borrower_id, self.clock.now(), None,
                                                 from_status="queued")
                        return
                    b = await self.store.start_call(item.borrower_id, self._lease(), self.clock.now(), cap)
                    if b != Store.TRUNK_FULL:
                        break
                    self.stats["trunk_full_waits"] += 1
                    self.last_progress = time.time()   # waiting for a free channel is not a fault
                    await self.clock.sleep(backoff * random.uniform(0.5, 1.5))
                    backoff = min(backoff * 2, self.cfg.trunk_full_retry_max_s)
        if b is None:
            self.stats["dropped_not_owner"] += 1
            return

        await self.slots.acquire()
        try:
            await self._dial_owned(b)
        finally:
            self.slots.release()

    async def _refresh_pause(self) -> bool:
        now = self.clock.now()
        if self._pause_checked_at is None or                 (now - self._pause_checked_at).total_seconds() >= self.cfg.pause_check_s:
            self._pause_checked_at = now
            was, self.paused = self.paused, await self.store.is_paused()
            if self.paused != was:
                log.warning("campaign %s by ops switch", "PAUSED" if self.paused else "RESUMED")
        return self.paused

    def _stopping(self) -> bool:
        return not self.accepting or (self._stop is not None and self._stop.is_set())

    def _may_dial(self, b, now) -> bool:
        return (may_start_call(now, self.cfg)
                and b.attempts_on(now.date()) < self.cfg.max_attempts_per_day)

    async def _dial_owned(self, b) -> None:
        # Cheap check first, so a borrower we can't call doesn't spend a shared start token.
        now = self.clock.now()
        if not self._may_dial(b, now):
            self.stats["deferred_window"] += 1
            await self.store.release(b.id, next_window_open(now, self.cfg), None, claim=b.claim)
            return

        await self.rate_gate.acquire()

        # 1b. Shutdown or an ops pause may have begun while we waited for a slot or
        #     a start token. Never start a new call then: hand the claim back untouched.
        if self._stopping() or self.paused:
            await self.store.release(b.id, self.clock.now(), None, claim=b.claim)
            return

        # 2. Compliance gate at the moment of dialing (the token wait may have crossed 18:50).
        now = self.clock.now()
        if not self._may_dial(b, now):
            self.stats["deferred_window"] += 1
            await self.store.release(b.id, next_window_open(now, self.cfg), None, claim=b.claim)
            return

        attempt_no = b.attempts_on(now.date()) + 1
        attempt_id = await self.store.insert_attempt(b.id, attempt_no, now)
        # Last check with no await between it and the dial: SIGTERM or a pause that
        # landed during the DB write must not start a call.
        if self._stopping() or self.paused:
            await self.store.finish_attempt(attempt_id, self.clock.now(), "not_started")
            await self.store.release(b.id, self.clock.now(), None, claim=b.claim)
            return
        log.info("dialing borrower=%s phone=%s attempt=%d", b.id, mask_phone(b.phone), attempt_no)

        self.in_flight += 1
        self._idle.clear()
        self.last_progress = time.time()
        try:
            outcome = await self._place(b)
        except asyncio.CancelledError:
            # Hard stop (SIGKILL-equivalent). We cannot await the DB safely here;
            # the in_progress lease expires and claim_due recovers the borrower.
            log.warning("call interrupted borrower=%s attempt=%d", b.id, attempt_no)
            raise
        finally:
            self.in_flight -= 1
            if self.in_flight == 0:
                self._idle.set()

        end = self.clock.now()
        await self.store.finish_attempt(attempt_id, end, outcome)
        if outcome == "rate_limited":
            # 429 = the vendor did NOT place the call. No attempt used; retry soon.
            await self.store.release(b.id, end + timedelta(seconds=self.cfg.rate_limited_retry_s), outcome,
                                     claim=b.claim)
            return
        attempts = await self.store.record_placed(b.id, claim=b.claim, day=now.date())
        await self._after_call(b.id, attempts, outcome, b.claim)
        log.info("call ended borrower=%s outcome=%s attempt=%d", b.id, outcome, attempts)

    async def _place(self, b) -> str:
        try:
            result = await asyncio.wait_for(
                self.tel.dial(b.id, b.phone),
                timeout=self.cfg.dial_timeout_s / self.clock.speed,
            )
            return result.outcome
        except RateLimited:
            self.stats["rate_limited"] += 1
            self.rate_gate.on_rate_limited()
            # infra/alarms.tf counts this exact phrase for the 429-storm page.
            log.warning("vendor 429 borrower=%s (call not placed)", b.id)
            return "rate_limited"
        except asyncio.TimeoutError:
            # Vendor never sent a final response (telephony.py: "does not time these out").
            self.stats["timeouts"] += 1
            log.warning("dial timed out borrower=%s after %ss", b.id, self.cfg.dial_timeout_s)
            return "timeout"
        except TelephonyError as e:
            log.warning("dial failed borrower=%s err=%s", b.id, e)
            return "failed"

    async def _after_call(self, borrower_id: int, attempts: int, outcome: str, claim: int) -> None:
        now = self.clock.now()
        if outcome not in RETRYABLE:
            await self.store.close(borrower_id, outcome, claim=claim)      # ptp / refused: done
        elif attempts < self.cfg.max_attempts_per_day:
            await self.store.release(borrower_id, next_attempt_at(now, attempts, self.cfg), outcome, claim=claim)
        else:
            # Today's cap is used up, but the borrower is still owed a call:
            # "3 attempts per day", not "3 ever". Back in the pool at the next window.
            await self.store.release(borrower_id, next_window_open(now, self.cfg), outcome, claim=claim)

    async def worker(self, wid: int, stop: asyncio.Event) -> None:
        self._stop = stop
        while not stop.is_set() and self.accepting:
            if await self._refresh_pause():
                # Paused: start nothing, hand queued claims back, stay healthy.
                self.last_progress = time.time()
                while not self.queue.empty():
                    held = self.queue.get_nowait()
                    await self.store.release(held.borrower_id, self.clock.now(), None, from_status="queued")
                await self.clock.sleep(self.cfg.pause_check_s)
                continue
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if stop.is_set() or not self.accepting:
                # Drain started while we waited: hand the claim back untouched.
                await self.store.release(item.borrower_id, self.clock.now(), None, from_status="queued")
                break
            try:
                await self.handle(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("worker %d: unhandled error for borrower %s", wid, item.borrower_id)

    async def drain(self, timeout_s: float) -> bool:
        """Stop taking work and wait (real seconds) for in-flight calls to finish.

        Returns True if every call finished in time. Queued-but-unstarted
        borrowers are released by the workers; anything still live at the
        deadline is recovered by lease expiry on another task.
        """
        self.accepting = False
        while not self.queue.empty():
            item = self.queue.get_nowait()
            await self.store.release(item.borrower_id, self.clock.now(), None, from_status="queued")
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=timeout_s)
            return True
        except asyncio.TimeoutError:
            return False
