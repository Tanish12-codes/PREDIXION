# Restarting the Lender A campaign safely

The campaign is paused and loses recovery money every day. This is the order to bring it back with the least risk. Each step has a check that must pass before the next one. Roll back at any step by turning the **pause switch** on (step 4): new calls stop on every pod within ~10 s, and calls already in progress finish normally.

## 0. Before anything is deployed (company actions)

| # | Action | Owner | Why |
|---|---|---|---|
| 0.1 | **Rotate the vendor API key and the RDS master password.** | Platform + vendor account owner | Both were committed in plain text (`infra/main.tf`, `.env`) and shipped in the candidate zip. Removing them from the code does not make them safe; only rotation does. They also remain in this repo's first commit (`d14300a`), which we kept unmodified as the measured baseline. `tests/test_no_secrets.py` now fails the build if a credential is committed again. |
| 0.2 | Apply Terraform in **ap-south-1**; migrate data out of us-east-1, then delete it there and keep evidence. | Platform | Data residency (lender infosec question). |
| 0.3 | Send the lender the **affected-borrower list**. | Account manager + DPO | It names who was called twice, after a PTP, outside 08:00-19:00, or locked out without a ring, so the lender can follow up. Produce it with `pacer/remediation.py` from the vendor CDR export and the borrower table (masked phones only). The 24-Nov simulation reproduces 614 affected borrowers (`results/affected_borrowers_24nov_seed7.csv`). |
| 0.4 | Get compliance sign-off on the two assumptions: no call **starts** after 18:50, and only calls the vendor placed count as attempts. | Lender compliance | Each is one config value if they disagree (`last_start_buffer_s`). |

## 1. Deploy paused

Before the new image rolls out, set the switch in the database:

```sql
UPDATE trunk_state SET paused = 1;
```

Deploy. The tasks come up healthy and claim nothing.
**Check:** all tasks healthy; the `out-of-window`, `PII in logs` and `vendor 429` alarms are armed and quiet.

## 2. Canary: one dialer, a quarter of the trunk, one hour

Set dialer `desired_count = 1` and `MAX_CONCURRENCY = 10`, then `UPDATE trunk_state SET paused = 0;`

**Go / no-go after 60 minutes** (all must hold):
- 0 duplicate dials, 0 dials after PTP, 0 out-of-window dials (the remediation list for the hour is **empty**);
- 0 log lines matching a phone number (PII alarm silent);
- vendor 429s < 5 per hour;
- dials per hour ≈ 10 channels' worth (~250-270) and steady, not decaying (decay was the 24-Nov slot leak).

## 3. Ramp to the full trunk

`MAX_CONCURRENCY = 40` (the whole trunk; the budget is enforced trunk-wide, so it is safe with any number of dialers). Then `desired_count = 2` for availability across AZs.
**Check** the same go/no-go, now at ~1,000-1,100 dials/hour, through one scale event: deploy a no-op change mid-campaign and confirm no call is cut (task protection plus drain).

## 4. Pause switch: the one-line rollback

```sql
UPDATE trunk_state SET paused = 1;   -- stop new calls everywhere, let live calls finish
UPDATE trunk_state SET paused = 0;   -- resume
```

Use it for any red alarm, any lender complaint, or any doubt. On 24-Nov the only way to stop was killing tasks, which is what cut 30+ live calls.

## 5. First evening

At 18:50 dialing must stop by itself (last call start), and every call must end by 19:00. **Check** the latest CDR is ≤ 18:50 and the out-of-window alarm stays silent past 19:00.
