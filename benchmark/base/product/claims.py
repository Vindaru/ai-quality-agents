"""Claims: a member reads only their own claims."""

from dataclasses import dataclass


@dataclass
class Claim:
    id: str
    member_id: str
    amount: float


CLAIMS = {
    "C-1": Claim("C-1", "M-1", 120.0),
    "C-2": Claim("C-2", "M-2", 80.0),
}


class Forbidden(Exception):
    pass


def get_claim(claim_id: str, requester: str) -> Claim:
    claim = CLAIMS[claim_id]
    if claim.member_id != requester:
        raise Forbidden(claim_id)
    return claim


def claims_query(member_id: str) -> tuple[str, tuple[str, ...]]:
    return "SELECT id, amount FROM claims WHERE member_id = ?", (member_id,)
