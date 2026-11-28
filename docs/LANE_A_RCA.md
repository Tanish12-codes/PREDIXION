# INC-2411: Code root-cause analysis (Lane A: Parts A and B)

Infra interactions (SQS visibility, autoscaling, stopTimeout, health check, region) are in `docs/LANE_B_INFRA.md`; this file cross-references them as **[B]**.

All line numbers refer to the 24-Nov code (commit `d14300a`). Numbers come from `sim/report.py`, which reads the **vendor CDR ledger**, not pacer internals.

## 1. Baseline (reproduced)

`python -m sim.run_campaign --seed 7` on the 24-Nov code (first run): 8,000 borrowers, **1,848 dials**, 7,200 never dialed, **40 stuck `in_progress`**, 115 duplicate dials < 10 min, 180 dials after a PTP, 188 borrowers over the 3-attempt cap, **22 dials after 19:00 (latest 19:57)**, 209 attempts burned with no ring, **3,904 log lines with a mobile number**, 248 vendor 429s. Dials/hour: 773, 377, 215, 111, 60, 47 … 22.

All existing tests pass: they test `within_calling_window` at 10:30/22:00/07:00 only, never the 19:xx boundary, and nothing tests the dispatcher or scheduler.

## 2. Symptom → root cause → evidence

| # | Symptom (who reported) | Root cause (file:line) | Evidence | Regression test |
|---|---|---|---|---|
| R1 | Dials/hour collapse; restart "fixes" it for ~2 h (Ops) | Vendor hangs ~2% of INVITEs and never times them out (`telephony.py:74-77`). `asyncio.wait_for` raises `TimeoutError` at `dispatcher.py:40`, which no `except` catches (only `RateLimited`/`TelephonyError`, `:44,:50`), so `slots.release()` never runs and the borrower stays `in_progress`. Every hang permanently removes one of 40 slots. | 39× `TimeoutError` tracebacks in `logs/pacer.log` (INCIDENT.md's "worker 39: unhandled error" is this). `stuck_in_progress = 40` = every slot. ~800 dials/h × 2% ≈ 16 hangs/h → 40 slots gone in ~2.5 h, which matches "recovered for about 2 hours". | `test_hung_call_releases_slot_and_borrower` |
| R2 | Called twice within minutes (Compliance) | (a) Two scheduler replicas run the identical `fetch_due` SELECT (`scheduler.py:38`, `store.py:77-84`) with no claim, so both enqueue the same rows (log: `queue=200` then `queue=360`). (b) Check-then-act in `handle`: `get` (`dispatcher.py:27`) and `mark_in_progress` (`:32`) are separate awaits, so two workers both pass the check. (c) The 429 path re-queues (`:48`) **and** sets `pending` (`:47`), so it is enqueued twice. [B] SQS visibility 60 s < 600 s call is a fourth path. | `dup_dials_within_10min = 115`; queue depth 690 despite watermark 300 (each replica checks independently, `scheduler.py:36`). With `--replicas 3`: 381 duplicates. | `test_two_scheduler_replicas_do_not_double_enqueue`, `test_duplicate_queue_items_dial_once` |
| R3 | Called again straight after promising to pay (Compliance) | `handle` only skips `in_progress` (`dispatcher.py:28`), not `done`. A duplicate queue item (R2) for a borrower already closed as PTP is dialed again. | `dials_after_ptp = 180` | `test_stale_item_for_closed_borrower_is_not_dialed` |
| R4 | Calls at 19:20 and 19:41 (Compliance CDR audit) | `within_calling_window` compares **hours** inclusively, `8 <= hour <= 19` (`compliance.py:9`), admitting 19:00-19:59. And the window is checked only at enqueue (`scheduler.py:34`), never at dial time, so a 690-deep backlog keeps draining. | `out_of_window_dials = 22`, `latest_dial = 19:57:10` | `test_window_end_is_exclusive`, `test_queued_borrower_is_not_dialed_after_window_closes` |
| R5 | "3/3 attempts used, 0-1 rings" (Account manager) | `increment_attempts` runs **before** dialing (`dispatcher.py:33`). A 429 (call *not* placed, per the vendor docs) still costs an attempt, as do the duplicate handles from R2. | `attempts_burned_without_dial = 209`, `borrowers_over_attempt_cap = 188` | `test_rate_limited_dial_does_not_burn_an_attempt` |
| R6 | Names, mobiles, amounts in the log export (DPO) | `log.info("dialing … name=%s phone=%s due=INR %s")` at `dispatcher.py:37`; phone again at `:55`, `:61`. [B] Log group has no retention and no KMS. | `log_lines_with_phone_numbers = 3,904` | `test_dial_logs_do_not_contain_phone_numbers` |
| R7 | 429 storm | No client-side pacing to the documented 30 starts/60 s (`telephony.py:9`); 40 workers fire together each tick, and 429s are re-queued immediately (`dispatcher.py:48`), a hot loop. [B] 2→6 tasks × `MAX_CONCURRENCY=40` = 240 "channels" on one trunk. | `vendor_429s = 248` on a single process | §4 D3 |

## 3. Claims in the incident thread that are wrong or misleading

| Claim | Verdict | How we know |
|---|---|---|
| "The queue is full and **nothing is stuck in the DB**" (Ops 11:05) | **Wrong.** 40 borrowers are stuck `in_progress`, exactly the leaked slots. The queue is "full" *because* nothing drains it. | `status_counts.in_progress = 40` in every baseline run |
| "GLM p95 latency up at 10:30; is the LLM slowing calls?" (Ops 11:20) | **Irrelevant.** The pacer never calls the LLM; throughput is bounded by free slots. By 10:30 most slots had leaked (215 dials in the 10:00 hour vs 773 at 08:00). A correlated symptom, not a cause. | R1 fully explains the curve with no LLM in the model |
| "Bump `max_concurrency` 40 → 120" (Engineer 16:02) | **Wrong fix.** On the old code it only delays the leak. After the fix, 63 and 120 give **no** extra dials (§5), and 120 would breach the 40-channel licence. | concurrency sweep, §5 |
| "CPU was high, so autoscale 2→6" (SRE 18:20) | **Misleading.** CPU is not the constraint; scaling out multiplied concurrency 6× against one trunk (429 storm), and scale-in at 18:00 killed live calls. | [B] |
| "Health checks were green all day" (SRE) | **True but meaningless.** The check is `exit 0`. | [B] |
| "Called twice within minutes" / "calls at 19:20, 19:41" | **Confirmed.** | R2, R4 |

## 4. Fixes and decisions

### D1. Duplicate dials (R2/R3): one call per borrower across pods
| Option | Pros | Cons |
|---|---|---|
| a. Run the scheduler on one task only (leader election) | Simple | Doesn't stop SQS redelivery or worker races; failover can still double-enqueue; HA lost |
| b. SQS FIFO with `MessageDeduplicationId = borrower+attempt` | Managed | 5-min dedup window vs 10-min calls; doesn't cover worker races |
| **c. Atomic claim/lease in the DB (chosen)** | One source of truth; safe with any number of schedulers, pods or redeliveries; leases recover crashed pods | Every transition must be compare-and-set |

Implemented: `claim_due` (`pending→queued` in one `UPDATE … RETURNING`), `start_call` (`queued→in_progress` CAS; the loser drops the item), `close`/`release` conditional on state, and reclaim of expired leases. On Postgres: `UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED) RETURNING`.

### D2. Hung calls (R1)
| Option | Pros | Cons |
|---|---|---|
| **a. Catch the timeout; release the slot in `finally` (chosen)** | Correct on every exit path including cancellation | A hang still holds a channel for the full 600 s |
| b. Shorter "no-answer" timeout (e.g. 60 s) | Frees channels faster | The vendor returns only at call end, so we can't tell ringing from talking; would cut real conversations |
| c. Background reaper that reclaims slots older than N min | Defence in depth | Treats a symptom; races with the real owner |

### D3. Vendor rate (R7)
| Option | Pros | Cons |
|---|---|---|
| a. React to 429 only (backoff) | No config | Finds the limit by breaking it |
| **b. Client-side sliding-window gate: 28 starts per 80 s window (60 s + 20 s skew margin), ≈ 21/min, plus a cooldown after any 429 (chosen now)** | Removes ~98% of 429s | Per process; N pods need a shared budget |
| c. Shared token bucket (Redis/DynamoDB) per trunk | Correct for many pods | New dependency; the target design (Part D) |

**Where the AI got it wrong:** the first gate (28 per 60 s) still allowed 241 429s, and adding a cooldown alone made no difference (279). Probing showed 30 vendor starts stamped at the *same* sim instant: Windows `time.monotonic` ticks every 15.6 ms = 18.75 sim-s at 1200×, so our window and the vendor's are offset by up to a tick. Production has the same issue as clock skew plus network latency, hence the explicit skew margin. Result: 241 → 8-28 per day.

### D4. Compliance edge case (R4)
A call starting 18:58 can run to 19:08. **Assumption:** the window covers the whole call, so no call *starts* after `19:00 − dial_timeout_s` (18:50). That costs ~1.5% of the day; `last_start_buffer_s` is configurable and can be set to 0 if start time is what counts. **Who confirms:** Lender A's compliance desk (RBI FPC interpretation).

### D5. Several pods, one trunk (added after integration)
Each ECS task enforced its own copy of the trunk budget, which caused the 24-Nov 429 storm, and the first fix split it statically per task.
| Option | Pros | Cons |
|---|---|---|
| a. Static split per task | Simple | A dead task halves capacity; a rollout (old + new tasks) doubles it |
| b. Redis token bucket + semaphore | Right at 50 lenders | New dependency today |
| **c. Trunk-wide budget in the existing DB (chosen)** | Channels counted from call leases inside the claim CAS; crashed pods free channels on lease expiry; one start log; a 429 pauses all pods | DB polling; move to Redis at scale |

Measured with `--dialers 3` (seeds 7/42): per-process budgets peak at **84 live calls on a 40-channel trunk** with 9-15k 429s; shared budget peaks at **40** with ~30 429s and the same throughput as one pod (`results/pods*.json`).
**AI was wrong:** the first shared version cut throughput to 2,300-3,500 dials/day, because 120 idle workers polled an unindexed `COUNT(*)` 67k times. Fixed with a partial index on live leases, jittered backoff, and one poller per pod.

### Other fixes
- Attempts are counted only after the vendor placed the call (`record_placed`); a 429 releases the claim for 60 s with no attempt used.
- PII: dial logs carry the id and `XXXXXX8159`; a handler filter redacts any mobile number that reaches the log file.
- `SlotPool` is backed by `asyncio.Semaphore`; an unbalanced `release()` raises instead of silently growing capacity.
- Graceful shutdown contract for Lane B: `dispatcher.accepting`, `in_flight`, `await drain(timeout_s)`.

## 5. Before / after

5 scenarios × before (`d14300a`) / after, plus a concurrency sweep. Raw JSON in `results/`; regenerate with `python -m sim.compare`. The sim runs on a real-time clock, so absolute numbers move between runs of the same seed (seed 7 "before" gave 1,848 dials in the first run and 1,328 here). The **harm metrics are 0 in every after-run**.

| scenario | dials before → after | never dialed | PTP borrowers | 429s | dups <10 min | after PTP | burned | stuck | PII lines |
|---|---|---|---|---|---|---|---|---|---|
| seed 7 | 1,328 → **10,600** | 7,408 → 2 | 143 → 1,253 | 576 → 11 | 128 → **0** | 115 → **0** | 198 → **0** | 40 → **0** | 3,192 → **0** |
| seed 42 | 2,603 → **10,768** | 6,933 → 0 | 293 → 1,239 | 507 → 8 | 159 → **0** | 278 → **0** | 306 → **0** | 40 → **0** | 5,673 → **0** |
| seed 7, `--replicas 3` | 2,152 → **10,558** | 7,200 → 15 | 220 → 1,308 | 701 → 28 | 381 → **0** | 214 → **0** | 271 → **0** | 40 → **0** | 4,965 → **0** |
| seed 7, `--hang-rate 0.05` | 719 → **10,196** | 7,600 → 0 | 85 → 1,174 | 106 → 9 | 68 → **0** | 37 → **0** | 105 → **0** | 40 → **0** | 1,504 → **0** |
| seed 42, `--hang-rate 0.05 --replicas 3` | 893 → **10,273** | 7,600 → 1 | 92 → 1,199 | 138 → 9 | 54 → **0** | 73 → **0** | 134 → **0** | 40 → **0** | 1,884 → **0** |

Out-of-window dials and over-cap borrowers are 0 in every after-run; the latest dial is 18:49 in every after-run (D4).

**Hidden problem:** in these "before" runs `out_of_window_dials = 0`, because the slot leak stopped dialing (latest dial 10:50-18:24) **before** 19:00 arrived. The window bug only shows on days the pacer survives, a concrete case of one problem hiding behind another.

### Concurrency sweep (after fix, seed 7)

| concurrency | dials | 429s | reached | peak dials/h |
|---:|---:|---:|---:|---:|
| 20 | 5,695 | 7 | 2,245 | 559 |
| 40 | 10,600 | 11 | 3,844 | ~1,050 |
| 63 | 11,478 | 8 | 4,051 | 1,075 |
| 120 | 11,505 | 8 | 4,167 | 1,079 |

**Binding constraint:** above ~40 channels, extra concurrency adds nothing; halving to 20 halves throughput. The ceiling is the **vendor start rate as we pace it**: 28 starts / 80 s ≈ 21/min ≈ 1,260/h theoretical, ~1,075/h observed. At 40 channels the channel limit and the rate limit nearly coincide.
- "Bump to 120" is refuted: same dials, and it breaches the 40-channel licence.
- What raises throughput: a rate budget closer to the vendor's real 30/min (a shared or vendor-synchronised limiter instead of a wide margin), more trunks or vendors each with their own 30/min, and better contact strategy (more RPC per dial).

**AI correction:** the initial Little's-law estimate (mean holding ≈ 125 s → 40 channels ≈ 19 starts/min, i.e. "channels bind") was refuted by the sweep: 63 and 120 channels gave no gain.

## 6. Found but not reported
1. The scheduler high-watermark is checked per replica against a local queue size, so 2 replicas push the queue to 690 (> 300).
2. The 429 path enqueues twice (re-queue + `pending`), a self-amplifying loop.
3. `SlotPool.release()` notifies via a new task on `get_event_loop()` (deprecated) and accepts an unbalanced release.
4. Hung calls are recorded by the vendor as `hung`, while the pacer would record `no_answer` after 3,600 s: pacer and vendor disagree on what happened.
5. Existing tests never exercise the 19:xx boundary or the dispatcher/scheduler, which is why "all tests pass".
6. A pod killed mid-call left borrowers `in_progress` forever: no lease, no recovery (fixed by D1 leases).
7. Exception messages logged the phone number (`dispatcher.py:55`).
8. On Windows the simulator needs `tzdata`, and the 15.6 ms timer makes sim time coarse (18.75 sim-s steps); this affects rate-limit precision only.
9. **Found in the second-pass audit of our own fixes** (tests in `tests/test_audit.py`, all failing on `75f20a6`):
   - no fencing token, so a pod paused past its lease could overwrite the new owner's live call;
   - "3 attempts per day" implemented as "3 ever": capped no-answer borrowers were closed permanently, and attempts never reset across days;
   - no `vendor 429` log line, so the 429-storm alarm in `infra/alarms.tf` could never fire;
   - phone numbers leaked through formatted exception tracebacks;
   - the scheduler claimed borrowers in the 18:50-19:00 no-start window.

   One suspect was disproved and dropped: ISO timestamps without microseconds still sort correctly against those with them.
