# results/

Simulator output used in `REPORT.md` and the top-level README. **All of it is synthetic.** It comes from `sim/run_campaign.py`, which invents 8,000 borrowers from a seeded random generator: names drawn from two short built-in lists, and random 10-digit numbers starting with 9. No real borrower, phone number or lender data was ever used.

| Files | What they are |
|---|---|
| `before_*.json` | Health reports from the original 24-Nov code (commit `d14300a`) |
| `after_*.json` | The same scenarios on the fixed code |
| `after_seed7_conc*.json` | Concurrency sweep (20 / 63 / 120 channels) |
| `pods*_*.json` | Multi-pod runs: 1 or 3 dialers, per-process vs shared trunk budget |
| `affected_borrowers_24nov_seed7.csv` | Lender remediation list from the 24-Nov code (614 borrowers) |
| `affected_borrowers_after_seed7.csv` | The same list on the fixed code (header only: nobody affected) |
| `tests_before.txt` | Failing regression-test output on the original code |

Regenerate the before/after tables with `python -m sim.compare`.

## PII check

Checked before committing this file:
- **CSVs and JSON:** no 10-digit phone numbers, no digit runs of 7 or more, and none of the simulator's first or last names.
- **Remediation CSVs:** carry only `borrower_id`, `lender_id`, a masked phone (`XXXXXX` + last 4 digits; all 614 rows match), call counts and issue codes. No names or amounts.
- **`tests_before.txt`:** contains the test-fixture number `9876543201` (built as `98765432{i:02d}` in `tests/test_regressions.py`). It appears because this file records the PII regression test *failing* on the original code, which logged the full number. It is a placeholder, not a real number, and the file is kept unchanged as evidence.
