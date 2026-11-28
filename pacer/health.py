"""Container health check that measures something.

INC-2411: the task definition's health check was ``exit 0``, so ECS reported
green all day while leaked slots had stopped dialing (Lane A RCA: hung calls
leak slots). The service writes a heartbeat file every few seconds
(``write_state``); ``python -m pacer.health`` reads it and exits non-zero when:

  1. the heartbeat is stale: the event loop is blocked or dead;
  2. no free slots for ``SLOTS_ZERO_MAX_S`` while fewer calls are actually live
     than slots in use: the slot-leak signature (40 hangs = 0 throughput);
  3. a backlog exists inside the calling window but nothing was dialed for
     ``NO_DIAL_MAX_S``: the "queue full, nothing dialing" symptom.

While draining the check reports healthy, so ECS does not kill a task that is
finishing calls. Trade-off: an unhealthy verdict makes ECS replace the task,
which drops any live calls. That is why checks 2 and 3 use long windows and
only fire when the task is already not doing useful work.
"""
import json
import os
import sys
import time
from typing import List, Optional, Tuple

HEALTH_PATH = os.getenv("HEALTH_PATH", "/tmp/pacer-health.json")
STALE_S = 30
SLOTS_ZERO_MAX_S = 15 * 60  # > a full 10-min call, so a busy trunk is not "unhealthy"
NO_DIAL_MAX_S = 10 * 60


def write_state(state: dict, path: str = HEALTH_PATH) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, path)  # atomic: the checker never reads a half-written file


def evaluate(state: Optional[dict], now: float) -> Tuple[bool, List[str]]:
    if state is None:
        return False, ["no heartbeat file"]
    if state.get("draining"):
        return True, ["draining"]
    reasons = []
    if now - state["ts"] > STALE_S:
        reasons.append(f"heartbeat stale {now - state['ts']:.0f}s (event loop blocked/dead)")
    if state.get("capacity", 0) == 0:
        # Scheduler-only task (MAX_CONCURRENCY=0): it never dials and always has a
        # backlog, so only liveness applies. Otherwise ECS would kill it every 10 min.
        return not reasons, reasons
    zero_since = state.get("slots_zero_since")
    if zero_since is not None and now - zero_since > SLOTS_ZERO_MAX_S \
            and state.get("in_flight", 0) < state.get("capacity", 0):
        reasons.append(f"no free slots for {now - zero_since:.0f}s with only "
                       f"{state.get('in_flight')} live calls (slot leak)")
    if state.get("paused"):
        return not reasons, reasons   # paused by ops: liveness only, no dial expected
    last = max(state.get("last_dial_ts") or 0, state.get("last_progress_ts") or 0)         or state.get("started_ts", now)
    if state.get("in_window") and state.get("backlog", 0) > 0 and now - last > NO_DIAL_MAX_S:
        reasons.append(f"backlog {state['backlog']} but no dial for {now - last:.0f}s")
    return not reasons, reasons


def main(path: str = HEALTH_PATH) -> int:
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = None
    ok, reasons = evaluate(state, time.time())
    print("healthy" if ok else "unhealthy: " + "; ".join(reasons))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
