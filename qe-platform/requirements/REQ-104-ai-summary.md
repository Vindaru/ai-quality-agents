# REQ-104 Streaming AI summary without PHI

Priority: P2
Surfaces: ui, api

Reviewers and members can ask for a short AI summary of a request. It streams
token by token and must never repeat the free-text clinical note or member
identity.

## Acceptance criteria

- AC-104.1 Given a request with a clinical note, when the summary is streamed through the API, then the stream ends with a "done" event and contains no text from the clinical note.
- AC-104.2 Given a signed-in member viewing their request, when they generate the summary, then they see text containing the request number.

## Business rules

- The summary must not contain the clinical note or the member's name.
