# REQ-103 Access control on care requests

Priority: P1
Surfaces: api

Care requests hold health information. Every API call is authorised by an
OAuth 2.0 access token (authorization code flow with PKCE), and members can only
ever see their own requests.

## Acceptance criteria

- AC-103.1 Given no token, when a client lists requests, then the response is 401 with a WWW-Authenticate header.
- AC-103.2 Given a member's token, when they read another member's request, then the response is 404.
- AC-103.3 Given a token without the requests:write scope, when the client creates a request, then the response is 403 with error "insufficient_scope".
- AC-103.4 Given a token whose payload was tampered with, when the client lists requests, then the response is 401.
- AC-103.5 Given an authorization code that was already exchanged, when it is exchanged again, then the token endpoint answers 400 "invalid_grant".

## Business rules

- Only reviewers can read the audit log.
- Members can only see their own care requests.
