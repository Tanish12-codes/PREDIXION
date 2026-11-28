"""Retry policy for unanswered / failed calls."""
from datetime import datetime, timedelta

from .config import PacerConfig

# "timeout" = vendor never sent a final response; the phone may have rung, so it
# counts as an attempt and is retried like no_answer.
RETRYABLE = {"no_answer", "busy", "failed", "callback", "timeout"}
TERMINAL = {"ptp", "refused"}


def next_attempt_at(now: datetime, attempts_so_far: int, cfg: PacerConfig) -> datetime:
    """Linear backoff: 30m, 60m, 90m ..."""
    return now + timedelta(minutes=cfg.retry_base_minutes * max(attempts_so_far, 1))


def next_window_open(now: datetime, cfg: PacerConfig) -> datetime:
    """Earliest time a deferred borrower may be retried: today's or tomorrow's window start."""
    opening = now.replace(hour=cfg.window_start.hour, minute=cfg.window_start.minute, second=0, microsecond=0)
    return opening if now < opening else opening + timedelta(days=1)
