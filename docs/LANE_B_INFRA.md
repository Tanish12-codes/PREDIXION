# Lane B: infrastructure, shutdown, scaling, ops (Parts C and D)

> **Update after integration (lead, PR #6):** the static budget split below (2 dialers × 20 channels / 14 starts per min) has been **superseded**. The pacer now enforces channels and starts as **one trunk-wide budget in the DB** (channel count derived from call leases inside the claim; a shared start log), and `ecs.tf` gives each dialer the whole trunk (40 / 28). A dead dialer no longer halves capacity, and rollouts can't oversubscribe the trunk. Measured with 3 pods: peak 84 → 40 live calls, 9-15k → ~30 429s/day. See REPORT §2 D5 and §3. The text below is kept as Lane B wrote it, for the history.

Scope: `infra/*.tf`, `Dockerfile`, `.dockerignore`, `.env.example`, `pacer/main.py`, `pacer/health.py`, `pacer/shutdown.py`.
Code root causes are in Lane A's RCA (`docs/LANE_A_RCA.md`). This document uses their cause IDs (**R1–R7**) and decisions (**D1–D4**), and they cite this file as **[B]**. Where infra amplifies a code bug, both IDs appear in the same row.
"Baseline" means commit `d14300a` (as deployed on 24-Nov). `main.tf:N` line numbers refer to that commit.

## C1. How infra and code combined on 24-Nov

| Symptom | Code cause (Lane A) | Infra cause (baseline evidence) | Interaction | Fix (pick, then alternatives) |
|---|---|---|---|---|
| **Borrowers dialed twice within minutes, including right after a PTP** | **R2, R3:** two scheduler replicas enqueue the same rows with no claim. The dispatcher dials from stale queue items. Fixed by D1 (claim/lease). | SQS `visibility_timeout_seconds = 60` (`main.tf:25`), while a call can last 600 s (`config.py dial_timeout_s`). `RUN_SCHEDULER=true` on every task (`main.tf:119`), with 2 to 6 tasks. | Any call longer than 60 s made its message visible again, so another task received it and dialed the same borrower while the first call was live. Autoscaling to 6 tasks also meant 6 schedulers enqueueing the same due rows. The code bug provides the duplicates; infra multiplies them by the task count. | **Picked:** visibility 900 s (600 s + 300 s margin), plus Lane A's atomic DB claim/lease as the real idempotency guard, plus exactly one scheduler task (`ecs.tf`). *Rejected for now:* a ChangeMessageVisibility heartbeat. It handles calls of any length but adds a code path that fails silently. It's the upgrade if calls exceed ~10 min, and the IAM grant already exists. Also added: DLQ after 3 receives, SSE-KMS, 12 h retention so no item outlives its day. |
| **429 storm, then throughput collapse** | **R1, R7, R5:** hung INVITEs time out with an uncaught `TimeoutError`, so slots leak (40 hangs mean 0 throughput). There was no start-rate gate, and 429s burned attempts. Fixed by D2 (finally-release) and D3 (start gate). | CPU target tracking at 50 %, 2→20 tasks (`main.tf:158-171`). Each task reads `MAX_CONCURRENCY=40` (`main.tf:118`). | At 10:15 there were 6 tasks × 40 = **240 "channels" on a 40-channel, 30-starts/min trunk**, so every task fired starts that the vendor rejected. CPU rose from retry churn, not useful work, so scale-out fed itself. Restarts "fixed" it because a fresh process has unleaked slots. | **Picked:** CPU autoscaling removed. A fixed 2 dialer tasks. The trunk's 40 channels and 28 starts/min are **one budget shared by every pod through the store** (Lane A D5: leases count live calls trunk-wide, and a shared start gate). Every dialer is configured with the *whole* trunk figure, so a dead pod costs nothing and a 200 % rollout cannot double it. *(An interim static 20/14 split per task, from this lane, was superseded by D5.)* *Next step:* move the budget to Redis when the DB poll becomes hot, then scale on backlog (D). *Rejected:* "bump to 120" (C4 shows why). |
| **30+ calls cut mid-conversation at the 18:00 scale-in** | **R1, RCA §6.6:** hard-killed tasks leave borrowers `in_progress` forever (40 stuck at baseline). Fixed by Lane A's lease expiry. | `stopTimeout = 30` (`main.tf:116`; Fargate max is 120). Scale-in cooldown 60 s. `main.py` had **no SIGTERM handler** and gathered forever. | ECS sent SIGTERM, Python ignored it, and SIGKILL came 30 s later. Every live call dropped and its borrower was stranded. | **Picked:** SIGTERM drain in `main.py` (≤110 s), `stopTimeout=120`, **ECS task scale-in protection** while `in_flight > 0`, no CPU scale-in at all, deploy min 100 % / max 200 % and a circuit breaker with rollback. Details in C3. |
| **Health checks green all day** | **R1:** slots leaked while the process was alive and idle. | `healthCheck = "exit 0"` (`main.tf:125`) measures nothing. | ECS never replaced the wedged task. Ops had to restart it manually at 13:10 and 17:30. | `pacer/health.py` fails on (1) a heartbeat older than 30 s (event loop dead), (2) 0 free slots for 15 min with fewer live calls than slots held (the leak signature), (3) a backlog in the window with no dial for 10 min. A draining task reports healthy. Scheduler-only tasks (0 channels) are judged on liveness only. It's wired into the task definition and the Dockerfile `HEALTHCHECK`. 10 tests. *Trade-off:* an unhealthy verdict replaces the task and drops its live calls, so the windows are long and fire only when the task is already doing no useful work. |
| **PII in a log export; growing CloudWatch bill** | **R6:** names, full mobiles and amounts were logged (fixed with masking). | Log group with no retention and no KMS (`main.tf:69`). Broad access, since a task role with `Action=*` (`main.tf:92`) could read everything. | Unmasked lines were kept forever, so the bill grew monthly. Anyone with log access, and the lender, got raw PII. | 30-day retention, a logs CMK, a read-only policy scoped to the group, and a **PII metric filter** (`%[6-9][0-9]{9}%`) feeding a page. Exports to lenders go through a masked extract only. **Found later:** the pacer logged *only* to a file (`logging_utils.py`, `propagate=False`). awslogs ships only stdout, so CloudWatch would have received **nothing** and every log-metric alarm would have been blind. `main.py` now adds a redacting stdout handler (test: `tests/test_main_logging.py`; setup_logging alone writes 0 bytes to stdout). |
| **VAPT reached RDS from the internet; data in the wrong country** | — | `region = "us-east-1"` (`main.tf:15`), `publicly_accessible = true` (`:58`), SG `0.0.0.0/0:5432` (`:38`), unencrypted, no backups, password in code. | Pure infra. | See C2. |

**Claims in INCIDENT.md that are wrong or misleading:**
- *"nothing is stuck in the DB"* is wrong: 40 borrowers are stuck `in_progress`.
- *"Health checks were green"* is true but meaningless, since the check was `exit 0`.
- *"LLM p95 latency"* is a red herring: the pacer's throughput is bounded by slots and the trunk, not LLM latency.
- *"bump max_concurrency to 120"* would make things worse (C4).

## C2. Terraform and Dockerfile: fixed, in priority order

Ranked by harm × likelihood. Each item is one commit on `lane-b/infra-security` or `lane-b/shutdown-health`.

| # | Finding | Fix | Status |
|---|---|---|---|
| 1 | RDS public, SG 0.0.0.0/0 (VAPT reached it) | Private subnet group, `publicly_accessible=false`, ingress from the task SG only | Fixed |
| 2 | Plain-text DB password and live vendor key in the task env and `.env` | RDS `manage_master_user_password` and a Secrets Manager secret, injected via `secrets`. `.env.example` only. **Rotate the vendor key.** | Fixed (rotation is an ops action) |
| 3 | Region us-east-1 for Indian PII | `ap-south-1`, validated variable, DR provider `ap-south-2` | Fixed |
| 4 | IAM `Action=*`, one role for both execution and task | Separate execution role (pull, logs, 2 secrets) and task role (queue, key, RDS IAM auth, task protection, metrics) | Fixed |
| 5 | RDS unencrypted, single-AZ, 0 backups, no deletion protection | KMS, multi-AZ, 14-day backups replicated to ap-south-2, deletion protection, final snapshot | Fixed |
| 6 | Logs: no retention, no KMS | 30 days, CMK, PII filter, scoped reader | Fixed |
| 7 | SQS: visibility 60, no DLQ, no SSE | 900 s, DLQ, SSE-KMS | Fixed |
| 8 | Tasks in public subnets with public IPs | Private subnets, `assign_public_ip=false`, task SG with no ingress | Fixed |
| 9 | CPU autoscaling, per-task 40 channels, scheduler on every task | Fixed 2 dialers with a split budget, 1 scheduler | Fixed |
| 10 | stopTimeout 30, no deploy safety, `exit 0` health check | 120 s, drain, protection, 100/200, circuit breaker, real health check | Fixed |
| 11 | `:latest` image, mutable tags | Digest or vX.Y.Z enforced by validation; immutable, scan-on-push ECR | Fixed |
| 12 | Provider unpinned | `required_version` and `~> 5.60` | Fixed |
| 13 | Dockerfile: `python:latest`, root, `COPY . .` (bakes in `.env` and `.git`), no HEALTHCHECK | `python:3.11.18-slim-bookworm`, UID 10001, copy only `pacer/`, `.dockerignore`, unbuffered, no pip cache, tzdata, exec CMD, HEALTHCHECK | Fixed |

**Consciously deferred (and why):**
- **Base image digest pin.** It needs registry access to resolve. CI should do it.
- **`readonlyRootFilesystem`.** The heartbeat and logs write to `/tmp` and `logs/`, so it needs a tmpfs volume. Low risk, next sprint.
- **VPC endpoints instead of NAT.** The cost is roughly equal today (C6). Do it when data volume grows.
- **WAF/GuardDuty/Config.** These are account-level and out of this repo's scope.
- **Per-lender KMS keys.** This is part of multi-tenancy (D).
- **RDS IAM-auth user creation (`pacer_app`).** It needs a migration, not Terraform.

**Static tools.** `terraform`, `checkov`, `tfsec`, `hadolint` and `docker` were not available on the hackathon machines, so nothing was claimed from local scans. They now run in CI on every PR (`.github/workflows/ci.yml`). The first CI run caught two real Lane B mistakes, an invalid HCL escape and fmt drift, both fixed (#16, #18).

| CI job | What it guards |
|---|---|
| `tests` (Python 3.11 + 3.14) | unit and regression tests, plus `telephony.py`/`report.py` byte-identical to `d14300a` |
| `incident` | replays the day (seed 7; seed 42 + 5 % hangs + 3 replicas) and **fails on any customer-harm metric > 0** or dials < 7,000. It passes on main and fails on the 24-Nov baseline. |
| `container` | builds the real image: UID 10001, health check passes, logs on stdout, `docker stop` (SIGTERM) exits 0 in < 25 s |
| `terraform` | `fmt -check`, `validate` |
| `checkov` | **enforcing**; the 8 triaged findings are inline `#checkov:skip` comments with reasons, so any new finding fails |
| `hadolint`, `gitleaks` | Dockerfile lint; secrets in PR commits |

tfsec is omitted because it is deprecated in favour of Trivy, and checkov covers it. Dependabot is scoped to patch base-image updates and non-major dependency updates.

## C3. Safe shutdown

**The gap.** A call lasts up to 600 s (`dial_timeout_s`). Fargate gives at most **120 s** between SIGTERM and SIGKILL. No drain alone can save a 10-minute call.

**How it is closed, in layers:**
1. **Don't get chosen.** While `in_flight > 0`, the dialer holds **ECS task scale-in protection** (`PUT $ECS_AGENT_URI/task-protection/v1/state`, 15-min expiry renewed every 5 min, released when idle; `pacer/shutdown.py`). Scale-in and rolling deploys then stop only idle tasks. The expiry means a crashed process can't pin a task forever. CPU scale-in is also gone entirely.
2. **Drain when told.** On SIGTERM `main.py` stops the scheduler, sets the worker stop event, calls Lane A's `dispatcher.drain(110)` (queued-but-unstarted claims are handed back), waits for in-flight calls, cancels whatever is left, and exits before the 120 s SIGKILL.
3. **Recover what still dies.** AZ loss, OOM and Fargate maintenance are hard kills. Lane A's in-call lease (900 s = 600 s cap + 300 s margin) expires, and `claim_due` returns the borrower to the pool. Nobody is stranded `in_progress`.

**Tests** (`tests/test_shutdown.py`, real Dispatcher/Store/MockTelephony at 1200× speed):
- After `signal.raise_signal(SIGTERM)` there are **no CDRs started later than ~2 timer ticks (40 sim-s) after SIGTERM** (widened from 1 sim-s in #11: on Windows the handler runs via `call_soon_threadsafe` and timers tick every 18.75 sim-s), in-flight calls finish, `in_flight == 0`, no borrower is `in_progress`, and every attempt has `ended_at`.
- When calls outlive the budget, the drain reports `clean=False` and exits inside the budget instead of hanging.
- Hung calls time out and leave nothing in_progress with full slots. It failed on the baseline (`slots.free == 0`, Lane A's leak) and passes since Lane A's fix; the temporary `xfail` marker was removed in #5.
- Task protection goes on while calls are live and off when idle, and is a no-op outside ECS.
- Mutation check: removing the stop-event set makes the main drain test fail.

## C4. Scaling: what actually limits throughput

**Model.** Two vendor limits per trunk: **40 concurrent channels** and **30 starts per rolling 60 s**.
- Rate ceiling: 30 × 60 = **1,800 starts/hour**, regardless of pod count.
- Little's law: starts/min = channels ÷ mean holding time (in minutes).
- Lane A's holding-time estimate: 0.05×2 + 0.10×5 + 0.45×37.5 + 0.40×240 + 0.02×600 ≈ **125 s**, so 40 ÷ 2.08 min ≈ **19 starts/min ≈ 1,150/h**. That's below 30/min, so the **channels bind first**. Reaching the 30/min ceiling would need 30 × 2.08 ≈ **63 channels**, and past that the vendor rate binds.

**Measured on main @ `ca3004e`** (both lanes merged, `--concurrency C --seed S`, 8,000 borrowers, one simulated day):

| C (channels) | seed | dials/day | vendor 429s | stuck in_progress | dups ≤10 min | out-of-window | mean dials/h 09–17 | ≈ starts/min |
|---|---|---|---|---|---|---|---|---|
| 20 | 7 / 11 | 5,743 / 5,754 | 8 / 3 | 0 / 0 | 0 / 0 | 0 / 0 | 535 / 531 | 8.9 |
| 40 | 7 / 11 | 11,027 / 10,965 | 8 / 11 | 0 / 0 | 0 / 0 | 0 / 0 | 1,022 / 1,008 | 16.9 |
| 63 | 7 / 11 | 11,477 / 11,495 | 8 / 8 | 0 / 0 | 0 / 0 | 0 / 0 | 1,060 / 1,067 | 17.7 |
| 80 | 7 / 11 | 11,493 / 11,522 | 9 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 1,063 / 1,063 | 17.7 |
| 120 | 7 / 11 | 11,494 / 11,566 | 8 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 1,061 / 1,067 | 17.7 |

For comparison, the baseline (seed 7, 40 channels) gave 1,365–1,848 dials/day, depending on the run, with 40 stuck in_progress.

**Reading.**
1. **20 → 40 channels doubles throughput**, from 8.8 to 16.9 starts/min. That's linear, so channels are binding in this range.
   - The implied mean holding time is 40 / 16.9 ≈ **142 s** (20 / 8.8 ≈ 136 s), a bit above Lane A's 125 s estimate. Retries and timeouts add holding time.
   - So the true 40-channel ceiling is ~17/min (~1,010/h), not 19.
2. **Beyond 40 the curve is flat**: 63, 80 and 120 all give ~1,065/h ≈ 17.8/min. That **refutes the "63 channels reaches 30/min" half of the estimate.**
   - What binds now is **our own pacing**: Lane A's D3 gate allows 28 starts per 80 s (60 s + 20 s skew margin), at most **21/min ≈ 1,260/h** theoretical and ~1,070/h observed. Lane A's RCA §5 reaches the same conclusion independently, with a single-seed sweep within 4 % of ours.
   - The margin exists because of real clock skew (Windows' 15.6 ms timer in the sim; latency and skew in production; RCA D3). Narrowing it is the cheapest throughput lever, but only with a shared, vendor-synchronised limiter (D).
   - At 40 channels the channel limit (~17/min) and our pacing limit nearly coincide, which is why 40 → 63 gains only ~5 %.
3. **120 channels buys nothing**: +0.4 % dials vs 63, which is within run-to-run noise. 429s stay flat (0–8) because the D3 gate, not the channel count, sets the start rate.
   - Without the gate (the baseline), extra channels turn directly into rejected starts. 120 per task × 6 tasks is the 24-Nov 429 storm.
   - So "bump to 120" adds no throughput after the fix and adds 429s without a gate. It would also breach the 40-channel licence (Lane A RCA §3).
4. **Correctness holds at every size and both seeds**: 0 stuck, 0 duplicates, 0 out-of-window, 0 PII lines.

**Scenarios we never tuned for** (main @ `68bf70e`, 40 channels, default flags otherwise):

| Scenario | Dials | 429s | Never dialed | Stuck / dups / after-PTP / over-cap / out-of-window / PII | Latest dial | Dials/h 09–17 | 18:00 hour |
|---|---|---|---|---|---|---|---|
| seed 99 | 10,499 | **121** | 32 | 0 / 0 / 0 / 0 / 0 / 0 | 18:49:40 | 973 | 773 |
| seed 7, `--hang-rate 0.10` (5× default) | 8,930 | 35 | 11 | 0 / 0 / 0 / 0 / 0 / 0 | 18:50:00 | 833 | 649 |
| seed 99, `--hang-rate 0.10 --replicas 3` | 8,774 | 36 | 7 | 0 / 0 / 0 / 0 / 0 / 0 | 18:50:00 | 812 | 705 |

**What these numbers show:**
- **Correctness holds** under conditions nobody tuned for: every harm metric is 0.
- **5× hangs cost ~15 % throughput, as Little's law predicts.** Each hang holds a channel for the 600 s cap, so the mean holding time rises by ~0.08 × 600 s ≈ 48 s and starts/min fall in proportion. This is the number behind Open Question 9 (a separate INVITE setup timeout).
- **The ~5,900–6,400 borrowers still `pending` at day end are not a bug, and not unmet demand.** Only 7–32 were never dialed. The rest got a retryable outcome (no answer, busy) and have their next attempt scheduled after today's window. That's the retry policy working, not capacity running out.
- **The 18:00 hour is lower by design.** No call starts after 18:50 (the last-start rule), so the hour has ~50 minutes of starts: ⁵⁰⁄₆₀ × 973 ≈ 811 expected vs 773 measured.
- **Unexplained: seed 99 shows 121 vendor 429s**, against 0–13 in every other run. It's still ~1 % of dials, with no attempts burned (a 429 doesn't count as an attempt). We haven't established why this seed's start pattern trips the vendor window more often. Next steps: re-run it, and log the gate's start timestamps against the vendor's to check whether the 20 s skew margin is too thin for bursty minutes.

**Caveat.** The sim runs on wall-clock time (±10 %), so I used 2 seeds. An earlier run on a pre-merge local build agreed within ~1 % on dials. That earlier run showed 10–13 429s at 120 channels, which this run on main does not reproduce (8 / 0). Treat the 429 differences between sizes as noise.

**Recommendation.**
- No CPU autoscaling, ever, for the dialer. CPU doesn't track the bottleneck.
- Today: a fixed task count, with **one shared trunk budget** (channels and starts) enforced through the store (Lane A D5). Every dialer is configured with the whole trunk figure.
- Next: move the budget to Redis if the DB poll gets hot. Pods can then scale on **queue backlog** for availability without ever adding phantom channels.
- To go faster, buy channels or trunks, or improve connect rates. More pods don't help.

## C5. Alarms (`infra/alarms.tf`; each would have paged within 10 min on 24-Nov)

| # | Alarm | Metric | Threshold / period | Why / what it catches on 24-Nov |
|---|---|---|---|---|
| A1 | Out-of-window dial | `VoizPacer/Dials` (log filter on `dialing borrower=`) | Sum > 0 over 1 min; **actions armed 19:00–08:00 IST only** by EventBridge Scheduler | RBI FPC breach. It would have paged at the **first** 19:0x dial, before the 19:20/19:41 CDRs. It's independent of the code gate that failed. |
| A2 | PII in logs | `VoizPacer/PiiPhoneInLogs` (filter `%[6-9][0-9]{9}%`) | Sum > 0 over 1 min | DPDP. It would have fired on the first log line at 08:00. It regression-guards Lane A's masking. |
| A3 | Stalled with backlog | metric math `IF(SQS visible > 50 AND Dials < 25, 1, 0)` | 2 × 5 min | "Queue full, nothing dialing" (slot leak). Dials/h fell from 773 to ~50 while the queue held 300+, so it fires by ~11:00 instead of a human noticing. |
| A4 | Vendor 429 storm | `VoizPacer/Vendor429` (needs a `vendor 429` log line from Lane A) | > 20 per 5 min, 2 periods | The 10:15 scale-out to 240 phantom channels. |
| A5 | Queue age | `AWS/SQS ApproximateAgeOfOldestMessage` | > 900 s (one visibility cycle), 2 × 5 min | Items not consumed, or redelivered in a loop (the duplicate-call mechanism). |
| — | DLQ not empty (ticket, not page) | `AWS/SQS ApproximateNumberOfMessagesVisible` on the DLQ | > 0 | Poison items. |

I'd add per-trunk `free_slots == 0 for 15 min` and `stuck in_progress > 0 past lease` once the app emits EMF metrics. Today the health check covers them per task.

## C6. Cost

**Method over the number.** Monthly cost is Σ (units × unit rate), with 730 h/month and 30 days. **The rates are my assumptions for ap-south-1 list prices and must be checked against the AWS pricing page/calculator before being quoted.** The FX rate is ₹88 = $1. Telephony, LLM and voice-agent costs are out of scope (they dwarf AWS).

| Item | Unit rate (assumed) | Today: 1 lender (~12.6k dials/day*) | 5 lakh dials/day (~50 lenders) |
|---|---|---|---|
| Fargate ARM vCPU / GB-h | $0.0373 / $0.0041 | 3 tasks × (0.25 vCPU + 0.5 GB) × 730 h = 3 × $0.0114 × 730 = **$25** | 12 dialers + 2 others × (0.5 vCPU + 1 GB) = 14 × $0.0227 × 730 = **$232** |
| RDS Postgres, multi-AZ (2× instance) | m7g.large $0.19/h; r7g.xlarge $0.50/h; gp3 $0.131/GB-mo | 2 × 0.19 × 730 + 2 × 50 GB × 0.131 = **$290** | 2 × 0.50 × 730 + 2 × 500 GB × 0.131 = **$861** |
| Shared limiter (Redis, primary + replica) | r7g.large $0.25/h | — | 2 × 0.25 × 730 = **$365** |
| NAT gateway (1 per AZ × 2) | $0.056/h + $0.056/GB | 2 × 0.056 × 730 + ~5 GB = **$82** | ~ **$85** |
| SQS | $0.40 per M requests (first 1M free) | ~5 req/dial × 12.6k × 30 ≈ 1.9M, plus idle long-polls ≈ 5M → **$2** | 5 × 5 lakh × 30 = 75M, plus polls → **$32** |
| CloudWatch Logs + metrics + alarms | ingest ~$0.67/GB; $0.30/custom metric; $0.10/alarm | ~0.5 KB/dial × 12.6k × 30 ≈ 0.2 GB, plus 6 metrics + 6 alarms → **$3** (Container Insights adds ~$10) | 7.5 GB ingest + per-lender metrics → **~$60** |
| KMS | $1/key-mo + $0.03/10k req | 3 keys → **$3** | 3 + 50 per-lender keys → **$55** |
| Secrets Manager | $0.40/secret-mo | 2 → **$1** | ~55 (per-lender vendor creds) → **$22** |
| ECR, backups, DR copy | — | **~$5** | **~$40** |
| **Total** | | **≈ $420/mo ≈ ₹37,000** | **≈ $1,750/mo ≈ ₹1.54 lakh** |

\*Today's volume: ~1,010–1,150 dials/h (C4 measured vs estimated ceiling at 40 channels) × 11 h ≈ 11–12.6k/day at most; costs use the upper figure.

**Reading.**
- Today, **RDS multi-AZ (~70 %) and NAT (~20 %) dominate**. The pacer tasks themselves are ~6 %.
- At 5 lakh/day the AWS cost is **≈ $0.00012 per dial (≈ ₹0.01)**. AWS is not the cost problem; trunk minutes are.
- The biggest lever on the 24-Nov bill was **log retention**, which is fixed.
- Cheap savings, if needed: scale dialers to 0 outside 08:00–19:00 (−55 % Fargate), and VPC endpoints vs NAT (break-even at ~5 endpoints).

## D. Way forward: 50 lenders, ~5 lakh dials/day, many pods, several vendors

**Demand.** 5 lakh dials in an 11 h window is 45k/h, about **760 starts/min**. By Little's law at the measured ~142 s holding time (C4), that's **~1,800 concurrent channels**. One trunk is 40 channels and 30 starts/min, so we need **≈ 45 trunks by channels** (≈ 26 by start rate). The constraint is commercial (trunks and vendors), not compute.

**What breaks first, in priority order:**
1. **The shared budget's home.** D5 keeps the trunk budget in Postgres, one poller per pod. At ~45 trunks × several pods that becomes the hottest query in the system. *Move the per-trunk semaphore and token bucket to Redis before multi-trunk scale-out.*
2. **The single Postgres hot rows.** Claim/lease UPDATEs at ~760/min plus attempts writes are fine for one instance, but `fetch_due` scans across 50 lenders need partitioning by lender and a `(lender_id, status, next_attempt_at)` index.
3. **One queue for all lenders.** One lender's 2 lakh backlog starves the others (head-of-line). *Needs per-lender queues or fair scheduling.*
4. **Compliance rules hard-coded.** The window, attempt cap and holidays differ by lender and by borrower state, and there's DND/consent. They must be data, checked at dial time.
5. **Single vendor.** One vendor outage is a total outage, and a single 429 policy doesn't fit several vendors.
6. **Observability.** Log-filter metrics don't scale to 50 tenants. Use EMF metrics with `lender_id` and `trunk_id` dimensions.

**Target pacer design.**
- **State machine in the DB, queue as a hint:** `pending → queued → in_progress → done`. Each transition is a conditional UPDATE with a lease (Lane A's design), so a duplicate or redelivered message is a no-op.
- **Shared limiter per trunk:** a distributed semaphore (channels) and a token bucket (starts/min, with skew headroom) per `trunk_id`. It sits in Redis, or in Postgres advisory locks at small scale, and is acquired *after* the claim and *before* the dial. The budget lives in config per vendor contract, never in pod env.
- **Compliance gate at dial time** (Lane A's `may_start_call`) as a per-lender policy object: window, cap, holidays, DND, last-start buffer. Every refusal is logged as a metric.
- **Multi-tenancy and fairness:** each lender gets a weighted share of trunk tokens (contracted minimum plus burst). The scheduler dequeues by deficit-round-robin across lenders, so no lender can starve another. Per-lender pause is a kill switch.
- **Multi-vendor:** a vendor adapter interface (the `telephony.py` shape), with routing by trunk health, cost and connect rate, and per-vendor 429 semantics.

**Target AWS architecture (all in India).**
- ap-south-1, 3 AZs: ECS Fargate dialers in private subnets, sized by trunk count. Scaling is on *backlog per available trunk token*, never CPU.
- One scheduler, using leader election through a DB lease (so a second one is harmless).
- RDS Postgres multi-AZ, later Aurora, partitioned by lender. ElastiCache Redis (multi-AZ) for the limiter. SQS per lender tier with DLQs.
- **DR in ap-south-2:** cross-region backups now (done). Pilot-light later: an Aurora Global secondary, with the ECS service at 0 tasks. RPO ≤ 5 min, RTO ≤ 1 h. Both regions are in India, so DR does not breach residency.
- **Per-lender isolation:** `lender_id` on every row with Postgres row-level security for all lenders; a dedicated schema or database and **a KMS key per lender only where the contract requires it** (crypto-shred on offboarding; 50 keys are cheap, but the IAM and Terraform overhead isn't free), IAM conditions on a `lender_id` tag, a log group per lender with its own key and retention, and masked exports only.

**The 2× throughput ask.**
- The binding constraint is **licensed channels × connect profile**, then vendor starts/min. Pods and CPU don't matter.
- Doubling means: **2× trunks/channels** (or a second vendor), which is a commercial decision with a lead time.
- Shorter holding time on non-productive calls (faster no-answer/busy detection) raises starts/min per channel without new trunks.
- Better list hygiene (right-party contact) raises *useful* dials, which is the metric that matters.
- All of this only works with the shared limiter in place first.

**Next 2 weeks vs next quarter.**
- *2 weeks:*
  - Merge both lanes and run the campaign at the fixed 2×20 split.
  - Rotate the vendor key, apply Terraform in ap-south-1, migrate data out of us-east-1, and delete it there with evidence for Security.
  - Turn on the alarms (now fed by stdout logs); Lane A adds the `vendor 429` log line.
  - **CDR reconciliation job:** every 5 min, compare pacer state with the vendor's CDR ledger, which is what the lender audits (duplicates, attempts without a CDR, calls with no attempt row). It would have caught 24-Nov the same morning from ground truth rather than our own counters.
  - Fix the daily attempt reset (attempts never reset today, so "locked out for today" is permanent) and append-mode file logs (Lane A).
  - Game-day a scale-in and a deploy mid-campaign and confirm no calls are cut.
  - First CI run: triage checkov/hadolint findings and record fixed vs accepted, then pin action SHAs and the base-image digest.
  - Agree the compliance questions below.
- *Quarter:*
  - The shared limiter and backlog-based scaling.
  - Per-lender policy, schema and KMS isolation, and fair scheduling.
  - A second vendor and the adapter.
  - EMF metrics and SLOs (dials/min vs entitlement, 0 out-of-window, 0 PII).
  - Aurora, partitioning and the ap-south-2 pilot light.
  - Onboard lenders in waves of 5.

**Open questions for compliance and the lender (who must confirm):**
1. Is a call that **starts 18:58 and ends 19:04** a breach? Lane A currently refuses to *start* any call after 18:50 (window end minus the 600 s max call). That's conservative, and it costs ~10 min of dialing a day. *Lender compliance desk.*
2. Does the 3-attempts/day cap count **placed** calls only (Lane A's interpretation: 429s and never-placed calls don't count)? *Lender.*
3. "Within minutes" re-contact after a PTP: what is the minimum gap after a PTP or a refusal, and does it span days? *Lender and compliance.*
4. Is the window evaluated in IST or the **borrower's local time**? Are Sundays and holidays excluded? *Compliance.*
5. Log retention: is 30 days of masked operational logs acceptable, with call attempts kept in RDS for N years? What is N? *DPO.*
6. Can the lender receive any log export, or only a CDR report we generate? *DPO.*
7. Does DR in ap-south-2 satisfy each lender's outsourcing contract, and do any contracts require a dedicated account? *Lender infosec.*
8. Can the vendor report call outcomes **asynchronously (webhook)**, and does a pacer restart drop the live SIP leg? If the call outlives the pacer, the 600 s vs 120 s shutdown gap disappears. *Vendor.*
9. Can the vendor give a separate **INVITE setup timeout** (e.g. 60 s for calls that never ring)? Hangs hold a channel for 600 s today: 0.02 × 600 s = 12 s of the ~142 s mean holding time, ~8 % of channel time. *Vendor.*

## Assumptions (all of Lane B's, in one place)

1. The VPC has private subnets in ≥ 2 AZs with NAT or VPC endpoints for ECR, Logs, SQS, Secrets Manager and KMS. Terraform does not create the VPC.
2. One trunk: 40 channels and 30 starts/min, from `telephony.py` and the brief. Lane A's 28/min (2 of headroom) is the budget we split.
3. The trunk budget (40 channels, 28 starts/min) is enforced trunk-wide through the store (Lane A D5), so each dialer gets the full figure. This replaced the earlier static 20/14 split, whose weakness was half capacity when one dialer was down.
4. The longest call is 600 s (`dial_timeout_s`), so the SQS visibility is 900 s and the in-call lease is 900 s (Lane A: 600 s + 300 s teardown margin, raised from 720 s in #11).
5. Task scale-in protection blocks scale-in and deployment replacement but not infrastructure failures, which lease expiry covers.
6. The health thresholds (30 s, 15 min, 10 min) are tuned to the 600 s call cap, so a busy trunk is never "unhealthy".
7. 30-day log retention is enough because call attempts in RDS are the audit record (DPO to confirm).
8. Cost rates are assumed ap-south-1 list prices (not verified online today), ₹88/$, and 730 h/month.
9. In this repo the queue is in-process, so the separate scheduler service is the production shape (SQS). Locally, one process still runs both.
10. The simulator runs on wall-clock time and is noisy (the README says ±10 %, and our seed-7 baseline differed from the brief's figures), so every claim uses 2 seeds.
11. The old vendor key and DB password are treated as compromised. They are referenced in this repo only as "the baseline values".
