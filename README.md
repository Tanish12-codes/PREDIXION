# VOIZ Campaign Pacer: INC-2411 fix

The pacer decides **who gets called, when, and how fast** in an outbound collections campaign run by an AI voice agent. On 24-Nov-2026 it called borrowers twice, called after 19:00, collapsed in throughput and leaked borrower PII into logs. This repo contains the root-cause analysis, the code and infrastructure fixes, and the regression tests.

**Start with [`REPORT.md`](REPORT.md)** (RCA, decisions, before/after, infra, way forward). Full detail: [`docs/LANE_A_RCA.md`](docs/LANE_A_RCA.md) (code) and [`docs/LANE_B_INFRA.md`](docs/LANE_B_INFRA.md) (infra). How AI was used: [`AI_LOG.md`](AI_LOG.md).

```
 borrowers DB ──► Scheduler ──claim/lease──► dial queue ──► Dispatcher workers ──rate gate──► Telephony vendor
 (RDS Postgres)   (1 replica in prod)        (SQS)          (1 slot = 1 SIP channel)            30 starts / 60 s, 40 channels
```

![VOIZ Pacer solution architecture](docs/architecture.png)

Full-resolution vector version: [`docs/architecture.svg`](docs/architecture.svg).

## Approach

1. **Reproduce:** run the simulator on the 24-Nov code and record the baseline (`results/before_*.json`).
2. **Prove each cause:** a log line, a report metric, and a regression test that **fails on the original code** (commit `0a7a2cb`, all 8 red).
3. **Fix with multi-pod safety:** every borrower state change is an atomic compare-and-set with a lease, so duplicate deliveries, extra replicas and killed tasks cannot cause a second call or strand a borrower.
4. **Verify:** before/after on 2 seeds and 3 non-default scenarios, plus a concurrency sweep (`results/`, `python -m sim.compare`).
5. **Infra as code:** Terraform, Dockerfile and entrypoint reviewed and fixed for security, data residency (ap-south-1), secrets, IAM, logging, safe shutdown, scaling and alarms. Nothing is deployed.

## Setup

Requires **Python 3.11+**.

**Linux / macOS / WSL**
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell)**
```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`requirements.txt` has `pytest` and `tzdata`. The service itself uses only the standard library. `tzdata` is needed where the OS has no IANA time-zone database (Windows, slim containers); without it `ZoneInfo("Asia/Kolkata")` fails.

## Run

```bash
python -m pytest -q                                   # all tests, including INC-2411 regressions
python -m sim.run_campaign                            # one simulated calling day (~40 s), prints the health report
python -m sim.run_campaign --seed 42 --replicas 3     # non-default scenario
python -m sim.run_campaign --hang-rate 0.05 --json out.json
python -m sim.run_campaign --dialers 3 --budget per-process   # 3 pods, 24-Nov style: peak 84 calls on a 40-channel trunk
python -m sim.run_campaign --dialers 3                         # 3 pods, shared trunk budget: peak 40
python -m sim.run_campaign --remediation affected.csv  # list of harmed borrowers for the lender (masked)
python -m sim.compare                                 # before/after tables from results/*.json
```

The compliance block of the report should show **0** for duplicates, dials after PTP, over-cap, out-of-window, burned attempts and PII log lines. The simulator runs on a real-time clock, so totals move a little between runs.

**Infrastructure (static checks only, no AWS account needed).** CI (`.github/workflows/ci.yml`) runs all of these on every PR, together with pytest, the frozen-file check and gitleaks. To run them locally:
```bash
cd infra && terraform init -backend=false && terraform validate
checkov -d infra          # or: tfsec infra
hadolint Dockerfile
docker build -t voiz-pacer .
```

## What changed

| Area | Files | Summary |
|---|---|---|
| Code root causes | `pacer/dispatcher.py`, `store.py`, `scheduler.py`, `compliance.py`, `slots.py`, `retry.py`, `ratelimit.py`, `logging_utils.py`, `config.py` | Slot leak on vendor hang, duplicate/stale dials, 19:00 window, attempts on 429, PII in logs, vendor pacing, **trunk-wide channel + start budget shared by all pods** |
| Operations | `pacer/remediation.py`, `docs/RESTART_RUNBOOK.md`, `tests/test_no_secrets.py` | Affected-borrower list for the lender, ops pause switch (one DB flag, live calls finish), safe-restart runbook with go/no-go checks, credential guard |
| Shutdown and health | `pacer/main.py`, `pacer/shutdown.py`, `pacer/health.py` | SIGTERM drain, ECS task protection, a health check that measures real progress |
| Infrastructure | `infra/*.tf`, `Dockerfile`, `.dockerignore`, `.env.example` | Private encrypted RDS, Secrets Manager, least-privilege IAM, ap-south-1, SQS visibility + DLQ, no CPU autoscaling, alarms, log retention |
| Tests | `tests/test_regressions.py`, `tests/test_shutdown.py`, `tests/test_health.py` | Fail on the 24-Nov code, pass now |

`pacer/telephony.py` (vendor) and `sim/report.py` (measurement harness) are **unchanged**: `git diff d14300a -- pacer/telephony.py sim/report.py` is empty.

## Layout

| Path | What it is |
|---|---|
| `pacer/` | The service |
| `sim/run_campaign.py` | Replays one calling day (07:55-20:00 IST) |
| `sim/report.py` | Measurement harness: reads vendor CDRs and the DB (unchanged) |
| `sim/compare.py` | Builds the before/after tables from `results/` |
| `tests/` | Original tests + regression, shutdown and health tests |
| `infra/` | Terraform for ECS Fargate, SQS, RDS, IAM, KMS, CloudWatch |
| `results/` | Simulator JSON, before (`d14300a`) and after |
| `docs/` | Detailed write-ups per area |

All borrower data is synthetic. No real credentials are in this repo; `.env` is git-ignored and `.env.example` holds placeholders only.

## How it was built

Built by one engineer running two parallel Claude Code sessions (lanes) on one repo: Lane A (code root causes, Parts A/B) and Lane B (infrastructure and way forward, Parts C/D), split by file ownership with one interface contract. Every change went through a reviewed pull request and, from #12 on, CI. See the commit history and [`AI_LOG.md`](AI_LOG.md).
