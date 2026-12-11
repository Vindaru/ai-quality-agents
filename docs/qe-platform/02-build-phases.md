# 2. Build phases, step by step

How the product and the platform were developed, in the order you would do it
on a real greenfield codebase. Each phase ends with something runnable.

## Phase 0: workspace and tooling

1. Create `qe-platform/` with one `package.json` (ES modules, Node 22) and
   install: `express pg jose zod yaml react react-dom react-router-dom
   @anthropic-ai/sdk`; dev: `@playwright/test` (pinned exactly, so the browser
   build matches), `typescript tsx vite @vitejs/plugin-react` and the `@types/*`.
2. `tsconfig.json`: strict mode plus `noUncheckedIndexedAccess`, one config for
   app, tests and agents, so a single `tsc --noEmit` checks everything.
3. `docker-compose.yml` with Postgres 16 on port 5433 (`npm run db:up`).
4. `.gitignore` for build output, traces, saved auth state and agent state.

## Phase 1: domain and API (dev work)

1. **Business rules first** (`app/server/domain.ts`): `validateNewRequest`,
   `validateDecision`, `canDecide`, `costBand`, `summarize`. Pure functions,
   unit-tested with `node:test` including boundary cases (`domain.test.ts`).
2. **Schema** (`schema.sql`): tables with check constraints mirroring the
   rules, the `analytics` schema, idempotent `CREATE … IF NOT EXISTS`.
3. **Identity** (`idp.ts`): discovery document, JWKS, `/authorize` (login
   form), `/login`, `/token` (authorization code + PKCE, refresh rotation).
4. **Session and authorization** (`auth.ts`): BFF login/callback/logout,
   `requireAuth(scope)` middleware with RFC 6750 `WWW-Authenticate` errors.
5. **REST API** (`api.ts`): create, list (pagination + filter), get, decide
   (transaction + concurrency guard + audit + warehouse fact), audit, SSE
   summary. Members only see their own rows; others get 404 (no id probing).
6. **Contract** (`openapi.yaml`): every route, scope and error response.
7. **Server shell** (`index.ts`): request ids, JSON logs, body limits,
   problem+json for parse errors, static SPA hosting.

Check: `npm start`, then `curl localhost:3000/api/health` and `curl -i localhost:3000/api/requests` (expect 401 with `WWW-Authenticate`).

## Phase 2: SPA (dev work)

1. Vite + React app in `app/web/`: list page (member / reviewer views), new
   request form, request detail with decision and streamed summary.
2. Accessibility as a testability feature: every input has a `<label>`,
   errors use `role="alert"`, confirmation uses `role="status"`, the summary
   is an `aria-live` region. This is what makes role-based locators possible.
3. Served by the API on the same origin so cookies and redirects just work.

Check: `npm run build:web && npm start`, sign in as `alex.member` / `careflow-demo`.

## Phase 3: written requirements

`requirements/REQ-101 … REQ-104`: priority, surfaces, user story, Given /
When / Then acceptance criteria with ids, and business rules in plain
sentences. These are the only input the QA agents need. (Format:
[`qe-platform/requirements/README.md`](../../qe-platform/requirements/README.md).)

## Phase 4: test framework (greenfield)

In the order you would stand it up so other engineers can follow it:

1. `playwright.config.ts`: projects `setup → api → chromium → mobile`,
   `webServer` boots the app, reporters (list, HTML, JSON, JUnit),
   `trace: retain-on-failure`, `actionTimeout`, one retry in CI.
2. `qa/src/env.ts`: base URL, personas, storage-state paths, run id.
3. `qa/src/locators.ts`: the **locator registry**, role + accessible name first.
4. `qa/src/pages/*`: page objects that use only the registry.
5. `qa/src/api/*`: typed API client returning raw responses, zod schemas
   (`.strict()` so unknown fields fail), SSE parser.
6. `qa/src/auth/oauth.ts`: the code flow with PKCE over HTTP, each step exposed
   so security tests can break it on purpose.
7. `qa/src/db/*`: parameterised SQL helper; `Warehouse` interface with a
   Postgres and a Snowflake implementation.
8. `qa/src/data/factory.ts`: builders with valid defaults, data created
   through the API, stamped with the run id.
9. `qa/src/fixtures.ts`: worker-scoped tokens, API clients, DB and warehouse;
   test-scoped page objects and signed-in pages.
10. `qa/tests/setup/auth.setup.ts`: real UI sign-in once per persona, saved as
    storage state.

Check: `npx playwright test` (all green), `npx playwright show-report`.

## Phase 5: hand-written suites

API contract (`api/`), OAuth and authorization boundaries (`security/`), data
integrity and concurrency (`db/`), network interception, sign-in and mobile
(`ui/`), streaming summary. See [04-test-strategy.md](04-test-strategy.md).

## Phase 6: QA agents

1. **Scribe** (`agents/qa/scribe.ts`): parse requirements, derive cases, write
   the plan and the traceability matrix. `npm run agent:scribe`.
2. **Forge** (`agents/qa/forge.ts` + `steps.ts`): compile the plan into specs.
   `npm run agent:forge`; `--check` for CI.
3. **Medic** (`agents/qa/medic.ts` + `quality.ts`): triage and heal.
   `npm run agent:medic` after a Playwright run.
4. **Herald** (`agents/qa/herald.ts`): report and verdict. `npm run agent:herald`.

## Phase 7: dev agents and orchestration

1. **Atlas** (`agents/dev/atlas.ts`): git diff → components → Playwright scope.
2. **Sentinel** (`agents/dev/sentinel.ts`): typecheck, unit tests, route vs
   OpenAPI parity, diff review.
3. **Conductor** (`agents/conductor.ts`): the seven stages in order.
4. Unit tests for the agents themselves (`agents/agents.test.ts`).

Check: `npm run agents -- --full`, then the two `--simulate` scenarios.

## Phase 8: CI

`.github/workflows/qe-platform.yml`: dev-agents job, then qa-agents job with a
Postgres service, Chromium install, Conductor in `--ci` mode, artifacts. See
[06-ci-cd.md](06-ci-cd.md).

## Phase 9: performance

`perf/summary-stream.k6.js`: ramping virtual users against the SSE endpoint
with thresholds on time to first token, full stream time, completeness and
error rate.

## Phase 10: AWS (last)

Only after phases 0–9 are stable: [07-aws-deployment.md](07-aws-deployment.md).
