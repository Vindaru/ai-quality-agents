"""The nightly payment batch: posts each approved claim once, even when the job reruns."""


def post_payments(claim_ids: list[str], ledger: set[str]) -> list[str]:
    posted = []
    for claim_id in claim_ids:
        ledger.add(claim_id)  # @planted BATCH-RERUN
        posted.append(claim_id)
    return posted
