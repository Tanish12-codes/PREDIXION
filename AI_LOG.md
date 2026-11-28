# AI Log: Pacer Incident Remediation

Nov 28, 2026 · <!-- AUTHOR: fill in -->

Two coding agents on one repository, one human lead, and a verification ladder that caught 14 AI errors before the final version.

## Contributors

| Name | Role |
|---|---|
| <!-- NAME: fill in --> | <!-- ROLE: fill in (e.g. lead; ran Lane A and Lane B Claude Code sessions) --> |
| <!-- NAME: fill in, or delete this row --> | <!-- ROLE: fill in --> |

AI agents: two Claude Code sessions (Claude Opus 5.5), Lane A and Lane B, described below.

## How the work was run

The lead split the work by file ownership and fixed one interface contract before either agent wrote code. Each lane kept to its own files, and every change landed through a pull request.

```
                         Human lead
            splits by file ownership, merges every PR
                              │
   Interface contract fixed before any code: dispatcher.in_flight, drain(), accepting
                              │
         ┌────────────────────┴────────────────────┐
 Lane A · Claude Code (Opus 5.5)          Lane B · Claude Code (Opus 5.5)
 Owns pacer/ logic and its tests          Owns infra/, Dockerfile, main.py
 Diagnosis, regression tests,             Shutdown, health, alarms,
 fixes, simulator                         scaling, CI
 Checked by: measurement,                 Checked by: cross-read,
 red-first tests, audit                   re-measure, CI
         └────────────────────┬────────────────────┘
               Pull request, reviewed by the lead
     trial-merge, the combined suite, CI on every PR from #12
          cross-lane fixes made by the lead, never by a lane
                              │
                    main · 65 tests green
```

Each agent received the full brief, its own scope, the hard rules and the other lane's ownership before writing anything. The few cross-lane integration fixes, such as the `ecs.tf` budget and making the health check aware of the shared budget, were made by the lead through PRs. Before each merge the lead ran one lane's tests on top of the other's.

## The verification ladder

Every AI claim had to survive a check the AI could not produce itself. The rungs run cheapest first. The last two arrived late in the day: CI from PR #12 and the audit at 12:35. That is why two errors (A3, A4) reached `main` before being caught and fixed.

1. **Did the edit survive?** File size and a re-read of the diff after any scripted edit, before any push. Caught a wiped RCA document (A4) and a Terraform commit referencing a variable the same commit deleted (B1).
2. **Did anything leak?** A grep for credential strings and phone-number patterns before every push. Caught the old DB password quoted in an `rds.tf` comment (B2). Now automated: `tests/test_no_secrets.py`.
3. **Is the test real?** Regression tests were committed *failing on the original code* (`0a7a2cb`, 8/8 red; `1118fc0`, 5/5 red), and new tests were mutation-checked: remove `stop.set()`, confirm the drain test fails.
4. **Did the suite actually pass?** Gate on pytest's exit code. `pytest | tail -1 && git commit` reports success on a red suite, and it let one failing commit and one 1-in-20 failure through (A3).
5. **Does the other lane agree?** Read the other lane's source before trusting an assumption about it, then trial-merge and run the combined suite. Caught a channel split that ignored the per-process start gate (B3).
6. **Does the measurement agree?** All results come from the vendor-side CDR ledger (`sim/report.py`), on at least two seeds and non-default scenarios. When a measurement disagreed with the AI, the measurement won. This rung caught five claims (A1, A2, A5, A7, B5). A7 was caught by the *other* lane's measurement.
7. **Does a machine agree?** GitHub Actions on every PR: pytest, `terraform fmt`/`validate`, checkov, hadolint, gitleaks. Its first run found a Terraform escape that no human or AI review had seen (B6).
8. **Is it right, or only green?** A second-pass audit over code that already passed everything above. It found five real bugs (A6).

Rungs 1-5 are human habits. Rungs 6-8 are machines, and they caught the errors that looked most convincing.

## Tooling and guardrails

Two Claude Code sessions on Claude Opus 5.5, one per lane, plus the Claude desktop app for review and drafting.

| Tool | Owner | Used for |
|---|---|---|
| Claude Code (Opus 5.5), session 1 | Lane A, and the lead | Diagnosis, regression tests, code fixes, simulator experiments, PR review and merge, REPORT and README drafting |
| Claude Code (Opus 5.5), session 2 | Lane B | Terraform, Dockerfile, SIGTERM drain, health check, alarms, scaling sweep, cost model, way forward |
| Python 3.11, pytest, `tzdata` | Both | The default Python was 3.8, and Windows had no tz database |
| GitHub Actions CI | Added by Lane B | pytest, `terraform fmt`/`validate`, checkov, hadolint, gitleaks on every PR |

Three hard rules went into every agent's context before it wrote a line: frozen files stay byte-identical, no secrets in any prompt, standard library only. No credentials, real borrower data or secrets reached a prompt, and prompts were kept out of the repo (`.gitignore`).

**The gap that mattered.** Terraform, checkov and hadolint were not installed on either machine. Until CI existed the infrastructure was reviewed only by hand, which is why an invalid HCL escape survived both an AI review and a human one. CI's first run found it. Final state: checkov 164 passed, with each of the 8 findings dispositioned in `docs/SECURITY_AUDIT.md`; hadolint clean.

## The five prompts that did the work

Each one forces the model to produce something checkable rather than something plausible.

1. **Diagnosis, Lane A.** "Read INCIDENT.md, README and every file in `pacer/`, `sim/`, `tests/`, `infra/`. Separate symptoms from causes. For each symptom give a hypothesis with file:line and the evidence that would prove it, and list which incident claims look wrong."
   - Demanding `file:line` plus falsifying evidence turns a guess into something a human can check in seconds. Asking which incident claims look wrong stops the model from inheriting the reporter's framing.
2. **Tests first, Lane A.** "Write regression tests that drive the real Dispatcher, Scheduler and Store with a frozen clock and a scripted vendor. Each must fail on the current code for the reason in INCIDENT.md. Commit them before any fix."
   - "Drive the real objects" rules out a test that passes against a mock. "Commit before any fix" makes the red state a durable artifact, not a claim.
3. **Refuse to tune, Lane A.** "Vendor 429s are still 241 after the rate gate. Don't tune the number. Find out when they happen and why."
   - The model's instinct was to adjust a constant. Forbidding that produced the real cause: a clock-skew offset against the vendor's window.
4. **Non-vacuous tests, Lane B.** "Verify the drain test isn't vacuous: remove `stop.set()` and show the test fails."
   - A mutation check. A passing test proves nothing until you have seen it fail for the right reason.
5. **Prove the contract, Lane B.** "Trial-merge with Lane A's branch and run the suite before claiming the shutdown code fits their dispatcher contract."
   - Converts a cross-lane assumption into a green suite. This is the prompt that would have caught B3 one step earlier.

## Defect ledger: 14 AI errors, and what caught each one

"Caught by" groups each entry into one gate (Human review, Tests, CI, Measurement, Audit), based only on this log and the commit history. None of these was caught by reading the output and finding it unconvincing. Every one was caught by a measurement, a test, a grep, a cross-read or CI.

| # | What the AI produced | What was actually true | How it was caught | Caught by | Fix |
|---|---|---|---|---|---|
| A1 | A start gate, then a cooldown, to stop vendor 429s | The gate left 241 429s; the cooldown made it 279. Windows' 15.6 ms timer is 18.75 sim-seconds, so our 60 s window and the vendor's were offset by a tick | Re-measurement, then probing 30 vendor starts at the same instant | Measurement | Explicit skew margin, as production needs for clock skew: 241 → ~10-80/day, then 1-4/day after A7 |
| A2 | Little's law says the 40 channels bind; written into Lane B's brief | 63 and 120 channels gave no gain. The model was wrong and had already propagated | Concurrency sweep; Lane B re-measured independently | Measurement | Brief corrected; sweep rerun on main |
| A3 | A green commit gate, and a "flaky" 1-in-20 test | `pytest \| tail -1 && git commit` passes on a red suite. The flake was a real bug: a worker blocked in the rate gate still dialed after SIGTERM | Investigating the flake instead of re-running it | Tests | Gates now use pytest's exit code; fix plus a regression test proven red (#4) |
| A4 | A Python script to edit the RCA in place | It opened the file for writing, crashed on a cp1252 encoding error, and committed an empty file (`30214ea`) | File-size check after the scripted edit | Human review | Restored in `66834d7` |
| A5 | A shared trunk channel budget, correct and fully green | Held the 40-channel cap with 0 429s, but cut 3-pod throughput to 2,300-3,500 dials/day. 120 idle workers polled an unindexed `COUNT(*)` 67k times | Throughput measurement; all tests still passed | Measurement | Partial index, one poller per pod (#6) |
| A6 | Fixes that passed every existing test | Five real bugs remained: no fencing token, so a pod frozen past its lease could mark the new owner's live call done; phone numbers leaking through exception tracebacks; no `vendor 429` log line, so the 429-storm alarm could never fire; "3 attempts per day" built as "3 attempts ever", dropping unreachable borrowers permanently; claiming during the 18:50-19:00 no-start window | A deliberate second-pass audit, each bug proven by a test red on main (`1118fc0`) | Audit | Five fixes in #7. One suspect, timestamp ordering, was disproved and dropped |
| A7 | The start token taken before the attempt-row DB write | An await between the token and the vendor's timestamp widened the window offset past the 20 s skew margin. Bursty minutes still drew 36-121 429s on an untuned seed | Lane B's untuned-scenario run (seed 99: 121 429s), then a clean 3 × 3 A/B on the same machine | Measurement | Token taken right before the dial: 429s 36-81 → 1-4, dials +2.5% (#20) |
| B1 | A region commit | It left ECS on `var.public_subnet_ids`, which the same commit deleted | Re-reading `main.tf` before moving on | Human review | Amended before push |
| B2 | An explanatory comment in `rds.tf` | It quoted the old DB password literally | Grepping for credential strings | Human review | Amended before push |
| B3 | A 20/20 split of the 40 channels across dialers | It forgot the 30 starts/min, so Lane A's per-process gate gave 2 × 28 = 56/min | Reading Lane A's `config.py` | Human review | `53f2a6d`, later superseded by the shared trunk budget (#6) |
| B4 | A health check on backlog and dial activity | It would mark the scheduler-only task (0 channels, permanent backlog, never dials) unhealthy every 10 min, and ECS would restart it forever | Self-review against the task topology | TBD (author to confirm) | Fixed with a test in `21ecb81` |
| B5 | A doc claiming 429s "creep up" at 120 channels | Noise | Re-measuring on main | Measurement | Corrected in `0a856d7` |
| B6 | Terraform image-tag validation using `"\."` in an HCL string | An invalid escape. `terraform init`/`validate` failed, so the config could never have applied. No local terraform binary; no review, human or AI, spotted it | CI, on its first run (#12) | CI | Fixed in #16 |
| Both | Hand edits in #6, #11 and #12 | Broke HCL `=` alignment; `terraform fmt -check` failed | CI | CI | Fixed in #16 from CI's exact diff |

The last two rows are the argument for the whole pipeline. B6 was invisible to every reviewer and would have shipped a configuration that could not apply. The drift is harmless on its own, but it shows that "reviewed by hand" and "machine-checked" are not the same claim.

## Gate effectiveness

Measurement was the highest-yield gate, at five catches. CI was the highest-leverage one: it caught the only error that had already survived both a human and an AI review.

| Gate | Caught | Cost | When it was available |
|---|---|---|---|
| Measurement against the CDR ledger, ≥ 2 seeds and untuned scenarios | A1, A2, A5, A7, B5 | Minutes per run | From the baseline |
| Second-pass audit with red-first tests | A6 (5 bugs) | ~25 minutes | Only because time was reserved for it |
| CI pipeline | B6, formatting drift | One-time setup, then free | Late, from #12 |
| Human re-read of the diff before push | B1, B4 | Seconds | Always |
| Targeted grep, and file size after a write | A4, B2 | Seconds | Always |
| Reading the other lane's source | B3 | Minutes | Always |
| Exit-code test gate, and investigating the flake | A3 | Seconds, once fixed | Only after A3 exposed the piped gate |

Three things follow from the table.

**Tests confirm the failures you already know about.** A5 and A6 both passed a full green suite. Green means the listed bugs are fixed, not that the code is correct.

**An AI claim is most dangerous when it is cheap to believe.** A2 was a textbook Little's-law argument, and it was wrong and had already been written into the other lane's brief. Cross-lane claims need their evidence attached, or a mark saying they are unverified.

**The gates that arrived late paid for themselves immediately.** CI found a real bug on its first run, after roughly two hours in which the infrastructure was unverifiable by construction.

## Timeline by phase

About two and a half hours, read forward. Times come from the git history.

| Phase | Window | Both lanes | Checks that fired |
|---|---|---|---|
| Plan and baseline | 11:00-11:26 | Split by file ownership; interface contract fixed (`dispatcher.in_flight`, `drain()`, `accepting`); untouched code pushed with `.env` excluded and LF endings | Baseline on seed 7 recorded first: 1,328-1,848 dials, 40 stuck, 115-124 duplicates. 8 regression tests committed 8/8 red (`0a7a2cb`) |
| First fixes | 11:26-11:41 | A: claim/lease, try/finally, dial-time gate, count on placement, PII masking, rate gate. B: `main.tf` split into 10 files, SIGTERM drain, health check, 120 s stop, no CPU autoscaling, alarms | A1, A2, A4 found while verifying. B1, B2 caught before push; B3 caught by reading Lane A's config |
| Write-up and first merges | 11:42-11:54 | B wrote Parts C/D and trial-merged with Lane A; lead checked file scope, ran combined tests, condensed the REPORT | B4 caught on self-review. Lead found the deploy-overlap gap. Merged #1, #3, #2 |
| Shutdown race | 11:58 | A investigated the 1-in-20 failure instead of re-running it | A3: a real dispatcher bug, fixed in #4 with a test proven red |
| Re-measure on main | 12:03-12:12 | B re-ran the sweep after the merges | B5 corrected; guards removed (#5) |
| Trunk-wide budget | 12:15-12:32 | Channel and start budget shared by all pods; `--dialers N` | A5 found by measurement; verified on 2 seeds. #6: 3 pods peak 84 → 40 calls |
| Audit | 12:35-12:40 | A second pass over all code, with probes for suspected bugs | A6: 5 bugs confirmed by tests red on `1118fc0` (#7). Timestamp ordering suspected, disproved, dropped |
| Ops hardening | 12:42-13:00 | Logs to stdout (CloudWatch had seen nothing), CI, TLS-only SQS and RDS, state backend, security audit | Lead trial-merged on main: 52 pass (#12) |
| Company follow-ups | 13:00-13:08 | Credential guard, affected-borrower list, ops pause switch, safe-restart runbook, append-mode logs, lease margin 300 s | Guard verified on the 24-Nov tree. 614 affected borrowers on that code, 0 after. History deliberately not rewritten, since the values had already shipped and only rotation helps. REPORT measured at exactly 6 A4 pages (#11) |
| First CI run | 13:10-13:12 | Lead read the CI failures and the checkov results | B6 plus the formatting drift fixed in #16. Checkov 164 passed, 8 to triage; hadolint clean |
| Final integration | 13:15-13:40 | B: one-setting requirement changes, a startup guard against unsafe topologies, untuned scenarios (#18). A: start token moved to the dial (#20). Lead: final AI log, checkov triage, consistency pass (#19) | A7 caught by Lane B's untuned seed; the A/B was itself rerun after the first one was contaminated by a branch switch mid-run. Each checkov finding dispositioned in `docs/SECURITY_AUDIT.md` |

## Evidence index

Every number below is reproducible from the repository.

| Item | Count | Where |
|---|---|---|
| Reviewed and merged pull requests | 16 during the build (#1-#12, #16, #18-#20); later CI and documentation PRs from #21 on | PR history, with CI on every PR from #12 |
| Tests | 65 | 28 Lane A (regression, audit, multi-pod, pause, remediation, credential guard), 31 Lane B (shutdown, health, stdout logging, requirement changes), 6 original |
| Tests committed red before their fix | 13 | `0a7a2cb` (8/8), `1118fc0` (5/5) |
| Simulator scenarios, before and after | 5 | `results/` |
| Concurrency sweeps | 1 per lane (Lane A: 1 seed; Lane B: 2 seeds) | `results/`, RCA, `docs/LANE_B_INFRA.md` |
| Multi-pod experiments | 1, on 2 seeds | #6, `results/pods*.json` |
| AI errors or gaps documented | 14 | The defect ledger above |
| Static-analysis findings | checkov 164 passed, 8 findings each dispositioned; hadolint clean | CI; `docs/SECURITY_AUDIT.md` |
| Secrets in prompts | 0 | Prompts excluded from the repo via `.gitignore` |

## What we would run from minute zero next time

Eight changes, in the order we would make them. Each one comes from a specific error above, and the first three would have moved roughly half the catches earlier.

1. **CI before the first line of code.** B6 and the formatting drift were undetectable without it, and the infrastructure was unverifiable by construction for about two hours. Setting up pytest, `terraform validate`, checkov, hadolint and gitleaks takes minutes and runs free afterwards.
2. **Never pipe test output into a commit gate.** `pytest | tail -1 && git commit` masks the exit code. Gate on the exit code from the start (A3).
3. **Treat every performance claim as a hypothesis until measured, especially across lanes.** A2 was a plausible Little's-law argument that reached the other lane's brief before anyone measured it. A cross-lane claim ships with its evidence, or with the word "unmeasured" on it.
4. **Mutation-check every new test, not just the one you happen to doubt.** The drain test was checked that way; the others were not.
5. **Verify writes, not only reads.** A scripted edit can leave an empty file behind (A4). Check size and diff after any scripted write, and prefer in-place edits with explicit encoding.
6. **Reserve a second-pass audit as a scheduled phase.** A6 found five real bugs in code that passed a green suite. If the audit had been optional, all five would have shipped.
7. **Investigate flakes, never re-run them.** The 1-in-20 failure was a real shutdown race (A3). "Flaky" is a hypothesis about a test; the alternative hypothesis is a bug.
8. **Give each agent the other lane's interface and config files, not a summary of them.** B3 happened because a constraint lived in Lane A's `config.py` and reached Lane B only as prose.

The pattern underneath all eight: the AI was fast and usually right, and the errors it made were the ones that looked most reasonable. The work of the humans was not reading the output more carefully. It was arranging for a machine or a measurement to disagree with it.
