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

    # --- vendor pacing (telephony.py: 30 starts / rolling 60 s / trunk) ---
    vendor_start_limit: int = 28       # 2 below the vendor cap: headroom for clock skew between us and the vendor
    vendor_window_s: int = 60
    vendor_skew_margin_s: int = 20     # our clock vs the vendor's (latency, skew; 18.75 sim-s timer tick on Windows)

    # --- trunk budget scope ---
    # True: channels (max_concurrency) and start rate are ONE budget shared by
    # every pod via the store. False: each process enforces its own copy
    # (the 24-Nov behaviour, kept only to measure the difference).
    shared_trunk_budget: bool = True
    trunk_full_retry_s: float = 1.0    # first wait when all trunk channels are busy (sim-s)
    trunk_full_retry_max_s: float = 4.0  # cap: ~1 channel turnover (40 ch / ~142 s holding)

    pause_check_s: float = 10.0        # how often each pod re-reads the ops pause switch (sim-s)

    # --- claims / leases (multi-pod safety) ---
    queued_lease_s: int = 1800         # a claimed-but-not-started borrower returns to the pool after this
    lease_margin_s: int = 300          # in-call lease = dial_timeout_s + margin; must exceed the
                                       # time a timed-out call can take to be torn down
    rate_limited_retry_s: int = 60     # a 429 call was never placed: try again shortly, no attempt used

    # --- compliance (RBI Fair Practices Code / recovery-agent norms) ---
    window_start: time = time(8, 0)
    window_end: time = time(19, 0)
    max_attempts_per_day: int = 3
    last_start_buffer_s: int = 600     # no call may start if it could run past window_end (= dial_timeout_s)

    # --- retry ---
    retry_base_minutes: int = 30

    lender_id: str = "LENDER_A"
    extra: dict = field(default_factory=dict)
