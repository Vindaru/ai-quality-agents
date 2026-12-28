# 1. Architecture

## The system under test: CareFlow

```
 Browser (React SPA)                       API clients / tests / k6
        │  cookie session (httpOnly, SameSite=Lax)       │  Authorization: Bearer <JWT>
        ▼                                                ▼
 ┌───────────────────────────── Express (Node 22) ─────────────────────────────┐
 │  /auth/*   BFF: runs the OIDC code flow server-side, keeps tokens, sets cookie │
 │  /idp/*    mock OpenID Connect provider: authorize, login, token, JWKS        │
 │  /api/*    REST API: requests, decisions, audit, SSE summary (problem+json)   │
 │  /*        the built SPA (index.html for every client route)                  │
 └───────────────────────┬──────────────────────────────────────────────────────┘
                         ▼
     Postgres 16: users, care_requests, audit_log      analytics.request_facts
     (operational data)                                (Snowflake stand-in, same SQL)
```

| Layer | Choice | Why |
|---|---|---|
| UI | React 19 + React Router 7, built with Vite | the role asks for a React SPA; accessible markup (labels, roles, live regions) so tests can use role-based locators |
| API | Express 5 on Node 22, TypeScript run by `tsx` | small, well known; async errors handled natively in Express 5 |
| Validation | pure functions in `app/server/domain.ts` | business rules testable in milliseconds without I/O |
| Errors | RFC 9457 problem details (`application/problem+json`) | one error shape for every 4xx/5xx; tests validate it with a schema |
| Auth | authorization code flow with PKCE (S256), RS256 JWT access tokens, JWKS, rotating refresh tokens, scopes `requests:read/write/review` | the same shape as Okta / Entra ID / Cognito, so authorization boundaries are tested against real signed tokens |
| Session for the SPA | backend-for-frontend (BFF): tokens stay server-side, the browser holds an httpOnly cookie | current guidance for SPAs: no tokens in browser storage |
| Database | Postgres 16; schema applied idempotently at boot under an advisory lock | check constraints back up API validation; the lock makes parallel boots safe |
| Concurrency | `UPDATE … WHERE status = 'submitted'` inside a transaction | two simultaneous decisions: one wins, the other gets 409 (optimistic concurrency) |
| Analytics | `analytics.request_facts` with a salted member hash | data minimisation: the warehouse never sees the raw member id |
| Streaming | server-sent events (`text/event-stream`), token by token | the same transport most LLM APIs use; lets tests measure time to first token |
| Observability | `X-Request-Id` on every response, JSON log lines carrying it, echoed as `traceId` in problem bodies | follow one request from a Playwright trace to the API log to the row |

### Change simulators

Two environment switches exist so the agents can be demonstrated on realistic changes:

- `CAREFLOW_UI_VARIANT=v2`: the submit button reads "Send request" instead of
  "Submit request". The behaviour is the same; only the copy changes. Tests
  pinned to the old label break: that is **locator drift**.
- `CAREFLOW_FAULT=approve-status`: approving a request stores `denied`. That
  is a **product defect**.

A good self-healing agent must fix the first and refuse to touch the second.

## The QE platform

```
 requirements/*.md ──► Scribe ──► .qe/plan.json ──► Forge ──► qa/tests/generated/*.spec.ts
                         │                                          │
                         └──► reports/qe/traceability.md            ▼
 git diff ──► Atlas ──► scope ─────────────────────────────► Playwright (api, chromium, mobile)
                │                                                   │ JSON + JUnit + HTML + traces
                ▼                                                   ▼
           Sentinel (typecheck, unit, contract, diff review)     Medic ──► heal.patch / defects / quarantine
                │                                                   │
                └──────────────────────────────► Herald ◄───────────┘
                                                   │
                                quality-report.md / .html, summary.json, GitHub job summary, GO / NO-GO
```

Design principles:

1. **Files as the interface between agents.** Each agent reads and writes JSON
   under `.qe/` (plan, forge, medic, atlas, sentinel). Any step can be re-run
   on its own, inspected, and uploaded as a CI artifact. No agent calls another
   agent's internals.
2. **Deterministic by default.** Rule engines do the work; the same input
   always gives the same output, so CI is reproducible and a generated-code
   diff means something. An LLM (`QE_LLM_PROVIDER=anthropic`) is an assist for
   what rules cannot parse, and its output is verified by running it and
   reviewed by a person before it counts.
3. **Agents propose; people approve.** Medic writes a patch, never a commit.
   Forge's LLM drafts go to `qa/tests/drafts/`, which CI does not run.
4. **Every test traces to a requirement.** Generated tests carry
   `requirement` / `case` / `source` annotations; hand-written ones carry
   `@REQ-nnn` tags. Herald joins them to the plan.
5. **Fail fast, fail clearly.** Sentinel stops the pipeline before the browser
   suite if the build is broken. Every NO-GO names the gate, the threshold and
   the actual value.
