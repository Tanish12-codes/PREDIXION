"""Affected-borrower list for the lender's compliance desk (INC-2411 follow-up).

Pausing the campaign stops new harm; it does not tell the lender WHO was harmed.
This builds that list from the two sources of truth: the vendor's CDRs (what
really happened on the phone network) and the borrower table (what the pacer
recorded). Definitions match sim/report.py exactly, so totals reconcile.

Output carries borrower id, lender id and a masked phone only: enough for the
lender to look the borrower up in its own system, nothing more (DPDP).
"""
import csv
from collections import defaultdict
from datetime import time
from typing import Dict, Iterable, List

from .logging_utils import mask_phone

ISSUES = ("called_twice_within_10_min", "called_after_promise_to_pay", "called_outside_08_19",
          "attempts_used_without_ring", "over_daily_attempt_cap")


def _outside_window(ts) -> bool:
    t = ts.timetz().replace(tzinfo=None)
    return not (time(8, 0) <= t < time(19, 0))


def affected_borrowers(cdrs: Iterable, borrowers: Iterable[Dict], max_attempts: int = 3) -> List[Dict]:
    by_b = defaultdict(list)
    for c in sorted(cdrs, key=lambda c: c.started_at):
        by_b[c.borrower_id].append(c)
    rows = []
    for b in borrowers:
        calls = by_b.get(b["id"], [])
        issues, detail = [], []
        dups = sum(1 for i in range(1, len(calls))
                   if (calls[i].started_at - calls[i - 1].started_at).total_seconds() < 600)
        if dups:
            issues.append("called_twice_within_10_min")
            detail.append(f"{dups} repeat call(s) <10 min apart")
        ptp_at = next((i for i, c in enumerate(calls) if c.outcome == "ptp"), None)
        if ptp_at is not None and ptp_at < len(calls) - 1:
            issues.append("called_after_promise_to_pay")
            detail.append(f"{len(calls) - 1 - ptp_at} call(s) after PTP at {calls[ptp_at].started_at:%H:%M}")
        late = [c.started_at for c in calls if _outside_window(c.started_at)]
        if late:
            issues.append("called_outside_08_19")
            detail.append("at " + ", ".join(f"{t:%H:%M}" for t in late))
        if b["attempts"] > len(calls):
            issues.append("attempts_used_without_ring")
            detail.append(f"{b['attempts']} attempts recorded, {len(calls)} placed")
        if len(calls) > max_attempts:
            issues.append("over_daily_attempt_cap")
            detail.append(f"{len(calls)} calls placed (cap {max_attempts})")
        if issues:
            rows.append({"borrower_id": b["id"], "lender_id": b.get("lender_id", ""),
                         "phone_masked": mask_phone(b["phone"]), "calls_placed": len(calls),
                         "issues": ";".join(issues), "detail": "; ".join(detail)})
    return rows


def summarise(rows: List[Dict]) -> Dict[str, int]:
    counts = {k: 0 for k in ISSUES}
    for r in rows:
        for k in r["issues"].split(";"):
            counts[k] += 1
    counts["borrowers_affected"] = len(rows)
    return counts


def write_csv(rows: List[Dict], path: str) -> None:
    cols = ["borrower_id", "lender_id", "phone_masked", "calls_placed", "issues", "detail"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
