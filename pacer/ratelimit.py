"""Client-side pacing of call starts to the vendor's documented limit.

The vendor allows 30 call starts per rolling 60 s per trunk and answers a 29th+
with HTTP 429 (call NOT placed). Without pacing the pacer discovered the limit
by hitting it: 248 429s on 24-Nov, each one a wasted worker cycle and, before
the fix, a burned attempt.

This in-process gate is correct for one pacer process. Across several ECS
tasks the budget must be shared (Redis/DynamoDB token bucket or a single
dialer leader); see docs/LANE_A_RCA.md, decision D3.
"""
import asyncio
from collections import deque


class StartRateGate:
    def __init__(self, clock, limit: int, window_s: float, cooldown_s: float = 20.0):
        self.clock = clock
        self.limit = limit
        self.window_s = window_s
        self.cooldown_s = cooldown_s
        self._starts: deque = deque()
        self._blocked_until = None
        self._lock = asyncio.Lock()

    def on_rate_limited(self) -> None:
        """Vendor said 429 anyway (clock skew / latency between us and the vendor,
        or another client on the same trunk). Believe the vendor: pause all starts."""
        until = self.clock.now()
        until = until.__class__.fromtimestamp(until.timestamp() + self.cooldown_s, until.tzinfo)
        if self._blocked_until is None or until > self._blocked_until:
            self._blocked_until = until

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self.clock.now()
                if self._blocked_until is not None and now < self._blocked_until:
                    await self.clock.sleep((self._blocked_until - now).total_seconds())
                    continue
                while self._starts and (now - self._starts[0]).total_seconds() >= self.window_s:
                    self._starts.popleft()
                if len(self._starts) < self.limit:
                    self._starts.append(now)
                    return
                wait = self.window_s - (now - self._starts[0]).total_seconds()
                await self.clock.sleep(max(wait, 0.05))
