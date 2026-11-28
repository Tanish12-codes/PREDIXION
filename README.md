# VOIZ Campaign Pacer — debugging assessment

The pacer decides **who gets called, when, and how fast** in an outbound
collections campaign run by an AI voice agent. It sits between the borrower book
(database) and the telephony vendor (SIP trunk).

```
 borrowers DB ──► Scheduler (x2 replicas) ──► in-memory queue ──► Dispatcher workers (x40) ──► Telephony vendor
                     every 60s, batch 200                         1 slot = 1 SIP channel          max 30 starts / 60s
```

In production the in-memory queue is **SQS**, the SQLite store is **RDS Postgres**, and
each pacer runs as an **ECS Fargate task** (see `infra/`). Some incident symptoms come
from the code, some from the infrastructure, and some from both together.

Read `INCIDENT.md` first.

## Layout

| Path | What it is | Can you change it? |
|---|---|---|
| `pacer/` | The service | Yes |
| `pacer/telephony.py` | Mock vendor. Behaves like the real vendor's API docs | **No** |
| `sim/run_campaign.py` | Replays one calling day (07:55 to 20:00 IST) in about 40 seconds | Yes, but only to add flags or instrumentation |
| `sim/report.py` | The measurement harness. Reads vendor CDRs and the DB | **No** |
| `tests/` | Existing unit tests (they all pass) | Yes. Add your own |
| `pacer/main.py` | Container entrypoint | Yes |
| `infra/main.tf` | Production AWS infrastructure (ECS Fargate, SQS, RDS, IAM, CloudWatch) as deployed on 24-Nov | Yes |
| `Dockerfile`, `.env` | Container build and local settings as committed | Yes |

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt     # pytest only; the service uses the standard library
python -m pytest -q
python -m sim.run_campaign                     # default production-like day
python -m sim.run_campaign --help              # scenario knobs (replicas, hang-rate, seed, concurrency)
python -m sim.run_campaign --json out/before.json
```

Logs go to `logs/pacer.log`. Python 3.11 or newer.

The simulation runs on a real-time clock, so numbers move about ±10% between
runs. Compare runs on the same machine, and use several seeds before you claim
a fix works.

## Infrastructure

You do **not** need an AWS account, and you should not deploy anything. Review and fix
the Terraform and Dockerfile as code. You may use any static tools (for example
`terraform fmt` and `terraform validate`, `checkov`, `tfsec`, `hadolint`, `docker build`)
or LocalStack if you have them. Treat their findings as input to your judgement, not as
the answer.
