"""Graceful shutdown pieces for the ECS task: SIGTERM wiring, drain, scale-in protection.

Why this exists (INC-2411): at the 18:00 scale-in ECS sent SIGTERM, main.py
ignored it (it gathered forever), and 30 s later (stopTimeout=30) SIGKILL cut
30+ live calls and left borrowers stranded in_progress.

The order on SIGTERM is:
  1. stop the scheduler (no new enqueues),
  2. set the worker stop event (no new claims / dials),
  3. drain: wait for in-flight calls up to ``drain_timeout_s``,
  4. cancel whatever is left (those borrowers are recovered by Lane A's lease
     expiry, never by this process), exit.

Calls last up to 600 s but Fargate allows at most 120 s between SIGTERM and
SIGKILL, so draining alone cannot save a long call. ``TaskProtection`` closes
that gap: while calls are in flight the task asks ECS not to pick it for
scale-in or deployment replacement, so SIGTERM normally arrives only when the
task is idle.
"""
import asyncio
import json
import logging
import os
import signal
import urllib.request
from typing import Callable, Iterable, Optional

log = logging.getLogger("pacer.shutdown")


def install_signal_handlers(loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
    """Set ``event`` on SIGTERM/SIGINT. Uses the loop API on POSIX (the container)
    and falls back to ``signal.signal`` where the loop API is missing (Windows dev)."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, event.set)
        except (NotImplementedError, RuntimeError, ValueError):
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(event.set))


async def drain(dispatcher, worker_tasks: Iterable[asyncio.Task], timeout_s: float,
                in_flight: Callable[[], int]) -> bool:
    """Wait for in-flight calls to end. Returns True if everything finished in time.

    Uses Lane A's ``dispatcher.drain(timeout_s)`` when present (interface contract).
    Until that merges, falls back to waiting for the worker tasks: a worker only
    checks the stop event between items, so a worker task completing means its
    current call has ended.
    """
    worker_tasks = list(worker_tasks)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    contract_drain = getattr(dispatcher, "drain", None)  # TODO: drop guard once Lane A merges
    if contract_drain is not None:
        try:
            await asyncio.wait_for(contract_drain(timeout_s), timeout=timeout_s)
        except asyncio.TimeoutError:
            pass
    remaining = max(deadline - loop.time(), 0.0)
    if worker_tasks:
        _, pending = await asyncio.wait(worker_tasks, timeout=remaining)
    else:
        pending = set()
    clean = not pending and in_flight() == 0
    if pending:
        log.warning("drain timeout after %.0fs: cancelling %d workers, %d calls in flight "
                    "(borrowers recovered by lease expiry)", timeout_s, len(pending), in_flight())
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    return clean


class TaskProtection:
    """ECS task scale-in protection via the ECS agent endpoint (no AWS creds in code;
    the agent uses the task role, which grants ecs:UpdateTaskProtection).

    No-op outside ECS (``ECS_AGENT_URI`` unset). Protection is enabled while calls are
    in flight and renewed with an expiry, so a crashed process cannot pin the task
    forever. Failures are logged, never raised: protection is an optimisation on top
    of draining and lease recovery, not a correctness guarantee.
    """

    EXPIRES_MIN = 15  # > the longest call (10 min) plus renewal slack

    def __init__(self, agent_uri: Optional[str] = None, opener=None):
        self.agent_uri = agent_uri if agent_uri is not None else os.getenv("ECS_AGENT_URI")
        self._open = opener or urllib.request.urlopen
        self.enabled: Optional[bool] = None

    def set(self, protect: bool) -> None:
        if not self.agent_uri:
            return
        body = {"ProtectionEnabled": protect}
        if protect:
            body["ExpiresInMinutes"] = self.EXPIRES_MIN
        req = urllib.request.Request(
            f"{self.agent_uri}/task-protection/v1/state",
            data=json.dumps(body).encode(), method="PUT",
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._open(req, timeout=2):
                pass
            self.enabled = protect
        except Exception as e:  # never let protection break dialing
            log.warning("task protection update failed: %s", e)
