"""The health check must fail on the 24-Nov failure modes that 'exit 0' hid."""
import json

from pacer import health

NOW = 1_000_000.0


def _state(**kw):
    s = {"ts": NOW, "started_ts": NOW - 3600, "draining": False, "in_flight": 10,
         "capacity": 40, "free_slots": 30, "slots_zero_since": None, "backlog": 0,
         "last_dial_ts": NOW - 5, "in_window": True}
    s.update(kw)
    return s


def test_healthy_when_dialing():
    assert health.evaluate(_state(), NOW) == (True, [])


def test_missing_heartbeat_is_unhealthy():
    assert health.evaluate(None, NOW)[0] is False


def test_stale_heartbeat_means_event_loop_dead():
    ok, why = health.evaluate(_state(ts=NOW - 120), NOW)
    assert not ok and "stale" in why[0]


def test_slot_leak_signature_is_unhealthy():
    # 24-Nov: 40 hung calls held every slot; nothing was actually live.
    ok, why = health.evaluate(_state(free_slots=0, in_flight=0, slots_zero_since=NOW - 20 * 60), NOW)
    assert not ok and "slot leak" in why[0]


def test_full_trunk_with_real_calls_is_healthy():
    assert health.evaluate(_state(free_slots=0, in_flight=40,
                                  slots_zero_since=NOW - 20 * 60), NOW)[0]


def test_backlog_but_no_dials_in_window_is_unhealthy():
    ok, why = health.evaluate(_state(backlog=600, last_dial_ts=NOW - 11 * 60), NOW)
    assert not ok and "no dial" in why[0]


def test_no_dials_outside_calling_window_is_fine():
    assert health.evaluate(_state(backlog=600, last_dial_ts=NOW - 3 * 3600, in_window=False), NOW)[0]


def test_scheduler_only_task_is_judged_on_liveness_only():
    sched = _state(capacity=0, free_slots=0, in_flight=0, slots_zero_since=NOW - 3600,
                   backlog=300, last_dial_ts=None)
    assert health.evaluate(sched, NOW) == (True, [])
    assert health.evaluate(dict(sched, ts=NOW - 120), NOW)[0] is False


def test_draining_task_reports_healthy():
    assert health.evaluate(_state(draining=True, ts=NOW - 999), NOW)[0]


def test_cli_reads_file(tmp_path, monkeypatch):
    p = tmp_path / "h.json"
    monkeypatch.setattr(health.time, "time", lambda: NOW)
    health.write_state(_state(), str(p))
    assert health.main(str(p)) == 0
    p.write_text(json.dumps(_state(ts=NOW - 300)))
    assert health.main(str(p)) == 1
    assert health.main(str(tmp_path / "missing.json")) == 1
