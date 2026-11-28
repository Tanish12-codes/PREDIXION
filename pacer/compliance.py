"""Compliance rules for outbound collections calls."""
from datetime import datetime, timedelta

from .config import PacerConfig


def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
    """Borrowers may only be called between 08:00 and 19:00 (end exclusive).

    Compares full wall-clock times, not just the hour: the old `hour <= 19`
    check let calls start anywhere in 19:00-19:59 (INC-2411: CDRs at 19:20, 19:41).
    """
    t = now.timetz().replace(tzinfo=None)
    return cfg.window_start <= t < cfg.window_end


def may_start_call(now: datetime, cfg: PacerConfig) -> bool:
    """Gate applied at the moment of dialing, not at enqueue time.

    Assumption (to be confirmed by the lender's compliance desk): the whole call
    must fit inside the window, so no call starts later than window_end minus
    `last_start_buffer_s` (default = dial_timeout_s, the hard cap on a call).
    A call starting 18:58 could otherwise run to 19:08.
    """
    latest = now + timedelta(seconds=cfg.last_start_buffer_s)
    return within_calling_window(now, cfg) and within_calling_window(latest, cfg)


def attempts_remaining(attempts_today: int, cfg: PacerConfig) -> bool:
    return attempts_today < cfg.max_attempts_per_day
