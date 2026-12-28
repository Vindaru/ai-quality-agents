# 4. Test strategy and framework

## Test sizes (the pyramid, in practice)

| Size | What | Where | Count | Time |
|---|---|---|---|---|
| Small | pure functions: business rules, agent logic | `app/server/domain.test.ts`, `agents/agents.test.ts` (node:test) | 35 | < 1 s |
| Medium | one service through HTTP + its database, no browser | Playwright project `api`: `qa/tests/api`, `security`, `db`, and the generated API cases | 25 hand-written + 29 generated | a few seconds |
| Large | real browser, full stack | projects `chromium` and `mobile`: `qa/tests/ui`, generated UI cases | ~15 | a few seconds each |

Most rule checking happens at the small and medium levels (boundary values go
through the API, not the form). The browser covers what only the browser can:
the form, navigation, the OIDC redirect dance, rendering states.

## Framework conventions (what other engineers follow)

| Convention | Where | Why |
|---|---|---|
| Locators: role + accessible name first, then `data-testid`; never CSS/XPath | `qa/src/locators.ts` | resilient to markup changes, matches what users and screen readers see; one file to heal |
| Page objects expose intent (`submit(form)`, `expectStatus(s)`), not elements | `qa/src/pages/*` | specs read like the requirement |
| Fixtures, never `beforeEach` plumbing | `qa/src/fixtures.ts` | worker-scoped tokens and DB pools; test-scoped pages; automatic teardown |
| Authentication reused through `storageState` | `tests/setup/auth.setup.ts` | each persona signs in once through the real UI; every other test starts signed in |
| Data through the API, per test, unique | `qa/src/data/factory.ts` | no shared rows, no ordering between tests, safe with parallel workers |
| No sleeps; web-first assertions | everywhere (the quality scan enforces it) | `expect(locator).toHaveText()` retries until the timeout |
| Every test tagged with its requirement | `@REQ-nnn` / annotations | traceability and selective runs (`--grep @REQ-102`) |
| Traces on failure only | `trace: "retain-on-failure"` | full DOM, network and console for every failure, no cost on green runs |
| One retry in CI, reported as "flaky" | `retries: CI ? 1 : 0` | a pass on retry stays visible instead of hiding instability |

## Test data strategy

1. **Create what you need, through the public API**, in the test that needs
   it (`data.submittedRequest()`, `data.decidedRequest()`).
2. **Valid defaults + overrides** (builder pattern): a test states only the
   field it is about.
3. **Run id stamped** into data (`QE_RUN_ID`) so rows in a shared environment
   can be traced to the run that made them and swept.
4. **Ephemeral database per CI job** (a Postgres service container), so CI
   never needs cleanup. In a shared sub-production environment, sweep by run
   id older than N days.
5. **Synthetic only.** No real member data in fixtures, requirements, logs or
   prompts.

## API testing (independent of the UI)

`qa/tests/api/requests.contract.spec.ts` and the generated cases check:

- **status codes** for every outcome (201, 200, 400, 401, 403, 404, 409, 413);
- **response schemas** with zod `.strict()`: an extra field fails the test
  (catches contract drift and accidental data leaks);
- **error payloads**: RFC 9457 problem details, every invalid field named,
  `traceId` equal to the `X-Request-Id` header;
- **headers**: `Location` on create, `Cache-Control: no-store`,
  `Content-Type`, `WWW-Authenticate` on 401/403;
- **pagination and filters**, including invalid values;
- **malformed JSON** (400, not 500) and **oversize bodies** (413).

For hands-on exploration: `qe-platform/app/server/openapi.yaml` loads into
Postman, Insomnia or Bruno; get a token with the steps in `qa/src/auth/oauth.ts`.

## OAuth / OIDC and authorization boundaries

`qa/tests/security/oauth.spec.ts` probes the identity layer directly through
HTTP, not through the login screen:

- discovery document and JWKS shape;
- wrong PKCE verifier → `invalid_grant`; plain (non-S256) PKCE refused;
- an authorization code works once; a replay fails;
- an unregistered `redirect_uri` is refused **without** redirecting (open-redirect guard);
- refresh-token rotation: the old refresh token stops working;
- scope down-scoping: a member asking for `requests:review` does not get it;
- no token → 401 with a `WWW-Authenticate` challenge; a tampered payload and
  `alg: none` → 401;
- **IDOR**: a member reading another member's request gets 404 (not 403, so
  ids cannot be probed), including on the summary stream;
- **role and scope boundaries**: a member cannot decide or read the audit
  log; a reviewer cannot submit; a read-only token cannot create (403
  `insufficient_scope`, with the missing scope named).

## SQL: confirming what the application actually wrote

`qa/tests/db/data-integrity.spec.ts` and generated cases query the database
after API calls:

- the stored row equals what was submitted; an audit row exists with the right actor;
- a decision updates the row, appends audit, and loads exactly **one**
  warehouse fact with a salted 64-hex member hash (not the raw id, not an unsalted hash);
- **concurrency**: two simultaneous decisions → one 200 and one 409, and one fact row;
- **schema constraints** hold even when the API is bypassed.

**Snowflake**: `qa/src/db/warehouse.ts` defines a `Warehouse` interface. The
Postgres implementation runs locally and in CI; `SnowflakeWarehouse` uses
`snowflake-sdk` with key-pair auth when `WAREHOUSE=snowflake`. The query is
ANSI SQL with a bind parameter, so the same assertion runs against both.

## Network interception and UI states

`qa/tests/ui/network.spec.ts`:

- `page.route` fulfils the list call with a 500 → the friendly error appears;
- an empty list → the empty state;
- `waitForRequest` captures the form's POST body and compares it with the API
  contract (UI-side contract test);
- `route.abort("connectionreset")` on submit → error shown, input kept.

## AI output

The summary endpoint stands in for an LLM feature. Tests check the transport
(SSE events, a final `done` event), content (contains the request number), and
safety: no three-word run from the free-text clinical note and no member name
may appear (a PHI leak check). The Python harness in this repo
(`src/aiq/`) is the place for scored evaluation of real model output: golden
sets in version control, a runner, scorers, pass-rate reporting and gates.

## Mobile web

The `mobile` project runs `@mobile` tests on Playwright's Pixel 7 emulation
(viewport, touch, user agent) and checks there is no horizontal overflow.
Emulation is not a real device: real iOS Safari and Android Chrome runs need a
device cloud (BrowserStack, Sauce Labs, AWS Device Farm). The same specs run
there through Playwright's connect options.

## Performance

`perf/summary-stream.k6.js` ramps virtual users against the SSE endpoint and
gates on p95 time to first token (`http_req_waiting`), p95 full stream
duration, stream completeness and error rate. Locally, 20 VUs for 20 s: 900
streams, p95 TTFT 5.4 ms, p95 stream 451 ms, 100% complete.

## Flakiness policy

1. One retry in CI. A pass on retry is reported as **flaky**, never as a plain pass.
2. Medic keeps a 10-run history (`.qe/history.json`); 2 flakes in that window
   → quarantine recommended in the report.
3. Quarantine means tagged and run in a separate non-blocking job, with an
   owner and a fix-by date: not deleted, not skipped forever.
4. The quality scan blocks the usual causes (sleeps, `networkidle`, forced
   clicks, CSS selectors) at review time.
