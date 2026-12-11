# 9. Glossary

| Term | Meaning here |
|---|---|
| Acceptance criterion (AC) | A testable condition of a requirement, written Given / When / Then |
| Action binding / field binding | Forge's map from words in a rule ("estimated cost", "read the audit log") to an API call |
| ARIA snapshot | Playwright's YAML outline of the page's accessibility tree; Medic reads it from `error-context.md` |
| BFF (backend for frontend) | The server runs the OAuth flow and keeps tokens; the browser only gets an httpOnly session cookie |
| Boundary value analysis | Testing at and just outside the edges of a range (min−1, min, max, max+1) |
| Change impact analysis / test impact analysis | Choosing which tests to run from what changed (Atlas) |
| Contract test | Checks that the implementation and its published contract (OpenAPI, response schema) agree |
| Coverage gap | A requirement phrase with no step definition; Forge emits `test.fixme` and Herald fails a gate |
| Drift (generated code) | Generated specs no longer match what the plan produces; `forge --check` fails |
| Equivalence partitioning | Splitting inputs into classes that should behave the same and testing one value from each |
| Fixture (Playwright) | Set-up and teardown injected into tests by name; worker-scoped fixtures are shared within a worker |
| Flaky test | Passes and fails on the same code; here: failed, then passed on retry |
| Hermetic test | Depends only on what it creates itself (its own data, a fresh DB) |
| IDOR | Insecure direct object reference: reading someone else's record by changing its id |
| JWKS | JSON Web Key Set: the public keys used to verify signed tokens |
| Locator drift | The element a test targets changed (label, role, test id) while behaviour stayed the same |
| Locator registry | One file holding every locator, so a UI change is a one-line fix (`qa/src/locators.ts`) |
| Page object model (POM) | Classes that expose what a user does on a page and hide how elements are found |
| PKCE | Proof Key for Code Exchange: binds the authorization code to the client that asked for it (S256 = SHA-256) |
| Problem details (RFC 9457) | The standard JSON error shape: type, title, status, detail (+ field errors) |
| Quarantine | Running a known-flaky test outside the blocking gate, with an owner, until it is fixed |
| Release gate | A named threshold that must hold for a GO decision |
| Self-healing | Automatically repairing a broken test; here limited to verified locator drift, as a reviewed patch |
| Server-sent events (SSE) | One-way HTTP streaming (`text/event-stream`), as LLM APIs use for tokens |
| Shard | One slice of a test suite run on its own machine; results are merged afterwards |
| Step definition | Code bound to a natural-language step phrase (Forge's `steps.ts`) |
| storageState | Playwright's saved cookies and local storage; reusing it skips the login screen |
| Time to first token (TTFT) | How long until the first streamed token arrives; measured as `http_req_waiting` in k6 |
| Trace (Playwright) | A recording of a test: DOM snapshots, network, console, actions; opened with `show-trace` |
| Traceability matrix | Requirement → criterion / rule → test case → result |
| Web-first assertion | An assertion that retries until it passes or times out (`expect(locator).toHaveText()`) |
