# INC-2411: VOIZ Pacer incident report

Lender A collections campaign, 24-Nov-2026 · Severity SEV-1 · Full detail: `docs/LANE_A_RCA.md` (code), `docs/LANE_B_INFRA.md` (infra).

## Summary

On 24-Nov the pacer called borrowers twice (once right after a promise to pay), placed calls after 19:00, collapsed from ~800 dials/h to ~20, burned attempts on calls never placed, cut off 30+ live calls at scale-in, and wrote names, mobiles and amounts into logs shared with the lender.

**One code bug did most of the damage:** every hung vendor call leaked one of 40 channel slots (an uncaught `TimeoutError`), so dialing stopped within ~2.5 h and a restart "fixed" it for ~2 h. **Duplicates came from both code and infra:** two scheduler replicas with no claim, a racy check-then-act, a 429 path that enqueued twice, and an SQS visibility timeout (60 s) shorter than a call (up to 600 s). **Infrastructure amplified everything:** CPU autoscaling multiplied concurrency 6× against one trunk (429 storm), a 30 s stop timeout plus no SIGTERM handling killed live calls, and an `exit 0` health check stayed green all day.

After the fix, across 2 seeds and 3 non-default scenarios: **dials ×4-14, never-dialed ~7,000 → 0-15, and duplicates, dials after PTP, out-of-window dials, burned attempts, stuck borrowers and PII log lines are 0 in every run**. Vendor 429s fell ~98%.

## 1. Root-cause analysis (Part A)

| # | Symptom | Root cause | Evidence |
|---|---|---|---|
| R1 | Throughput collapse; restarts help for ~2 h | Vendor hangs ~2% of calls. `wait_for` raises `TimeoutError` at `dispatcher.py:40`, not caught, so the slot is never released and the borrower stays `in_progress` | 39 `TimeoutError` tracebacks; `stuck_in_progress = 40` = all slots; 16 hangs/h → 40 slots in ~2.5 h |
| R2 | Called twice within minutes | 2 scheduler replicas run the same SELECT with no claim (`scheduler.py:38`); `get`→`mark_in_progress` race (`dispatcher.py:27-32`); 429 path re-queues **and** resets to pending (`:47-48`); **+ infra:** SQS visibility 60 s < 600 s call | 115 duplicates (381 with 3 replicas); queue depth 690 vs watermark 300 |
| R3 | Called right after promising to pay | Dispatcher skips only `in_progress`, not `done` (`dispatcher.py:28`), so stale duplicates dial closed borrowers | 180 dials after PTP |
| R4 | Calls at 19:20 / 19:41 | `8 <= hour <= 19` (`compliance.py:9`) admits 19:00-19:59; window checked only at enqueue | 22 out-of-window dials, latest 19:57 |
| R5 | 3/3 attempts with 0 rings | Attempt counted before dialing (`dispatcher.py:33`); a 429 means "not placed" | 209 attempts burned, 188 over the cap |
| R6 | PII in log export | Name, phone, amount logged (`dispatcher.py:37,55,61`); **+ infra:** no retention, no KMS | 3,904 log lines with a mobile number |
| R7 | 429 storm, calls cut at 18:00, health green | No client-side pacing; **infra:** 2→6 tasks × `MAX_CONCURRENCY=40`, `stopTimeout=30`, no SIGTERM handling, `exit 0` health check | 248 429s on 1 process; see §4 |

**Claims that were wrong or misleading.** "Nothing is stuck in the DB": 40 borrowers were stuck `in_progress`. "Is the LLM slowing calls?": the pacer never calls the LLM; by 10:30 most slots had leaked. "Bump concurrency to 120": refuted below (no gain, and it breaches the licence). "CPU was high, scale out": CPU was never the constraint; scaling caused the 429 storm. "Health checks green": true, and meaningless (`exit 0`).

**Hidden behind other problems.** In several baseline runs `out_of_window_dials` is 0, because the slot leak stopped dialing before 19:00. The window bug only appears once throughput is fixed.

**Not reported by anyone.** Per-replica high-watermark; double-enqueue on 429; unbalanced `SlotPool.release()`; vendor records `hung` while the pacer would record `no_answer`; no lease, so a killed pod strands borrowers forever; existing tests never touch the 19:xx boundary or the dispatcher, which is why "all tests pass".

## 2. Options and decisions (Part B)

**D1. One call per borrower across pods.** (a) Single scheduler via leader election: simple, but doesn't stop SQS redelivery or worker races. (b) SQS FIFO deduplication: 5-min window vs 10-min calls. **(c) Chosen: an atomic claim/lease in the DB.** `pending→queued→in_progress` are compare-and-set updates (`UPDATE … RETURNING`, on Postgres `FOR UPDATE SKIP LOCKED`); the loser drops the item; expired leases are reclaimed so a killed task strands a borrower for one lease, not a day. It is the only option that holds for any number of pods, replicas and redeliveries.

**D2. Hung calls.** **(a) Chosen: catch the timeout and release slot and claim in `finally`.** (b) A shorter no-answer timeout would cut real conversations, because the vendor reports only at call end. (c) A slot reaper treats the symptom and races the owner.

**D3. Vendor rate.** (a) React to 429 only: finds the limit by breaking it. **(b) Chosen for now: a sliding-window gate of 28 starts per 60 s + 20 s skew margin, with a cooldown after any 429.** (c) Target design: a shared token bucket per trunk (Redis/DynamoDB) across pods.

**D4. Compliance edge case.** Assumption: the whole call must fit in 08:00-19:00, so no call starts after 18:50 (`last_start_buffer_s = dial_timeout_s`). It costs ~1.5% of the day and is one setting if Lender A's compliance desk says start time is what counts.

Also fixed: attempts count only when the vendor placed the call; masked logs plus a redaction filter; a semaphore-backed slot pool; a shutdown contract (`accepting`, `in_flight`, `drain()`).

## 3. Before / after (Part B)

Raw JSON in `results/`; `python -m sim.compare` regenerates the tables. The simulator runs on a real-time clock, so totals vary between runs.

| scenario | dials | never dialed | PTP borrowers | 429s | dups <10 min | after PTP | burned | stuck | PII lines |
|---|---|---|---|---|---|---|---|---|---|
| seed 7 | 1,328 → **10,600** | 7,408 → 2 | 143 → 1,253 | 576 → 11 | 128 → 0 | 115 → 0 | 198 → 0 | 40 → 0 | 3,192 → 0 |
| seed 42 | 2,603 → **10,768** | 6,933 → 0 | 293 → 1,239 | 507 → 8 | 159 → 0 | 278 → 0 | 306 → 0 | 40 → 0 | 5,673 → 0 |
| `--replicas 3` | 2,152 → **10,558** | 7,200 → 15 | 220 → 1,308 | 701 → 28 | 381 → 0 | 214 → 0 | 271 → 0 | 40 → 0 | 4,965 → 0 |
| `--hang-rate 0.05` | 719 → **10,196** | 7,600 → 0 | 85 → 1,174 | 106 → 9 | 68 → 0 | 37 → 0 | 105 → 0 | 40 → 0 | 1,504 → 0 |
| seed 42, hang 0.05, 3 replicas | 893 → **10,273** | 7,600 → 1 | 92 → 1,199 | 138 → 9 | 54 → 0 | 73 → 0 | 134 → 0 | 40 → 0 | 1,884 → 0 |

Out-of-window dials and over-cap borrowers: 0 in every after-run; latest dial 18:49.

**Concurrency sweep (after fix):** 20 → 5,695 dials · 40 → 10,600 · 63 → 11,478 · 120 → 11,505. Throughput stops rising at ~40; the **vendor start rate is the binding constraint**, not channels or pods.

**Regression tests.** 8 tests, one per symptom, committed failing on the original code (`0a7a2cb`), plus lease-recovery, drain, shutdown and health tests. All pass.

## 4. Infrastructure (Part C)

<!-- LEAD: condense from docs/LANE_B_INFRA.md C1-C6 after Lane B's PRs merge. Target ~1.5 pages. -->

### 4.1 How infra caused or amplified the incident
_TODO (from Lane B C1): SQS visibility vs a 10-min call; CPU autoscaling × per-task MAX_CONCURRENCY → 429 storm; stopTimeout 30 + no SIGTERM → cut calls; `exit 0` health check; log group without retention/KMS; us-east-1._

### 4.2 What we fixed, in priority order, and what's next
_TODO (from Lane B C2)._

### 4.3 Safe shutdown
_TODO (from Lane B C3): SIGTERM → stop claiming → drain → task scale-in protection while calls are live; leases recover anything left after a hard kill (Lane A D1)._

### 4.4 Scaling decision
_TODO (from Lane B C4), using the concurrency sweep in §3._

### 4.5 Alarms
_TODO (from Lane B C5): table of metric, threshold, why._

### 4.6 Cost
_TODO (from Lane B C6): method, assumptions, figure today and at 5 lakh dials/day._

## 5. Way forward (Part D)

_TODO (from Lane B D, ≤1.5 pages): what breaks at 50 lenders / 5 lakh dials; target pacer design; target AWS architecture; the 2× throughput ask; 2 weeks vs a quarter; open questions for compliance._

## 6. Assumptions

1. The 08:00-19:00 window applies to the whole call, so no call starts after 18:50. **Lender compliance to confirm.**
2. A vendor timeout (no final response within 600 s) counts as an attempt, since the phone may have rung.
3. A 429 means the call was not placed (vendor docs), so no attempt is used and it is retried after 60 s.
4. The simulator's vendor CDR ledger is ground truth for what happened.
5. _Lane B assumptions: see `docs/LANE_B_INFRA.md`._
