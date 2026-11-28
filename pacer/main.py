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
from datetime import time as dt_time
from typing import Mapping, Optional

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


def _hhmm(value: str) -> dt_time:
    hh, mm = value.split(":")
    return dt_time(int(hh), int(mm))


def config_from_env(env: Mapping[str, str]) -> PacerConfig:
    """Every requirement the business can change live is one env var (set in
    infra/ecs.tf), validated here so a bad value fails at start, not mid-campaign.

      MAX_CONCURRENCY      trunk channels (the WHOLE trunk; shared via the store, D5)
      VENDOR_START_LIMIT   starts per vendor window (28 = vendor's 30 minus skew headroom)
      DIAL_TIMEOUT_S       hard cap on one call
      WINDOW_START/END     calling window, "HH:MM" IST, end exclusive
      LAST_START_BUFFER_S  no call starts later than WINDOW_END minus this
                           (default = DIAL_TIMEOUT_S: the whole call fits the window)
    """
    channels = int(env.get("MAX_CONCURRENCY", "40"))
    cfg = PacerConfig(max_concurrency=channels, workers=channels)
    if "VENDOR_START_LIMIT" in env:
        cfg.vendor_start_limit = int(env["VENDOR_START_LIMIT"])
    if "DIAL_TIMEOUT_S" in env:
        cfg.dial_timeout_s = int(env["DIAL_TIMEOUT_S"])
    cfg.last_start_buffer_s = int(env.get("LAST_START_BUFFER_S", cfg.dial_timeout_s))
    if "WINDOW_START" in env:
        cfg.window_start = _hhmm(env["WINDOW_START"])
    if "WINDOW_END" in env:
        cfg.window_end = _hhmm(env["WINDOW_END"])
    if channels < 0 or cfg.dial_timeout_s < 1 or (channels > 0 and cfg.vendor_start_limit < 1):
        raise ValueError("need MAX_CONCURRENCY >= 0, DIAL_TIMEOUT_S >= 1, and "
                         "VENDOR_START_LIMIT >= 1 on any task that dials")
    if cfg.window_start >= cfg.window_end:
        raise ValueError(f"calling window {cfg.window_start}-{cfg.window_end} is empty")
    if not 0 <= cfg.last_start_buffer_s <= cfg.dial_timeout_s:
        raise ValueError("LAST_START_BUFFER_S must be between 0 and DIAL_TIMEOUT_S")
    return cfg


class TopologyError(RuntimeError):
    pass


def check_topology(env: Mapping[str, str], channels: int) -> bool:
    """Refuse to run a deployment shape the store cannot make safe.

    The shared trunk budget, the leases and the queue are only shared when the
    store is shared. This repo ships only an in-process store (SQLite + asyncio
    queue). Started as separate ECS tasks, each would be its own pacer: the
    scheduler service would fill a queue no dialer reads, and N dialers would
    each spend the full 40-channel budget (24-Nov again, silently). So:
      * STORE_BACKEND=memory (default): exactly one process that both schedules
        and dials (DIALER_TASKS=1); the scheduler runs in-process.
      * any other backend: fail fast until the RDS/SQS adapters exist, rather
        than quietly falling back to memory in production.
    Returns whether this process runs the scheduler.
    """
    backend = env.get("STORE_BACKEND", "memory")
    if backend != "memory":
        raise TopologyError(f"STORE_BACKEND={backend!r}: shared RDS/SQS store not implemented "
                            "in this build; refusing to start with an unshared in-memory store")
    dialers = int(env.get("DIALER_TASKS", "1"))
    if dialers != 1:
        raise TopologyError(f"DIALER_TASKS={dialers} with an in-memory store: the trunk budget "
                            "and leases would not be shared between tasks")
    run_scheduler = env.get("RUN_SCHEDULER", "true") == "true"
    if channels > 0 and not run_scheduler:
        raise TopologyError("dialer without an in-process scheduler would never receive work "
                            "with an in-memory queue")
    return run_scheduler


async def serve() -> int:
    env = os.environ
    cfg = config_from_env(env)
    run_scheduler = check_topology(env, cfg.max_concurrency)
    clock = SimClock(datetime.now(IST), speed=1.0)
    log_to_stdout(setup_logging(env.get("LOG_PATH", "logs/pacer.log")))
    store = Store(clock)
    svc = Service(cfg, clock, store, MockTelephony(clock), run_scheduler=run_scheduler)
    install_signal_handlers(asyncio.get_running_loop(), svc.shutdown)
    await svc.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(serve()))
