# VOIZ Campaign Pacer: INC-2411 fix

[![CI](https://github.com/Tanish12-codes/PREDIXION/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Tanish12-codes/PREDIXION/actions/workflows/ci.yml)

**Problem.** The pacer decides who an AI voice agent calls, when, and how fast. On 24-Nov-2026 it called borrowers twice, called after 19:00, collapsed in throughput, and leaked borrower PII into logs.

**Fix.** Atomic claims with leases and fencing tokens, a compliance check at dial time, a trunk-wide channel and start budget shared by all pods, masked logs, and hardened AWS infrastructure (ap-south-1, private RDS, Secrets Manager, safe shutdown, alarms). Every root cause has a regression test that fails on the original code.

## Results

| Metric | Before | After | Source |
|---|---:|---:|---|
| Duplicate calls (< 10 min apart) | 128 | 0 | `results/before_seed7.json`, `results/after_seed7.json` |
| Calls after 19:00 | 22 (latest 19:57)¹ | 0 (latest 18:49) | `REPORT.md` §1 (R4); `results/after_seed7.json` |
| Peak concurrent calls, 3 pods on a 40-channel trunk | 84 | 40 | `results/pods3_per-process_seed7.json`, `results/pods3_shared_seed7.json` |
| Vendor 429s | 576 | 11 | `results/before_seed7.json`, `results/after_seed7.json` |
| Attempts used without a ring | 198 | 0 | `results/before_seed7.json`, `results/after_seed7.json` |

Simulated calling day, 8,000 synthetic borrowers, seed 7. More seeds and scenarios: `REPORT.md` §3.
¹ From the first baseline run. In the saved `before_*.json` reruns the slot leak stopped dialing before 19:00, so they show 0; see `REPORT.md` §1.

![VOIZ Pacer solution architecture](docs/architecture.png)

## Run

Python 3.11+.

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: py -3.11 -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest -q                               # 65 tests
python -m sim.run_campaign                        # one simulated day (~40 s); the compliance block should be all 0
```

`make test | sim | compare | lint` wraps these (on Windows: `python tasks.py <target>`). More commands, setup notes and a file map: [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

## Known limitations & next steps

- **Nothing is deployed.** The infrastructure is checked as code in CI, not applied; no AWS account was used.
- **SQLite locally, RDS in production.** The RDS/SQS adapters aren't written, so `pacer/main.py` only allows a single process (`REPORT.md` §6).
- **Next at scale:** move the trunk budget to Redis, isolate each lender, add a second vendor (`REPORT.md` §5).
- **Needs compliance sign-off:** no call starts after 18:50, and only placed calls count as attempts.
- **The company must rotate the leaked credentials.** They stay in baseline commit `d14300a` as evidence (`docs/RESTART_RUNBOOK.md`).
- **8 checkov findings deferred or accepted with reasons** (`docs/SECURITY_AUDIT.md`). Costs use assumed list prices.
- **Simulator totals vary between runs** (real-time clock), so every claim uses at least 2 seeds.

## More

- [`REPORT.md`](REPORT.md): RCA, decisions, before/after, infrastructure, way forward (6 pages).
- [`docs/LANE_A_RCA.md`](docs/LANE_A_RCA.md), [`docs/LANE_B_INFRA.md`](docs/LANE_B_INFRA.md): full code and infrastructure detail.
- [`docs/RESTART_RUNBOOK.md`](docs/RESTART_RUNBOOK.md): safe restart plan. [`docs/SECURITY_AUDIT.md`](docs/SECURITY_AUDIT.md): security review and checkov triage.
- [`DECISIONS.md`](DECISIONS.md): the three hardest decisions: chosen, rejected, why.
- [`AI_LOG.md`](AI_LOG.md): how AI was used, and the 14 errors it made that were caught.

`pacer/telephony.py` and `sim/report.py` are byte-identical to the original (`git diff d14300a -- pacer/telephony.py sim/report.py` is empty). All borrower data is synthetic; no real credentials are in the repo.

**How it was built.** One engineer ran two parallel Claude Code sessions (lanes) on one repo, split by file ownership. Every change went through a pull request, gated by CI from #12 on. There was no second reviewer: the author reviewed and merged their own PRs, so CI and the regression tests are the independent check.
