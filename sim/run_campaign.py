"""Replays one calling day of a collections campaign against the mock vendor.

    python -m sim.run_campaign                 # default production-like scenario
    python -m sim.run_campaign --help          # knobs

A full day (07:55 -> 20:00 IST) runs in ~40 real seconds. Results vary a little
run-to-run because the clock is real-time based; compare runs on the same machine.
"""
import argparse
import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pacer.clock import IST, SimClock  # noqa: E402
from pacer.config import PacerConfig  # noqa: E402
from pacer.dispatcher import Dispatcher  # noqa: E402
from pacer.logging_utils import setup_logging  # noqa: E402
from pacer.scheduler import Scheduler  # noqa: E402
from pacer.slots import SlotPool  # noqa: E402
from pacer.store import Store  # noqa: E402
from pacer.telephony import MockTelephony  # noqa: E402
from sim.report import build_report, print_report  # noqa: E402

FIRST = ["Aarav", "Vivaan", "Diya", "Ishaan", "Ananya", "Kabir", "Meera", "Rohan", "Sara", "Arjun",
         "Kavya", "Neel", "Pooja", "Rahul", "Sneha", "Tanvi", "Vikram", "Zoya", "Aditya", "Nisha"]
LAST = ["Sharma", "Patil", "Iyer", "Khan", "Reddy", "Das", "Mehta", "Nair", "Gupta", "Joshi"]


class ConcurrencyProbe:
    """Wraps the vendor client to record peak concurrent calls (telephony.py is untouched)."""

    def __init__(self, inner):
        self._inner = inner
        self.live = 0
        self.peak = 0

    async def dial(self, *a, **kw):
        self.live += 1
        self.peak = max(self.peak, self.live)
        try:
            return await self._inner.dial(*a, **kw)
        finally:
            self.live -= 1


def make_borrowers(n: int, day_start: datetime, seed: int, lender_id: str):
    rng = random.Random(seed)
    rows = []
    for i in range(1, n + 1):
        # synthetic, non-real numbers
        phone = "9" + "".join(str(rng.randint(0, 9)) for _ in range(9))
        rows.append({
            "id": i,
            "lender_id": lender_id,
            "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            "phone": phone,
            "amount_due": rng.randint(2_000, 85_000),
            "next_attempt_at": day_start.isoformat(),
        })
    return rows


async def main(args) -> dict:
    cfg = PacerConfig(
        max_concurrency=args.concurrency,
        workers=args.workers or args.concurrency,
        scheduler_replicas=args.replicas,
        shared_trunk_budget=(args.budget == "shared"),
    )
    start = datetime(2026, 11, 24, 7, 55, tzinfo=IST)
    end = datetime(2026, 11, 24, 20, 0, tzinfo=IST)
    clock = SimClock(start, speed=args.speed)
    setup_logging(args.log, append=False)  # one simulated day per log file

    store = Store(clock)
    store.seed(make_borrowers(args.borrowers, start.replace(hour=8, minute=0), args.seed, cfg.lender_id))
    queue: asyncio.Queue = asyncio.Queue()
    tel = MockTelephony(clock, seed=args.seed, hang_rate=args.hang_rate)
    probe = ConcurrencyProbe(tel)  # instrumentation only: counts calls live at the vendor
    # --dialers N: N independent dispatcher "pods" (own slots, own workers, own
    # rate gate in per-process mode) sharing one store, one queue, one trunk.
    pods = [Dispatcher(store, queue, probe, SlotPool(cfg.max_concurrency), clock, cfg)
            for _ in range(args.dialers)]
    slots = pods[0].slots
    schedulers = [Scheduler(f"sched-{i}", store, queue, clock, cfg) for i in range(cfg.scheduler_replicas)]

    stop = asyncio.Event()
    samples = []  # (sim_time, free_slots, queue_size)

    async def sampler():
        while not stop.is_set():
            samples.append((clock.now(), slots.free, queue.qsize()))
            await clock.sleep(300)

    tasks = [asyncio.create_task(s.run(stop)) for s in schedulers]
    tasks += [asyncio.create_task(d.worker(i, stop)) for d in pods for i in range(cfg.workers)]
    tasks.append(asyncio.create_task(sampler()))

    while clock.now() < end:
        await asyncio.sleep(0.25)
    stop.set()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

    report = build_report(store, tel, samples, cfg, args.log)
    report["dialers"] = args.dialers
    report["budget"] = args.budget
    report["peak_concurrent_calls"] = probe.peak
    report["licensed_channels"] = cfg.max_concurrency
    if args.remediation:
        from pacer.remediation import affected_borrowers, summarise, write_csv
        rows = affected_borrowers(tel.cdrs, store.snapshot(), cfg.max_attempts_per_day)
        write_csv(rows, args.remediation)
        report["remediation"] = summarise(rows)
    return report


def cli():
    p = argparse.ArgumentParser()
    p.add_argument("--borrowers", type=int, default=8000)
    p.add_argument("--concurrency", type=int, default=40)
    p.add_argument("--workers", type=int, default=0, help="default = concurrency")
    p.add_argument("--replicas", type=int, default=2)
    p.add_argument("--hang-rate", type=float, default=0.02)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--speed", type=float, default=1200.0)
    p.add_argument("--log", default="logs/pacer.log")
    p.add_argument("--json", default="", help="write report JSON to this path")
    p.add_argument("--remediation", default="",
                   help="write the affected-borrower CSV for the lender to this path")
    p.add_argument("--dialers", type=int, default=1, help="independent dispatcher pods on one trunk")
    p.add_argument("--budget", choices=["shared", "per-process"], default="shared",
                   help="trunk channels + start rate: one shared budget, or a copy per pod (24-Nov)")
    args = p.parse_args()
    report = asyncio.run(main(args))
    print_report(report)
    print(f"{'dialers / budget':32s} {report['dialers']} / {report['budget']}")
    if "remediation" in report:
        print(f"{'affected borrowers (lender list)':32s} {report['remediation']}")
    print(f"{'peak_concurrent_calls':32s} {report['peak_concurrent_calls']} (licensed {report['licensed_channels']})")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(report, f, indent=2, default=str)


if __name__ == "__main__":
    cli()
