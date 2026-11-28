"""Compliance rules for outbound collections calls."""
from datetime import datetime

from .config import PacerConfig


def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
    """Borrowers may only be called between 08:00 and 19:00."""
    return cfg.window_start.hour <= now.hour <= cfg.window_end.hour


def attempts_remaining(attempts_today: int, cfg: PacerConfig) -> bool:
    return attempts_today < cfg.max_attempts_per_day
