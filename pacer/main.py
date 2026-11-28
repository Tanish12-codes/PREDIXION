"""Service entrypoint (what the container runs).

Wires the same components as the simulator. In this repo the queue and store
are in-memory stand-ins for SQS and RDS.

Lifecycle (INC-2411 fix; see pacer/shutdown.py and docs/LANE_B_INFRA.md C3):
run until SIGTERM/SIGINT, then stop the scheduler, stop claiming, drain
in-flight calls for at most DRAIN_TIMEOUT_S, and exit. Previously the process
gathered forever and was SIGKILLed mid-call.
"""
import asyncio
import logging
import os
import sys
import time
from datetime import datetime
from typing import Optional

from .clock import IST, SimClock
from .compliance import within_calling_window
from .config import PacerConfig
from .dispatcher import Dispatcher
from .health import HEALTH_PATH, write_state
from .logging_utils import RedactingFormatter, RedactPIIFilter, setup_logging
from .scheduler import Scheduler
from .shutdown import TaskProtection, drain, install_signal_handlers
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony

log = logging.getLogger("pacer.main")

# Fargate allows at most 120 s between SIGTERM and SIGKILL (stopTimeout in
# infra). Leave 10 s to cancel, flush logs and exit.
DRAIN_TIMEOUT_S = float(os.getenv("DRAIN_TIMEOUT_S", "110"))
HEARTBEAT_S = 5.0
PROTECTION_RENEW_S = 300.0


class DialTracker:
    """Wraps the vendor client without changing it (telephony.py is frozen).

    Records the last dial start for the health check's "backlog but no dials" rule.
    """

    def __init__(self, inner):
        self._inner = inner
        self.active = 0
        self.last_dial_ts: Optional[float] = None

    async def dial(self, *args, **kwargs):
        self.active += 1
        self.last_dial_ts = time.time()
        try:
            return await self._inner.dial(*args, **kwargs)
        finally:
            self.active -= 1

    def __getattr__(self, name):
        return getattr(self._inner, name)


class Service:
    def __init__(self, cfg: PacerConfig, clock: SimClock, store: Store, telephony,
                 run_scheduler: bool, health_path: Optional[str] = HEALTH_PATH,
                 protection: Optional[TaskProtection] = None):
        self.cfg, self.clock, self.store = cfg, clock, store
        self.queue: asyncio.Queue = asyncio.Queue()
        self.slots = SlotPool(cfg.max_concurrency)
        self.tel = DialTracker(telephony)
        self.dispatcher = Dispatcher(store, self.queue, self.tel, self.slots, clock, cfg)
        self.run_scheduler = run_scheduler
        self.health_path = health_path
        self.protection = protection or TaskProtection()
        self.stop = asyncio.Event()        # workers: no new claims
        self.sched_stop = asyncio.Event()  # scheduler: no new enqueues
        self.shutdown = asyncio.Event()    # set by SIGTERM / tests
        self.draining = False
        self.started_ts = time.time()
        self._slots_zero_since: Optional[float] = None
        self._protected_at: Optional[float] = None

    def in_flight(self) -> int:
        return self.dispatcher.in_flight

    def _heartbeat_once(self) -> None:
        now = time.time()
        if self.slots.free <= 0:
            self._slots_zero_since = self._slots_zero_since or now
        else:
            self._slots_zero_since = None
        live = self.in_flight()
        # Protect while calls are live; renew before the 15-min expiry; release when idle.
        if live > 0 and not self.draining:
            if self._protected_at is None or now - self._protected_at > PROTECTION_RENEW_S:
                self.protection.set(True)
                self._protected_at = now
        elif self._protected_at is not None:
            self.protection.set(False)
            self._protected_at = None
        if self.health_path:
            write_state({
                "ts": now, "started_ts": self.started_ts, "draining": self.draining,
                "in_flight": live, "capacity": self.slots.capacity, "free_slots": self.slots.free,
                "slots_zero_since": self._slots_zero_since, "backlog": self.queue.qsize(),
                "last_dial_ts": self.tel.last_dial_ts,
                # Waiting for a trunk channel held by another pod, or an ops pause,
                # is correct behaviour, not a hang (shared trunk budget, PR #6).
                "last_progress_ts": self.dispatcher.last_progress,
                "paused": self.dispatcher.paused,
                "in_window": within_calling_window(self.clock.now(), self.cfg),
            }, self.health_path)

    async def _heartbeat(self) -> None:
        while True:
            try:
                self._heartbeat_once()
            except Exception:
                log.exception("heartbeat failed")
            await asyncio.sleep(HEARTBEAT_S)

    async def run(self, drain_timeout_s: float = DRAIN_TIMEOUT_S) -> bool:
        """Run until ``self.shutdown`` is set, then drain. Returns True on a clean drain."""
        workers = [asyncio.create_task(self.dispatcher.worker(i, self.stop))
                   for i in range(self.cfg.workers)]
        sched = None
        if self.run_scheduler:
            sched = asyncio.create_task(
                Scheduler("sched", self.store, self.queue, self.clock, self.cfg).run(self.sched_stop))
        hb = asyncio.create_task(self._heartbeat())

        await self.shutdown.wait()
        log.info("shutdown requested: stopping scheduler and claims, %d calls in flight",
                 self.in_flight())
        self.draining = True
        self.sched_stop.set()
        self.stop.set()
        if sched is not None:
            sched.cancel()  # it may be sleeping a full tick; it holds no calls
            await asyncio.gather(sched, return_exceptions=True)
        clean = await drain(self.dispatcher, workers, drain_timeout_s, self.in_flight)
        hb.cancel()
        await asyncio.gather(hb, return_exceptions=True)
        self.protection.set(False)
        log.info("shutdown complete clean=%s", clean)
        return clean


def log_to_stdout(logger: logging.Logger) -> logging.Handler:
    """Also send pacer logs to stdout, with the same PII redaction as the file.

    The ECS awslogs driver only ships the container's stdout/stderr. setup_logging
    writes to a file only (propagate=False), so in production nothing reached
    CloudWatch: every log-metric alarm (dials, out-of-window, PII, 429) would
    stay silent, and the file dies with the task.
    """
    h = logging.StreamHandler(sys.stdout)
    # RedactingFormatter masks the whole formatted line, incl. tracebacks, which
    # the record filter alone misses (a vendor error text with a mobile number).
    h.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    h.addFilter(RedactPIIFilter())
    logger.addHandler(h)
    return h


async def serve() -> int:
    # MAX_CONCURRENCY / VENDOR_START_LIMIT are the WHOLE trunk's budget: the
    # dispatcher enforces them trunk-wide through the store (Lane A D5), so every
    # dialer gets the full figure (infra/ecs.tf). Workers beyond the channel count
    # only wait; MAX_CONCURRENCY=0 = scheduler-only task, no dialing.
    channels = int(os.getenv("MAX_CONCURRENCY", "40"))
    cfg = PacerConfig(max_concurrency=channels, workers=channels)
    if "VENDOR_START_LIMIT" in os.environ:
        cfg.vendor_start_limit = int(os.environ["VENDOR_START_LIMIT"])
    clock = SimClock(datetime.now(IST), speed=1.0)
    log_to_stdout(setup_logging(os.getenv("LOG_PATH", "logs/pacer.log")))
    store = Store(clock)
    svc = Service(cfg, clock, store, MockTelephony(clock),
                  run_scheduler=os.getenv("RUN_SCHEDULER", "false") == "true")
    install_signal_handlers(asyncio.get_running_loop(), svc.shutdown)
    await svc.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(serve()))
