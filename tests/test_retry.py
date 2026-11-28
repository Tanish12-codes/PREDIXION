from datetime import datetime, timedelta

from pacer.clock import IST
from pacer.config import PacerConfig
from pacer.retry import next_attempt_at

cfg = PacerConfig()
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=IST)


def test_backoff_grows():
    assert next_attempt_at(NOW, 1, cfg) == NOW + timedelta(minutes=30)
    assert next_attempt_at(NOW, 2, cfg) == NOW + timedelta(minutes=60)
