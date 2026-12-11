# 8. Skills mapping

How each part of this build maps to the role's required skills (all six
needed) and preferred skills, with where to point and what to say.

## Required

### 1. TypeScript: writes tests in it and reads application source fluently

- **Evidence**: the whole platform is strict TypeScript (`strict`,
  `noUncheckedIndexedAccess`): app (`app/server`, `app/web`), framework
  (`qa/src`), agents (`agents/`). Type-safe fixtures
  (`base.extend<TestFixtures, WorkerFixtures>`), zod-inferred types for API
  bodies, a discriminated-union `LocatorSpec`, `satisfies` on the registry.
- **Reading source**: the tests come from reading the app. The 404-not-403
  IDOR test exists because `loadVisible()` hides other members' rows; the
  concurrency test exists because `decide` guards with `WHERE status =
  'submitted'`; the constraint test reads `schema.sql`.
- **Talking point**: "I typecheck the tests, the app and the agents in one
  `tsc --noEmit`, so a renamed API field breaks the build before it breaks a test run."

### 2. Playwright against a React SPA: POM, fixtures, reused auth, interception, tracing, stability

- **Page objects**: `qa/src/pages/*`, built on a locator registry (`qa/src/locators.ts`).
- **Fixtures**: worker-scoped tokens, API clients, DB and warehouse; test-scoped pages (`qa/src/fixtures.ts`).
- **Reused authentication**: a `setup` project signs each persona in through
  the real OIDC UI once and saves `storageState`; UI projects depend on it.
- **Network interception**: `page.route` for 500s and empty states,
  `route.abort` for connection resets, `waitForRequest` to assert the POST
  body (`qa/tests/ui/network.spec.ts`).
- **Tracing**: `trace: "retain-on-failure"`, plus `error-context.md` snapshots that Medic reads.
- **Stability**: role locators, web-first assertions, no sleeps (enforced by
  the quality scan), per-test data, retries reported as flaky, flake history
  and quarantine, self-healing limited to verified locator drift.
- **Talking point**: "Stability is a design property: role locators in one
  registry, data per test through the API, no sleeps. When the UI copy
  changed, one registry line fixed seven failures, verified three times, as a
  patch for review."

### 3. API test automation: suites in code, schemas, error payloads, status codes, headers

- **Evidence**: `qa/tests/api/*`, `qa/tests/security/*`, 29 generated API
  cases. zod `.strict()` schemas; problem+json payloads with every bad field
  named; 201/200/400/401/403/404/409/413; `Location`, `Cache-Control`,
  `WWW-Authenticate`, `X-Request-Id`; pagination; malformed and oversize
  bodies; SSE parsing.
- **Exploration**: `openapi.yaml` imports into Postman, Insomnia or Bruno;
  the OAuth client shows how to get a token by hand.
- **Talking point**: "Strict schemas catch contract drift and data leaks: a
  new field in a response fails a test until someone decides it belongs there."

### 4. SQL against Postgres and Snowflake

- **Evidence**: `qa/src/db/sql.ts` (parameterised queries),
  `qa/tests/db/data-integrity.spec.ts` (row equality, audit trail, one
  warehouse fact per decision, salted hash, concurrency, constraints when the
  API is bypassed), `qa/src/db/warehouse.ts` (Postgres and Snowflake behind
  one interface, ANSI SQL with binds, key-pair auth for Snowflake).
- **Gap to state honestly**: the Snowflake adapter has not been run against
  a real account here; locally the warehouse is a Postgres schema with the same shape.
- **Talking point**: "The API saying 201 is a claim. The row, the audit entry
  and the warehouse fact are the evidence."

### 5. Python evaluation harness for AI output

- **Evidence**: the rest of this repository (`src/aiq/`): golden sets in
  version control, a runner, scorers, pass-rate reporting, ratchet thresholds,
  a CI quality gate, and a RAG bot tested end to end on a generated 1000-page
  PDF (see [`docs/discussion-points.md`](../discussion-points.md)). In this
  platform the AI summary has a PHI-leak check, and Scribe / Forge / Medic
  have an LLM mode whose output is verified before use.

### 6. Test architecture on a greenfield codebase

- **Evidence**: everything in [02-build-phases.md](02-build-phases.md):
  structure (`qa/src` framework vs `qa/tests` suites vs generated), fixtures,
  test data strategy, CI wiring (two-lane workflow, service DB, artifacts,
  job summary), and conventions other engineers follow (locator registry
  rules, quality scan, requirement tags, generated code never hand-edited).
  The agents make the conventions executable: Sentinel blocks `test.only`;
  the quality scan scores every spec; Forge's `--check` keeps generated tests
  in sync with requirements.
- **Talking point**: "The framework is built to grow for years: a new
  requirement is a markdown file, and the tests, the traceability and the
  report follow from it."

### Also expected: Git/PR workflow, CI debugging, deriving tests from written specs

- **Git and PRs**: developed on a feature branch in focused commits; CI runs on the pull request.
- **CI**: authored the workflow; debugged real failures while building it (a
  base-URL mismatch that Medic itself labelled "environment", a
  classification-order bug caught on a real run).
- **Tests from written specifications**: Scribe applies boundary value
  analysis, equivalence partitioning and negative authorization to written
  rules; no test plan was handed over.

## Preferred

| Skill | Status here | Evidence / plan |
|---|---|---|
| ServiceNow at tester level (tables, records, sub-prod test data, Table API with a token) | not built | Same pattern as the warehouse adapter: a `ServiceNowClient` over `GET/POST /api/now/table/{table}` with an OAuth token, data seeded and reset by run id in a sub-production instance |
| OAuth / OIDC testing: code flow, tokens, scopes, sessions, authorization boundaries through the API | built | `qa/tests/security/oauth.spec.ts`, `qa/src/auth/oauth.ts`, the mock IdP and BFF in `app/server/` |
| LLM APIs, prompt testing, evaluating AI output | built | the Python harness in this repo; the agents' Anthropic provider; the summary PHI check |
| Load testing with k6, especially streaming | built | `perf/summary-stream.k6.js`: time to first token, full stream time, completeness, thresholds |
| Azure: App Service logs, Application Insights, following one request | partly | `X-Request-Id` + JSON logs + `traceId` in errors is the same correlation model; on Azure it maps to App Insights `operation_Id` |
| Healthcare / regulated software | built in | synthetic data only, PHI-leak checks, salted hashes in analytics, audit trail tests, IDOR tests, traceability matrix for audits |
| Mobile web on real iOS / Android | emulation only | `mobile` project (Pixel 7); real devices through a device cloud, planned in [07-aws-deployment.md](07-aws-deployment.md) |

## Five-minute walkthrough script

1. Open `requirements/REQ-102-review-decision.md`: "this is all the QA agents start from."
2. `npm run agent:scribe`, then open `reports/qe/traceability.md`: boundary and role cases derived from one sentence each.
3. `npm run agent:forge`, then open `qa/tests/generated/req-102.spec.ts`: readable Playwright code with requirement annotations.
4. `npm run agents -- --simulate=ui-change`: seven failures, one root cause, one verified heal, GO WITH REVIEW.
5. `npm run agents -- --simulate=product-bug`: one failure, filed as a defect against REQ-102, not healed, NO-GO.
6. Close with the gate table in `reports/qe/quality-report.md`.
