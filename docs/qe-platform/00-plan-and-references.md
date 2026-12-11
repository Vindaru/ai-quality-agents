# 0. Plan and references

## The plan

| Phase | Deliverable | Status |
|---|---|---|
| 0 | System under test: CareFlow (React SPA, Express REST API, Postgres, mock OIDC provider, SSE summary, analytics schema standing in for Snowflake) | done |
| 1 | Written requirements with Given / When / Then acceptance criteria and business rules | done |
| 2 | Playwright + TypeScript framework: locator registry, page objects, fixtures, saved auth state, OAuth client, zod schemas, SQL + warehouse adapters, data factory | done |
| 3 | Hand-written suites: API contract, OAuth/authorization boundaries, data integrity, network interception, sign-in, mobile, streaming | done |
| 4 | QA agents: Scribe, Forge, Medic, Herald | done |
| 5 | Dev agents: Atlas, Sentinel; Conductor orchestration | done |
| 6 | Reporting: Playwright HTML / JSON / JUnit, Herald's quality report and release gates, job summary | done |
| 7 | CI: GitHub Actions with a dev lane and a QA lane, Postgres service, artifacts, nightly full run | done |
| 8 | Performance: k6 load test for the streaming endpoint | done (run locally; not in CI yet) |
| 9 | AWS deployment | documented only, on purpose: [07-aws-deployment.md](07-aws-deployment.md) |

Next improvements, in order: shard the browser project in CI; run k6 nightly
against a deployed environment; add real-device mobile runs (BrowserStack or
AWS Device Farm); swap the mock IdP for Cognito or Entra ID in a shared
environment; point the warehouse adapter at a real Snowflake account; turn on
the LLM provider for Scribe's free-text rules and measure it with the Python
eval harness in this repo.

## Open-source projects used directly

| Project | Used for |
|---|---|
| [microsoft/playwright](https://github.com/microsoft/playwright) | test runner, browser automation, API testing (`APIRequestContext`), tracing, reporters |
| [Playwright test agents](https://playwright.dev/docs/test-agents) (planner, generator, healer; `npx playwright init-agents --loop=claude`) | interactive exploratory agents in `qe-platform/.claude/agents/`; also the model Scribe / Forge / Medic follow in CI |
| [microsoft/playwright-mcp](https://github.com/microsoft/playwright-mcp) | the MCP server those interactive agents drive the browser through (`qe-platform/.mcp.json`) |
| [panva/jose](https://github.com/panva/jose) | RS256 signing and JWKS in the mock IdP |
| [colinhacks/zod](https://github.com/colinhacks/zod) | response schemas in API tests |
| [brianc/node-postgres](https://github.com/brianc/node-postgres) | the app's data access and the tests' SQL checks |
| [grafana/k6](https://github.com/grafana/k6) | load test of the streaming endpoint |
| [anthropics/anthropic-sdk-typescript](https://github.com/anthropics/anthropic-sdk-typescript) | optional LLM mode for the agents (`QE_LLM_PROVIDER=anthropic`) |

## Projects and writing studied for patterns (no code copied)

- [qodetest/qstack](https://github.com/qodetest/qstack): LLM-driven selector repair with caching.
- [MyNameIsEdi/open-qa](https://github.com/MyNameIsEdi/open-qa): specialist agents that write, run, debug and heal Playwright tests.
- [Ministry of Testing: creating self-healing automated tests with AI and Playwright](https://www.ministryoftesting.com/insights/creating-self-healing-automated-tests-with-ai-and-playwright).
- [BrowserStack: what are Playwright test agents](https://www.browserstack.com/guide/playwright-agent).
- *Software Engineering at Google* (O'Reilly): test sizes, hermetic tests, flaky-test handling.
- Meta's published work on SapFix: automatically generated fixes are proposed to engineers for review, not merged on their own. Medic follows the same rule.

The activity and maintenance status of the two community repos was not
checked; they are listed as design references only.
