# REQ-101 Member submits a care request

Priority: P1
Surfaces: ui, api, db

As a member I want to submit a prior-authorization request for a procedure so
that my care can be approved before it happens.

## Acceptance criteria

- AC-101.1 Given a signed-in member, when they submit a routine request for "MRI, lumbar spine" costing 1200, then they see the confirmation "submitted" and the request status "submitted".
- AC-101.2 Given a signed-in member, when they submit a request without choosing a procedure, then they see the field error "must be one of".
- AC-101.3 Given a signed-in member, when they submit an urgent request with a 5-character clinical note, then they see the field error "at least 20 characters".
- AC-101.4 Given a member's API token, when they create a request through the API, then the response is 201 with a Location header and the stored row has status "submitted".
- AC-101.5 Given a member's API token, when they create a request through the API, then an audit entry "submitted" is written for it.

## Business rules

- Procedure code must be one of: MRI-LUMBAR, CT-HEAD, PT-KNEE, SLEEP-STUDY.
- Estimated cost must be between 1 and 100000.
- An urgent request needs a clinical note of at least 20 characters.
- Only members can submit care requests.
