# REQ-7 Claim amounts in cents

Priority: P2

The claims API returns amounts in cents.

## Acceptance criteria

- AC-7.1 Given a claim, when the API returns it, then the field `amount` is renamed `amount_cents`. <!-- @planted CLAR-CROSS-PRODUCT -->
