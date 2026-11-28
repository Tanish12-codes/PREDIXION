# Decisions

> Provenance: reworded by the author from an AI-drafted summary of `REPORT.md` §2 (see `AI_LOG.md`).

## 1. Making sure each borrower only gets called once
What we went with: the database itself decides who owns a borrower. We added a lease plus a counter that goes up every time ownership changes hands.

* `claim_due` picks up borrowers that are due and flips them from `pending` to `queued` in a single database update, so two workers can't both grab the same one.
* `start_call` then flips `queued` to `in_progress`, but only if nothing has changed underneath it. Whichever worker loses that race simply drops the borrower and moves on.
* Every claim bumps a counter. Any later write by that owner (`release`, `close`, `record_placed`) is ignored unless the counter still matches, so a stale worker can't overwrite good data.
* Leases time out. If a pod dies mid-call, the borrower is stuck for one lease period instead of the rest of the day.

Source: REPORT D1, PRs [Tanish12-codes/PREDIXION#1](https://github.com/Tanish12-codes/PREDIXION/pull/1) and [#7](https://github.com/Tanish12-codes/PREDIXION/pull/7).
What we turned down:

* One central scheduler handing out work. It doesn't stop SQS from delivering the same message twice, doesn't stop two workers colliding, and a failover can still queue the same borrower twice.
* SQS FIFO's built-in duplicate filter. It only looks back 5 minutes, and our calls can run 10.

Why this one: it stays correct no matter how many schedulers, pods or repeat deliveries are in play, and Postgres already gives us the pieces to do it (`FOR UPDATE SKIP LOCKED`).
What the docs say to do later: once volume grows, give each lender its own state machine, partition by lender, and index on `(lender_id, status, next_attempt_at)` (REPORT §5).
Proof it works: duplicates dropped from 128 to 0 on seed 7, and from 381 to 0 with 3 replicas running. The audit also caught bug A6 (the counter was missing entirely), fixed in #7.

## 2. Where we track how many phone lines are in use
What we went with: one shared count for the whole trunk, stored in the Postgres database we already have.

* We work out how many lines are busy by counting live call leases, and we do that inside the same single database operation that claims the borrower.
* New calls draw from a shared allowance: 28 starts per 80-second window (60 seconds plus a 20-second margin for clock drift), roughly 21 a minute.
* If the provider returns a 429, every pod pauses new starts, not just the one that got rejected.
* When all lines are busy, only one worker per pod keeps checking, backing off with a bit of randomness so they don't all retry together.
* The allowance is claimed at the last possible moment, right before dialling.

Source: REPORT D3 and D5, PRs [#6](https://github.com/Tanish12-codes/PREDIXION/pull/6) and [#20](https://github.com/Tanish12-codes/PREDIXION/pull/20).
What we turned down:

* Each process counting on its own. That was the 24 November design, and 3 pods pushed 84 simultaneous calls onto a 40-line trunk, generating 9,000 to 15,000 rejections.
* Splitting the lines evenly between ECS tasks ahead of time. A dead dialler would waste half the capacity, and a deploy would briefly allow double. This was Lane B's first attempt (B3).
* Redis. It's the right answer eventually, but it means adding a new piece of infrastructure now.

Why this one: with 3 pods the peak sits at exactly 40 lines, with about 30 rejections a day, and throughput matches a single pod. Nothing new to run.
What the docs say to do later: move the allowance to Redis at around 500,000 dials a day. The count is only genuinely shared once the store is RDS, which is why `main.py` currently refuses to start in a multi-process setup (REPORT §5 and §6).
Things we got wrong on the way:

* A5: the first shared version throttled us down to about 3,000 dials a day. Fixed with an index and by cutting polling to one worker per pod.
* A7: claiming the allowance before the database write produced 36 to 81 rejections. Moving the claim to the dial itself brought that down to 1 to 4.


## 3. Not calling anyone after 7pm
What we went with: no call may start after 18:50 (`last_start_buffer_s = dial_timeout_s = 600 s`). Even a call that runs the full 10 minutes finishes by 19:00.

* The check happens at dial time, twice, once before claiming the allowance and once after, and again in the scheduler.
* The cutoff is now exclusive. The old check used `hour <= 19`, which let the entire 19:00 hour through (19:00-19:59), so the 19:20 and 19:41 calls got out.

Source: REPORT D4, PRs [#1](https://github.com/Tanish12-codes/PREDIXION/pull/1) and [#7](https://github.com/Tanish12-codes/PREDIXION/pull/7).
What we turned down:

* Only checking the start time against 19:00. A call beginning at 18:58 would still be running at 19:08.
* Hanging up at 19:00. That means cutting off a live conversation with a borrower.

Why this one: it errs on the safe side where there's regulatory risk, and the cost is about 10 minutes of dialling a day, roughly 1.5%. If compliance tells us only the start time matters, it's a one-line config change. Lane B's #18 turned it into an environment variable that's validated when the service starts.
Still unresolved: the lender's compliance team needs to confirm whether a call running from 18:58 to 19:04 is acceptable (REPORT §6, assumption 1).
Proof it works: dials outside the allowed window went from 22 to 0, and across every test run the latest dial is 18:49.
