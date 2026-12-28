# REQ-1 Refund window

Priority: P1

A purchase can be refunded for 30 days.

## Acceptance criteria

- AC-1.1 Given a purchase today, when the member asks for a refund today, then it is eligible.
- AC-1.2 Given a purchase 30 days ago, when the member asks for a refund, then it is eligible.
- AC-1.3 Given a purchase 31 days ago, when the member asks for a refund, then it is refused.
