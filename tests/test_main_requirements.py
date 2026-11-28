"""Requirement changes the business can make live are one env var each.

Each test is a likely walkthrough curveball: change the setting, show the pacer
obeys it. Config is built by pacer.main.config_from_env (what ECS passes in).
"""
import asyncio
from datetime import datetime

import pytest

from pacer.clock import IST, SimClock
from pacer.compliance import may_start_call
from pacer.main import Service, TopologyError, check_topology, config_from_env
from pacer.shutdown import TaskProtection
from pacer.store import Store
from pacer.telephony import MockTelephony


def at(hh, mm, ss=0):
    return datetime(2026, 11, 24, hh, mm, ss, tzinfo=IST)


# ---- calling window -------------------------------------------------------------

def test_default_rule_whole_call_must_fit_before_1900():
    cfg = config_from_env({})
    assert may_start_call(at(8, 0), cfg)
    assert not may_start_call(at(7, 59, 59), cfg)
    assert may_start_call(at(18, 49, 59), cfg)      # + 600 s cap ends 18:59:59
    assert not may_start_call(at(18, 50), cfg)      # could run past 19:00
    assert not may_start_call(at(18, 58), cfg)      # the 18:58 -> 19:04 call is never started


def test_start_time_rule_if_compliance_says_start_time_is_what_counts():
    # One variable flips the 18:58 question: a call that STARTS before 19:00 is fine.
    cfg = config_from_env({"LAST_START_BUFFER_S": "0"})
    assert may_start_call(at(18, 58), cfg)
    assert not may_start_call(at(19, 0), cfg)


def test_window_changed_to_0900_1800():
    cfg = config_from_env({"WINDOW_START": "09:00", "WINDOW_END": "18:00"})
    assert not may_start_call(at(8, 59), cfg)
    assert may_start_call(at(9, 0), cfg)
    assert may_start_call(at(17, 49, 59), cfg)
    assert not may_start_call(at(17, 50), cfg)


def test_shorter_call_cap_moves_the_last_start_with_it():
    # Buffer defaults to the call cap: one change, both rules follow.
    cfg = config_from_env({"DIAL_TIMEOUT_S": "300"})
    assert cfg.last_start_buffer_s == 300
    assert may_start_call(at(18, 54, 59), cfg)
    assert not may_start_call(at(18, 55), cfg)


# ---- vendor / trunk ---------------------------------------------------------------

def test_vendor_limit_doubled_reaches_the_dispatcher_gate():
    cfg = config_from_env({"VENDOR_START_LIMIT": "58", "MAX_CONCURRENCY": "40"})
    clock = SimClock(at(10, 0), speed=1200.0)

    async def build():
        svc = Service(cfg, clock, Store(clock), MockTelephony(clock), run_scheduler=False,
                      health_path=None, protection=TaskProtection(agent_uri=""))
        return svc.dispatcher.rate_gate.limit, svc.slots.capacity

    assert asyncio.run(build()) == (58, 40)


@pytest.mark.parametrize("env", [
    {"WINDOW_START": "19:00", "WINDOW_END": "08:00"},   # empty window
    {"LAST_START_BUFFER_S": "900"},                      # buffer > call cap
    {"VENDOR_START_LIMIT": "0"},
    {"WINDOW_END": "7pm"},                               # not HH:MM
])
def test_bad_requirement_values_fail_at_start_not_mid_campaign(env):
    with pytest.raises(ValueError):
        config_from_env(env)


# ---- deployment shape guard (assumption 10) ---------------------------------------

def test_single_process_memory_store_is_allowed_and_runs_the_scheduler():
    assert check_topology({}, channels=40) is True


@pytest.mark.parametrize("env, why", [
    ({"DIALER_TASKS": "2"}, "trunk budget"),
    ({"STORE_BACKEND": "rds"}, "not implemented"),
    ({"RUN_SCHEDULER": "false"}, "never receive work"),
])
def test_unsafe_deployment_shapes_refuse_to_start(env, why):
    with pytest.raises(TopologyError, match=why):
        check_topology(env, channels=40)
