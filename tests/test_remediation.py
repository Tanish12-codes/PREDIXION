from datetime import timedelta

from pacer.remediation import affected_borrowers, summarise
from pacer.telephony import CDR
from tests.test_regressions import at


def b(i, attempts):
    return {"id": i, "lender_id": "L", "phone": f"98765432{i:02d}", "attempts": attempts}


def test_lists_each_harm_once_per_borrower_with_masked_phone():
    cdrs = [
        CDR(1, "x", at(10, 0), "no_answer"), CDR(1, "x", at(10, 4), "no_answer"),   # twice <10 min
        CDR(2, "x", at(11, 0), "ptp"), CDR(2, "x", at(11, 30), "no_answer"),        # after PTP
        CDR(3, "x", at(19, 20), "no_answer"),                                       # after 19:00
        CDR(5, "x", at(9), "busy"), CDR(5, "x", at(10), "busy"),
        CDR(5, "x", at(11), "busy"), CDR(5, "x", at(12), "busy"),                   # 4 > cap 3
    ]
    rows = affected_borrowers(cdrs, [b(1, 2), b(2, 2), b(3, 1), b(4, 3), b(5, 4), b(6, 0)])
    by = {r["borrower_id"]: r for r in rows}
    assert set(by) == {1, 2, 3, 4, 5}                      # 6 was never harmed
    assert by[1]["issues"] == "called_twice_within_10_min"
    assert by[2]["issues"] == "called_after_promise_to_pay"
    assert by[3]["issues"] == "called_outside_08_19" and "19:20" in by[3]["detail"]
    assert by[4]["issues"] == "attempts_used_without_ring"  # 3 attempts, 0 rings
    assert by[5]["issues"] == "over_daily_attempt_cap"
    assert all(r["phone_masked"].startswith("XXXXXX") for r in rows)
    assert summarise(rows)["borrowers_affected"] == 5


def test_fixed_pacer_produces_an_empty_list():
    assert affected_borrowers([CDR(1, "x", at(10), "ptp")], [b(1, 1)]) == []
