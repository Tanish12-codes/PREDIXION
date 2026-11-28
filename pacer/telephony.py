"""Mock SIP / telephony provider.

!! DO NOT MODIFY !!  This module simulates the external vendor (think Vobiz /
Tata trunk). In production you cannot change how the vendor behaves; the same
applies here. The vendor-side CDR ledger (`self.cdrs`) is what the lender's
compliance team audits.

Vendor behaviour (from their API docs):
  * Max 30 call *starts* per rolling 60 seconds per trunk -> HTTP 429 (RateLimited).
    A 429 means the call was NOT placed.
  * A small fraction of INVITEs never get a final response from the carrier.
    The vendor does not time these out for you.
  * Transient failures raise TelephonyError (call placed, but failed).
"""
import random
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import List

from .clock import SimClock


class TelephonyError(Exception):
    pass


class RateLimited(TelephonyError):
    pass


@dataclass
class CDR:
    borrower_id: int
    phone: str
    started_at: datetime
    outcome: str = "pending"


@dataclass
class CallResult:
    outcome: str          # connected outcomes: ptp | refused | callback ; else no_answer | busy
    duration_s: float


class MockTelephony:
    RATE_LIMIT = 30
    RATE_WINDOW_S = 60

    def __init__(self, clock: SimClock, seed: int = 7, hang_rate: float = 0.02):
        self.clock = clock
        self.rng = random.Random(seed)
        self.hang_rate = hang_rate
        self._starts: deque = deque()
        self.cdrs: List[CDR] = []
        self.rate_limited = 0

    def _check_rate(self, now: datetime) -> None:
        while self._starts and (now - self._starts[0]).total_seconds() > self.RATE_WINDOW_S:
            self._starts.popleft()
        if len(self._starts) >= self.RATE_LIMIT:
            self.rate_limited += 1
            raise RateLimited("429 Too Many Requests")
        self._starts.append(now)

    async def dial(self, borrower_id: int, phone: str) -> CallResult:
        await self.clock.sleep(0.15)  # API round trip
        now = self.clock.now()
        self._check_rate(now)
        cdr = CDR(borrower_id=borrower_id, phone=phone, started_at=now)
        self.cdrs.append(cdr)

        r = self.rng.random()
        if r < self.hang_rate:
            cdr.outcome = "hung"
            await self.clock.sleep(3600)
            return CallResult("no_answer", 3600)
        r = self.rng.random()
        if r < 0.05:
            await self.clock.sleep(2)
            cdr.outcome = "failed"
            raise TelephonyError("503 carrier unavailable")
        if r < 0.15:
            await self.clock.sleep(5)
            cdr.outcome = "busy"
            return CallResult("busy", 5)
        if r < 0.60:
            d = self.rng.uniform(30, 45)
            await self.clock.sleep(d)
            cdr.outcome = "no_answer"
            return CallResult("no_answer", d)
        d = self.rng.uniform(120, 360)
        await self.clock.sleep(d)
        o = self.rng.random()
        outcome = "ptp" if o < 0.30 else ("refused" if o < 0.50 else "callback")
        cdr.outcome = outcome
        return CallResult(outcome, d)
