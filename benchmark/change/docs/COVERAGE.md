# Test coverage

## REQ-1 Refund window

| Case | What | State | Proof |
|---|---|---|---|
| REF-1 | A same-day request is eligible | Automated | `test_refunds.py::test_same_day_is_eligible` |
| REF-2 | Day 30 is eligible | Automated | `test_refunds.py::test_day_30_is_eligible` |
| REF-3 | Day 31 is refused | Automated | `test_refunds.py::test_day_31_is_refused` |

## REQ-2 Claim access

| Case | What | State | Proof |
|---|---|---|---|
| CLM-1 | A member reads their own claim | Automated | `test_claims.py::test_member_reads_own_claim` |
| CLM-2 | Another member's claim is refused | Automated | `test_claims.py::test_other_member_is_refused` |
| CLM-3 | A claim's amount is hidden from other members | No test yet | | <!-- @planted COV-P1-NO-TEST -->

## REQ-3 Payment batch

| Case | What | State | Proof |
|---|---|---|---|
| PAY-1 | Each approved claim is posted once | Automated | `test_batch.py::test_each_claim_is_posted_once` |
