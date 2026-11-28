"""Campaign health report.

!! DO NOT MODIFY !!  This is the measurement harness. Metrics are computed from
the vendor CDR ledger (ground truth) and the store, not from pacer internals.
"""
import re
from collections import Counter, defaultdict
from datetime import time

from pacer.config import PacerConfig

PHONE_RE = re.compile(r"(?<!\d)[6-9]\d{9}(?!\d)")


def build_report(store, tel, samples, cfg: PacerConfig, log_path: str) -> dict:
    borrowers = store.snapshot()
    cdrs = sorted(tel.cdrs, key=lambda c: c.started_at)

    by_b = defaultdict(list)
    for c in cdrs:
        by_b[c.borrower_id].append(c)

    dup_10min = 0
    after_ptp = 0
    over_cap = 0
    for bid, calls in by_b.items():
        ptp_seen = False
        for i, c in enumerate(calls):
            if i > 0 and (c.started_at - calls[i - 1].started_at).total_seconds() < 600:
                dup_10min += 1
            if ptp_seen:
                after_ptp += 1
            if c.outcome == "ptp":
                ptp_seen = True
        if len(calls) > cfg.max_attempts_per_day:
            over_cap += 1

    def outside(t):
        return not (time(8, 0) <= t.timetz().replace(tzinfo=None) < time(19, 0))

    out_of_window = [c for c in cdrs if outside(c.started_at)]

    status = Counter(b["status"] for b in borrowers)
    reached = sum(1 for bid, calls in by_b.items()
                  if any(c.outcome in ("ptp", "refused", "callback") for c in calls))
    ptp = sum(1 for bid, calls in by_b.items() if any(c.outcome == "ptp" for c in calls))
    never_dialed = sum(1 for b in borrowers if b["id"] not in by_b)
    burned = sum(1 for b in borrowers
                 if b["attempts"] > len(by_b.get(b["id"], [])))

    per_hour = Counter(c.started_at.hour for c in cdrs)
    max_queue = {}
    for t, free, q in samples:
        h = t.hour
        max_queue[h] = max(q, max_queue.get(h, q))

    pii_lines = 0
    try:
        with open(log_path) as f:
            for line in f:
                if PHONE_RE.search(line):
                    pii_lines += 1
    except FileNotFoundError:
        pass

    return {
        "borrowers": len(borrowers),
        "dials_placed": len(cdrs),
        "vendor_429s": tel.rate_limited,
        "reached_rpc": reached,
        "ptp_borrowers": ptp,
        "never_dialed": never_dialed,
        "status_counts": dict(status),
        "stuck_in_progress": status.get("in_progress", 0),
        "dup_dials_within_10min": dup_10min,
        "dials_after_ptp": after_ptp,
        "borrowers_over_attempt_cap": over_cap,
        "out_of_window_dials": len(out_of_window),
        "latest_dial": max((c.started_at for c in cdrs), default=None),
        "attempts_burned_without_dial": burned,
        "dials_per_hour": dict(sorted(per_hour.items())),
        "max_queue_depth_per_hour": dict(sorted(max_queue.items())),
        "log_lines_with_phone_numbers": pii_lines,
    }


def print_report(r: dict) -> None:
    print("\n=========== CAMPAIGN DAY REPORT ===========")
    for k in ["borrowers", "dials_placed", "vendor_429s", "reached_rpc", "ptp_borrowers", "never_dialed",
              "status_counts", "stuck_in_progress"]:
        print(f"{k:32s} {r[k]}")
    print("---- compliance / customer harm ----")
    for k in ["dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap",
              "out_of_window_dials", "latest_dial", "attempts_burned_without_dial",
              "log_lines_with_phone_numbers"]:
        print(f"{k:32s} {r[k]}")
    print("---- capacity ----")
    print(f"{'hour':>6s} {'dials':>7s} {'max_queue_depth':>16s}")
    hours = sorted(set(r["dials_per_hour"]) | set(r["max_queue_depth_per_hour"]))
    for h in hours:
        print(f"{h:>6d} {r['dials_per_hour'].get(h, 0):>7d} {str(r['max_queue_depth_per_hour'].get(h, '-')):>16s}")
    print("===========================================\n")
