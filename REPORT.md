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

**D5. Several pods, one trunk.** The 24-Nov root of the 429 storm: *each ECS task enforced its own copy of the trunk budget*. (a) Split the budget statically per task: simple, but a dead task halves capacity and a rollout's old+new tasks double it. (b) A Redis token bucket: right at 50 lenders, but a new dependency today. **(c) Chosen: a trunk-wide budget in the database we already have.** Channels are counted *from the call leases themselves*, inside the same compare-and-set that claims the borrower (`… AND (SELECT count(*) … in_progress AND lease_until > now) < 40`), so crashed pods' channels free themselves when their leases expire. Starts come from one shared sliding-window log, and a 429 pauses every pod. When the trunk is full, one worker per pod polls with jittered backoff. **Where the AI was wrong:** the first version was correct but cut throughput to 2,300-3,500 dials/day, because 120 idle workers polled an unindexed `COUNT(*)` 67k times. Found by measuring; fixed with a partial index and one poller per pod.

**Second-pass audit (each proven by a test that failed first).**
- **Fencing token:** a pod frozen past its lease could mark the new owner's *live* call done. Every claim now increments `claim`, and owner writes apply only if it still matches.
- **Day rollover:** "3 attempts per day" had been coded as "3 ever". Unreachable borrowers were closed for good, and attempts never reset. Attempts are now counted per IST day, and capped no-answer borrowers return at the next window.
- **Dead alarm:** nothing logged `vendor 429`, so the 429-storm alarm could never fire. Now logged.
- **PII in tracebacks:** redaction now runs on the fully formatted line, so exception text is covered too.
- **Late claiming:** the scheduler kept claiming between 18:50 and 19:00 and burned start tokens. It now uses the same gate as the dialer.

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

**Several pods on one 40-channel trunk** (`--dialers 3`, seeds 7 / 42):

| | dials | vendor 429s | peak live calls | harm metrics |
|---|---|---|---|---|
| 3 pods, per-process budget (24-Nov design) | 13,011 / 11,897 | **14,662 / 9,215** | **84** (licence is 40) | 0 |
| 3 pods, **shared trunk budget** | 10,930 / 11,197 | 32 / 29 | **40** | 0 |
| 1 pod, shared (no regression) | 10,738 / 10,764 | 58 / 45 | 40 | 0 |

The per-process "extra" dials come from running 84 channels on a 40-channel licence, so they aren't a gain. With the shared budget, 3 pods deliver one trunk's worth of calls, never exceed the licence, and don't storm the vendor.

**Regression tests.** 8 tests, one per symptom, committed failing on the original code (`0a7a2cb`), plus lease-recovery, drain, shutdown and health tests. All pass.

## 4. Infrastructure (Part C)

Terraform is split into `infra/*.tf`; full tables in `docs/LANE_B_INFRA.md`. Nothing was deployed.

### 4.1 How infra caused or amplified the incident

| Symptom | Code cause | Infra cause (24-Nov `main.tf`) | Interaction |
|---|---|---|---|
| Duplicate calls | R2, R3 | SQS `visibility_timeout_seconds = 60` vs calls up to 600 s; `RUN_SCHEDULER=true` on every task | A message for a live call became visible again after 60 s, and another task dialed the same borrower. With 6 tasks, 6 schedulers enqueued the same rows. Code made the duplicates; infra multiplied them by task count. |
| 429 storm | R1, R5, R7 | CPU target tracking 2→20 tasks, each with `MAX_CONCURRENCY=40` | At 10:15: 6 × 40 = **240 "channels" on a 40-channel, 30-starts/min trunk**. CPU came from retry churn, so scale-out fed itself. |
| Calls cut at 18:00 | R1 / no lease | `stopTimeout = 30` (Fargate max 120); `main.py` ignored SIGTERM | SIGTERM ignored, SIGKILL 30 s later: every live call dropped and its borrower was stranded `in_progress`. |
| Health green all day | R1 | `healthCheck = "exit 0"` | ECS never replaced the wedged task; humans restarted it at 13:10 and 17:30. |
| PII; growing log bill | R6 | Log group with no retention, no KMS; task role `Action=*` | Raw PII kept forever and readable by anything in the account. |
| VAPT reached RDS; data residency | none | `us-east-1`, `publicly_accessible = true`, SG `0.0.0.0/0:5432`, unencrypted, no backups, password in code | Pure infrastructure. |

### 4.2 What we fixed, in priority order (harm × likelihood)
1. **RDS private:** subnet group, `publicly_accessible=false`, ingress from the task SG only.
2. **Secrets:** DB password via `manage_master_user_password`, vendor key in Secrets Manager injected through `secrets`; `.env` git-ignored, `.env.example` only. **The old key and password are treated as compromised and must be rotated.**
3. **Residency:** `ap-south-1`, DR to `ap-south-2` (both in India).
4. **IAM:** separate execution role (pull, logs, 2 secrets) and least-privilege task role (queue, KMS key, RDS IAM auth, task protection, metrics).
5. **RDS resilience:** KMS encryption, multi-AZ, 14-day backups copied to ap-south-2, deletion protection, final snapshot.
6. **Logs:** 30-day retention, CMK, PII metric filter, scoped readers.
7. **SQS:** visibility 900 s (> 600 s call), DLQ after 3 receives, SSE-KMS, 12 h retention.
8. **Network:** private subnets, no public IPs, a task SG with no ingress.
9. **Scaling:** CPU autoscaling removed; 1 scheduler task; 2 dialers that draw from the **trunk-wide budget** enforced in the DB (D5), so each is configured with the whole trunk (40 channels, 28 starts/min). A dead dialer doesn't halve capacity, and a rollout can't oversubscribe the trunk.
10. **Deploys:** `stopTimeout=120`, drain, task protection, circuit breaker with rollback, a real health check.
11. **Image:** version-pinned, immutable ECR tags with scan-on-push; Dockerfile on `python:3.11.9-slim-bookworm`, non-root UID 10001, copies only `pacer/`, `.dockerignore`, exec-form CMD, `HEALTHCHECK`.

**Next, in order:**
1. Rotate the leaked vendor key, and migrate and delete the data in us-east-1, with evidence for Security.
2. Run `terraform validate`, `checkov`, `tfsec`, `hadolint` and `docker build` in CI. These tools were not available on our machines, so we claim no clean scan; references and variables were checked by script.
3. Pin the base image digest.
4. Read-only root filesystem with a tmpfs.
5. VPC endpoints instead of NAT once volume grows.

(The deploy-overlap gap found in review, where old and new tasks together used 2× a static per-task split, is closed by D5.)

### 4.3 Safe shutdown
Calls last up to **600 s**, but Fargate allows at most **120 s** from SIGTERM to SIGKILL, so draining alone cannot save a long call. Three layers close the gap:
1. **Don't get chosen.** While `in_flight > 0` the task holds **ECS task scale-in protection** (agent endpoint, 15-min expiry renewed every 5 min, released when idle), so scale-in and deploys stop only idle tasks. CPU scale-in is gone.
2. **Drain when told.** SIGTERM → stop the scheduler → stop claiming → `dispatcher.drain(110 s)` hands back queued claims and waits for live calls → exit before SIGKILL.
3. **Recover what still dies** (OOM, AZ loss): the in-call lease (600 + 120 s) expires and `claim_due` returns the borrower to the pool. Nobody is stranded.

Tests (`tests/test_shutdown.py`) raise a real SIGTERM against the real dispatcher: no CDR starts after SIGTERM, in-flight calls finish, `in_flight == 0`, no borrower `in_progress`.

### 4.4 Scaling decision
Limits per trunk: 40 channels and 30 starts/min, so at most **1,800 starts/h whatever the pod count**. Both lanes measured independently (2 seeds; 20/40/63/80/120 channels): **20 → 40 doubles throughput** (8.8 → 16.9 starts/min, so channels bind there, implying a ~142 s mean holding time), then **the curve is flat** (~1,065/h at 63, 80 and 120). Above 40, our own pacing binds (28 starts per 80 s, including the skew margin). Correctness (0 duplicates, 0 stuck, 0 out of window) holds at every size.

**Decision: do not autoscale the dialer on CPU, ever.** The trunk budget is now **shared across pods in the DB** (D5): measured, 3 pods hold exactly 40 channels with ~30 429s a day, versus 84 channels and 9-15k 429s with per-process budgets. So pod count is free to change for **availability** (e.g. 2-3 dialers across AZs) without changing load on the trunk. Scale on *backlog per available token*, never CPU. Move the budget to Redis when DB polling becomes significant (§5). More throughput comes from more trunks or vendors and better connect rates, not pods.

### 4.5 Alarms (`infra/alarms.tf`); each would have paged within 10 min on 24-Nov

| Alarm | Metric | Threshold | Why |
|---|---|---|---|
| Out-of-window dial | log metric on `dialing borrower=` | > 0 in 1 min, armed 19:00-08:00 IST | RBI FPC breach; pages on the first 19:0x dial, independent of the code gate |
| PII in logs | log filter `[6-9][0-9]{9}` | > 0 in 1 min | DPDP; guards the masking fix |
| Stalled with backlog | `IF(SQS visible > 50 AND dials < 25)` | 2 × 5 min | The slot leak: queue full, nothing dialing; fires by ~11:00 |
| Vendor 429 storm | log metric on vendor 429 | > 20 per 5 min, 2 periods | The 10:15 scale-out to 240 phantom channels |
| Queue age | SQS `ApproximateAgeOfOldestMessage` | > 900 s, 2 × 5 min | Stuck consumers or a redelivery loop (duplicates) |

### 4.6 Cost
Method: Σ units × unit rate, 730 h/month, assumed ap-south-1 list prices (to be verified on the AWS calculator), ₹88 = $1; telephony and LLM costs excluded.

| Item | Today (1 lender, ~12.6k dials/day) | 5 lakh dials/day (~50 lenders) |
|---|---|---|
| Fargate | 3 small tasks: **$25** | 14 tasks (0.5 vCPU, 1 GB): **$232** |
| RDS Postgres multi-AZ | m7g.large ×2 + 100 GB: **$290** | r7g.xlarge ×2 + 1 TB: **$861** |
| Shared limiter (Redis) | none | 2 × r7g.large: **$365** |
| NAT (2 AZ) | **$82** | **$85** |
| SQS, logs, KMS, Secrets, ECR/backups | **~$14** | **~$209** (per-lender keys and secrets) |
| **Total** | **≈ $420/mo ≈ ₹37k** | **≈ $1,750/mo ≈ ₹1.54 lakh** |

Today RDS (~70%) and NAT (~20%) dominate. At scale AWS is **≈ ₹0.01 per dial**: the real cost is trunk minutes. The biggest lever on the 24-Nov bill was log retention (fixed).

## 5. Way forward (Part D)

**Demand at 5 lakh dials/day:** 45k/h ≈ **760 starts/min**; at ~142 s holding that's **~1,800 concurrent channels ≈ 45 trunks**. The constraint is commercial (trunks and vendors), not compute.

**What breaks first, in priority order.**
1. **Trunk budget in one Postgres:** fixed for one trunk today (D5), but at ~45 trunks and ~760 starts/min, budget polling should move to Redis (one key per trunk) so the DB keeps only state transitions.
2. **The DB hot path:** claim/lease at ~760/min is fine, but `fetch_due` across 50 lenders needs partitioning by lender and an index on `(lender_id, status, next_attempt_at)`.
3. **One queue for all lenders:** a large lender's backlog starves the rest.
4. **Hard-coded compliance:** windows, caps, holidays and DND differ per lender.
5. **A single vendor:** one outage stops everything.
6. **Log-derived metrics:** they don't scale to 50 tenants.

**Target pacer design.**
- The DB state machine `pending → queued → in_progress → done` with leases is the source of truth, and the queue is only a hint, so redelivery is a no-op.
- A **shared limiter per trunk**: a distributed semaphore for channels plus a token bucket for starts, acquired after the claim and before the dial, with budgets set in per-vendor config, not pod env.
- A **compliance gate at dial time**, as a per-lender policy object (window, cap, holidays, DND, last-start buffer).
- **Fairness:** weighted per-lender token shares and deficit round-robin dequeue, with a per-lender kill switch.
- A **vendor adapter interface**, routing by trunk health, cost and connect rate.

**Target AWS architecture (India only).**
- ap-south-1 across 3 AZs: Fargate dialers in private subnets, scaled on backlog per available token.
- A scheduler with DB-lease leader election.
- RDS, later Aurora Postgres, partitioned by lender; ElastiCache Redis for the limiter; SQS per lender tier with DLQs.
- **DR in ap-south-2:** cross-region backups now; later a pilot-light Aurora Global secondary (RPO ≤ 5 min, RTO ≤ 1 h).
- **Isolation per lender:** schema (or database), KMS key (crypto-shred on exit), IAM conditions on `lender_id`, its own log group, masked exports only.

**Ops' 2× throughput ask.** The binding constraint is the vendor start rate as we pace it, then licensed channels (§3 sweep: 40 → 120 channels gave +8%, 20 → 40 gave 2×). More pods or channels on the same trunk add nothing. What raises throughput:
- a shared, vendor-synchronised limiter, so the skew margin can shrink toward the real 30/min (~+40% ceiling);
- **2× trunks or a second vendor** (commercial, with lead time);
- faster no-answer/busy detection, which frees channels sooner;
- right-party targeting, which raises useful dials per channel.

**Next 2 weeks.** Merge, run the campaign on the fixed split, rotate keys, apply Terraform in ap-south-1 and delete the us-east-1 data, enable the alarms, add CI static scans, and game-day a scale-in and a deploy mid-campaign.

**Next quarter.** Shared limiter and backlog scaling; per-lender policy and isolation; fair scheduling; a second vendor; EMF metrics with SLOs; Aurora and the DR pilot light; onboard lenders in waves of 5.

**Caught within 10 minutes by:** the out-of-window, PII, stalled-with-backlog, 429 and queue-age alarms (§4.5).

**Open questions we could not answer alone.**
1. Is a call that starts at 18:58 and ends at 19:04 a breach? We stop starting calls at 18:50. *Lender compliance.*
2. Does the 3-attempt cap count only calls the vendor placed? *Lender.*
3. What is the minimum gap after a PTP or a refusal, and does it span days? *Lender and compliance.*
4. Is the window in IST or borrower-local time, and are Sundays and holidays excluded? *Compliance.*
5. Is 30-day masked log retention acceptable, and how long must call records be kept? *DPO.*
6. May lenders receive log exports at all, or only generated CDR reports? *DPO.*
7. Does DR in ap-south-2 satisfy each lender's outsourcing contract? *Lender infosec.*

## 6. Assumptions

1. The 08:00-19:00 window applies to the whole call, so no call starts after 18:50 (`last_start_buffer_s`). **Lender compliance to confirm.**
2. A vendor timeout (no final response in 600 s) counts as an attempt, since the phone may have rung; a 429 does not (vendor docs: not placed).
3. The vendor CDR ledger read by `sim/report.py` is ground truth.
4. One trunk = 40 channels, 30 starts/min; we pace at 28 per 80 s for skew headroom, enforced trunk-wide in the DB across all dialers (D5).
5. The longest call is 600 s, so SQS visibility is 900 s and the in-call lease is 720 s.
6. Task protection blocks scale-in and deploy replacement but not infrastructure failure, which leases cover.
7. The VPC (private subnets in ≥ 2 AZs, NAT or endpoints) exists outside this Terraform.
8. Cost rates are assumed list prices, not verified online.
9. The simulator runs on wall-clock time; every claim uses ≥ 2 seeds, and absolute totals vary between runs.
10. **The shared trunk budget is only shared if the store is.** In this repo `pacer/main.py` gives each process its own in-memory store (the stand-in for RDS), so it is cross-task only once the store is backed by RDS, as in production. The simulator's `--dialers N` runs N pods on one store to model exactly that. Until then, keep `desired_count = 1` for dialers or restore the static split.
