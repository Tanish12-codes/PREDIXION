from datetime import datetime

from pacer.clock import IST
from pacer.compliance import attempts_remaining, within_calling_window
from pacer.config import PacerConfig

cfg = PacerConfig()


def at(h, m=0):
    return datetime(2026, 11, 24, h, m, tzinfo=IST)


def test_mid_morning_is_callable():
    assert within_calling_window(at(10, 30), cfg)


def test_late_night_is_blocked():
    assert not within_calling_window(at(22, 0), cfg)


def test_early_morning_is_blocked():
    assert not within_calling_window(at(7, 0), cfg)


def test_attempt_cap():
    assert attempts_remaining(2, cfg)
    assert not attempts_remaining(3, cfg)
