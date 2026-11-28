# INC-2411 — Lender A collections campaign, 24-Nov-2026

**Severity:** SEV-1 (regulatory exposure and customer harm)
**Reported by:** Ops on-call and the Lender A compliance desk
**Status:** Mitigated by pausing the campaign. Root cause not known.

## What we were told (raw, unedited)

> **Lender A compliance (email, 25-Nov 09:12):** "Three borrowers have complained
> that they were called twice within minutes. One of them had *just* promised to
> pay on the first call and was called again straight away. Our CDR audit also
> shows calls at **19:20 and 19:41**. Under the RBI Fair Practices Code, calls
> are allowed only between 08:00 and 19:00. We need an RCA in 48 hours."

> **Ops on-call (Slack, 24-Nov 11:05):** "Dials/hour fell off a cliff. Around 850
> in the first hour, then by 11 it's barely dialing. The queue is full and
> nothing is stuck in the DB. Restarted the pacer pod at 13:10. It recovered for
> about 2 hours, then died again. Restarted again at 17:30."

> **Ops on-call (Slack, 24-Nov 11:20):** "Langfuse shows GLM p95 latency went up
> at around 10:30. Is the LLM slowing the calls down?"

> **Account manager (Slack, 24-Nov 15:40):** "Lender A is asking why lots of
> borrowers show 3/3 attempts used when the call recordings show 0 or 1 actual
> rings. These borrowers are now locked out for today."

> **Engineer (Slack, 24-Nov 16:02):** "Quick fix: bump `max_concurrency` from
> 40 to 120? More channels means more throughput."

> **Data Protection Officer (email, 25-Nov 10:30):** "A log export shared with
> the lender for the audit contained borrower names, full mobile numbers and
> amounts due. Under the DPDP Act 2023 this needs to stop."

> **SRE (Slack, 24-Nov 18:20):** "ECS autoscaling took the service from 2 to 6
> tasks at about 10:15 (CPU was high), then scaled back in to 2 at around 18:00.
> Health checks were green the whole day. The lender says 30+ calls were cut off
> mid-conversation at around 18:00."

> **Security (email, 25-Nov 11:00):** "Our VAPT vendor reached the pacer RDS
> endpoint from the public internet. Separately, the lender's infosec team is asking
> which AWS region borrower data is stored in."

> **Finance (Slack, 25-Nov 12:15):** "CloudWatch Logs line on the AWS bill is
> growing every month. Is anyone deleting logs?"

## Log excerpt (pacer pod, 24-Nov)

```
INFO pacer.scheduler sched-0 enqueued 200 borrowers (queue=200)
INFO pacer.scheduler sched-1 enqueued 200 borrowers (queue=360)
INFO pacer.dispatcher dialing borrower=1 name=Vivaan Gupta phone=9526018159 due=INR 30140 attempt=1
...
ERROR pacer.dispatcher worker 39: unhandled error for borrower 37
Traceback (most recent call last):
...
```

## What we need

The campaign is paused and costs us recovery money every day. The CEO wants it
back on safely, and wants to understand what the pacer has to become before we
take on 50 lenders.

All names and numbers in this repo are synthetic.
