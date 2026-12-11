# REQ-102 Reviewer approves or denies a request

Priority: P1
Surfaces: ui, api, db

As a reviewer I want to approve or deny submitted requests, with a reason when
I deny, so that members get a clear and auditable decision.

## Acceptance criteria

- AC-102.1 Given a submitted request and a signed-in reviewer, when the reviewer approves it, then the request status is "approved".
- AC-102.2 Given a submitted request and a signed-in reviewer, when the reviewer denies it with the reason "Not medically necessary", then the request status is "denied".
- AC-102.3 Given a submitted request and a signed-in reviewer, when the reviewer denies it with the reason "No", then they see the field error "at least 10 characters".
- AC-102.4 Given a decided request, when a reviewer decides it again through the API, then the response is 409.
- AC-102.5 Given a submitted request, when a reviewer approves it through the API, then one analytics fact row is written with a hashed member id.

## Business rules

- Denial reason must be at least 10 characters.
- Only reviewers can approve or deny care requests.
- A decided request cannot be decided again.
