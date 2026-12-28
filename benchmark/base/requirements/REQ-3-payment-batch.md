# REQ-3 Payment batch

Priority: P2

The nightly batch posts approved claims for payment.

## Acceptance criteria

- AC-3.1 Given approved claims, when the batch runs, then each claim is posted once.
- AC-3.2 Given a batch that already ran, when it runs again, then nothing is posted twice.
