# CareFlow QE platform

An end-to-end, agent-driven quality engineering setup built around a small but
real application. Everything runs locally and in CI with synthetic data and no
cloud account.

- **CareFlow** (the system under test): a React single-page app, a REST API,
  Postgres, a mock OpenID Connect provider, and a streaming "AI summary"
  endpoint. Members submit prior-authorization requests and reviewers approve
  or deny them.
- **The QA framework**: Playwright + TypeScript with page objects, fixtures,
  reused authentication state, network interception, tracing, API contract
  tests, OAuth boundary tests, SQL checks against the app database and a
  Snowflake-compatible warehouse, mobile viewport runs and a k6 streaming load test.
- **The agents**, two lanes that all run on every change:

| Lane | Agent | Job |
|---|---|---|
| dev | **Atlas** | change impact: what changed, and what must run because of it |
| dev | **Sentinel** | build gate: typecheck, unit tests, OpenAPI contract, diff review |
| qa | **Scribe** | requirements → test plan (boundary values, partitions, role negatives) + traceability |
| qa | **Forge** | the Playwright code agent: test plan → TypeScript specs |
| qa | **Medic** | self-healing: triage every failure, heal locator drift, file real defects |
| qa | **Herald** | reporting and the release decision (GO / GO WITH REVIEW / NO-GO) |
| both | **Conductor** | runs them in order, fails fast |

Full documentation: [`../docs/qe-platform/`](../docs/qe-platform/README.md).

## Quick start

```bash
npm ci
npx playwright install chromium        # skip if Chromium is already installed
npm run db:up                          # Postgres on localhost:5433 (Docker)
npm run agents -- --full               # every agent, full regression, report in reports/qe/
```

Other entry points:

```bash
npm run agents -- --simulate=ui-change     # a button is relabelled: Medic heals the locator
npm run agents -- --simulate=product-bug   # approve stores "denied": Medic files a defect, NO-GO
npm run test:unit                          # business rules + agent logic (node:test)
npx playwright test --project=api          # one lane of the suite
npx playwright show-report                 # HTML report, with traces for failures
npm run build:web && npm start             # the app on http://localhost:3000 (sign in as alex.member / careflow-demo)
K6_NO_USAGE_REPORT=true k6 run perf/summary-stream.k6.js   # load test (app on :3100)
```

## Layout

```
requirements/        written specs (the source of truth for Scribe)
app/server/          Express API, mock OIDC provider, schema, business rules (+ unit tests), openapi.yaml
app/web/             React SPA (Vite)
qa/src/              framework: locators, page objects, fixtures, API client + schemas, OAuth client, SQL, warehouse, data factory
qa/tests/            setup (auth), api, security, db, ui (hand-written), generated (Forge output)
agents/dev/          Atlas, Sentinel
agents/qa/           Scribe, Forge (+ step library), Medic (+ quality scan), Herald
agents/conductor.ts  orchestration
perf/                k6 load test for the SSE endpoint
.claude/agents/      Playwright's own planner / generator / healer, for interactive use
```
