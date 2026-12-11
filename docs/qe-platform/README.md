# QE platform: end-to-end guide

How the CareFlow application and its agent-driven quality engineering platform
are built, set up, tested and reported, step by step. Code lives in
[`qe-platform/`](../../qe-platform/).

| # | Document | What it covers |
|---|---|---|
| 0 | [Plan and references](00-plan-and-references.md) | the build plan, the open-source repos and docs it uses |
| 1 | [Architecture](01-architecture.md) | the system under test, the platform, how data flows |
| 2 | [Build phases](02-build-phases.md) | how the product and the platform are developed, phase by phase, with commands |
| 3 | [Test agents](03-test-agents.md) | every agent: inputs, outputs, algorithm, gates; dev lane vs QA lane |
| 4 | [Test strategy and framework](04-test-strategy.md) | test sizes, conventions, data strategy, API / SQL / OAuth / AI / mobile / performance testing |
| 5 | [Reporting](05-reporting.md) | the reports, the release gates, sample reports from three scenarios |
| 6 | [CI/CD](06-ci-cd.md) | the GitHub Actions pipeline, sharding, nightly runs, artifacts |
| 7 | [AWS deployment (last phase)](07-aws-deployment.md) | the target cloud setup, done only after the E2E flow is solid |
| 8 | [Skills mapping](08-skills-mapping.md) | how each part maps to the role's required and preferred skills, with talking points |
| 9 | [Glossary](09-glossary.md) | the technical terms used throughout |

**One-paragraph pitch.** CareFlow is a healthcare prior-authorization app
(React SPA, REST API, Postgres, OIDC login, a streaming AI summary). Around it
sits a greenfield Playwright + TypeScript framework and six named agents that
run on every change. Dev agents check impact and the build. QA agents turn
written requirements into a traceable test plan, compile it into Playwright
specs, run them, triage every failure, heal locator drift without ever hiding a
real defect, and publish a release decision with explicit gates. The whole loop
is deterministic and offline by default; an LLM can be switched on for the
parts rules cannot do, and its output is always verified and reviewed.

## Results at the time of writing

| Scenario | Tests | Outcome | Release decision |
|---|---|---|---|
| Clean run (`--full`) | 73 (3 setup, 25 API/security/DB, 44 UI + generated, 1 mobile) | 73/73 passed in ~9 s | GO |
| UI copy change (`--simulate=ui-change`) | 73 | 7 failed, one root cause; Medic healed one registry entry, verified 3/3 | GO WITH REVIEW |
| Product bug (`--simulate=product-bug`) | 73 | 1 failed; Medic classified it as a product defect and refused to heal it | NO-GO |
| Unit tests | 35 | business rules + agent logic | pass |
| k6, 20 VUs × 20 s on the SSE endpoint | 900 streams | p95 time to first token 5.4 ms, p95 full stream 451 ms, 100% complete, 0% errors | thresholds pass |

Sample reports: [`sample-reports/`](sample-reports/).
