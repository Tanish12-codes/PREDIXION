"""Runtime configuration for the VOIZ campaign pacer.

Values mirror the production config for Lender A's collections campaign
(lender name anonymised). Override via sim/run_campaign.py CLI flags.
"""
from dataclasses import dataclass, field
from datetime import time


@dataclass
class PacerConfig:
    # --- capacity ---
    max_concurrency: int = 40          # SIP channels licensed on the trunk
    workers: int = 40                  # dispatcher coroutines
    scheduler_replicas: int = 2        # HA: two pacer pods run the scheduler loop

    # --- scheduler ---
    scheduler_tick_s: int = 60         # sim seconds between scheduler ticks
    batch_size: int = 200              # borrowers fetched per tick
    queue_high_watermark: int = 300    # stop enqueueing above this backlog

    # --- dialing ---
    dial_timeout_s: int = 600          # hard cap on a single call (setup + conversation)

    # --- compliance (RBI Fair Practices Code / recovery-agent norms) ---
    window_start: time = time(8, 0)
    window_end: time = time(19, 0)
    max_attempts_per_day: int = 3

    # --- retry ---
    retry_base_minutes: int = 30

    lender_id: str = "LENDER_A"
    extra: dict = field(default_factory=dict)
