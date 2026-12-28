# 3. The agents

Six named agents in two lanes, plus an orchestrator. **Every change triggers
every agent; each one works only on its own part.** Atlas decides how wide
each part is.

| Lane | Agent | Input | Output | Fails the build when |
|---|---|---|---|---|
| dev | Atlas | git diff vs the base branch | `.qe/atlas.json`: components, Playwright projects and tags | never (it scopes, it does not judge) |
| dev | Sentinel | the code | `.qe/sentinel.json`: typecheck, unit, contract, diff review | any check fails |
| qa | Scribe | `requirements/*.md` | `.qe/plan.json`, `reports/qe/traceability.md` | a criterion is not in Given / When / Then form |
| qa | Forge | the plan | `qa/tests/generated/*.spec.ts`, `.qe/forge.json` | in CI: generated specs drifted from the plan |
| qa | Medic | Playwright JSON report, page snapshots, the specs | `.qe/medic.json`, `reports/qe/heal.patch`, `.qe/history.json` | never directly; it feeds Herald |
| qa | Herald | everything above | `reports/qe/quality-report.{md,html}`, `summary.json`, job summary | with `--enforce` / `--ci`: verdict is NO-GO |
| — | Conductor | CLI flags | runs stages 1–7 | Sentinel fails, NO-GO, Forge drift |

```
Conductor
 ├─ 1 Atlas      (dev)  what changed → what must run
 ├─ 2 Sentinel   (dev)  typecheck · unit · contract · diff review   ── fail fast ──► stop
 ├─ 3 Scribe     (qa)   requirements → plan + traceability
 ├─ 4 Forge      (qa)   plan → specs   (CI: --check, no writes)
 ├─ 5 Playwright        selected projects / tags
 ├─ 6 Medic      (qa)   triage · heal locator drift · file defects · flake history
 └─ 7 Herald     (qa)   report · gates · GO / GO WITH REVIEW / NO-GO
```

## Atlas: change-impact analysis (dev)

Maps each changed path to a component and a test scope:

| Path | Component | Scope |
|---|---|---|
| `app/server/idp.ts`, `auth.ts` | auth | every project |
| `app/server/schema.sql`, `db.ts` | database | every project |
| other `app/server/*` | api | every project (the UI depends on the API) |
| `app/web/*` | ui | chromium + mobile |
| `requirements/REQ-nnn*` | requirements | Scribe + Forge, tests tagged `@REQ-nnn` |
| `agents/qa/steps.ts` | agents | Forge, `@generated` tests |
| `qa/*`, `playwright.config.ts`, build files | tests / build | full suite |
| `*.md`, `docs/*` | docs | no tests |
| anything else | — | full suite (safe default) |

A tag selection only narrows the run when no application code changed. Runs
on `main` and the nightly schedule are always full regression. This is
**test impact analysis**, which large monorepos use to keep pre-merge CI fast
without skipping what a change can break.

## Sentinel: the build gate (dev)

1. **Typecheck**: `tsc --noEmit` over app, framework and agents.
2. **Unit tests**: `node --test` for business rules and agent logic (35 tests).
3. **Contract parity**: every `apiRouter.<method>(path)` in `api.ts` must be
   in `openapi.yaml` and vice versa. An undocumented endpoint or a documented
   but missing one fails.
4. **Diff review** on added lines only: possible secrets (AWS keys, private
   keys, API tokens) and focused tests (`test.only`) fail; SQL built from
   `req.*` fails; destructive migrations, debug output and new TODOs warn.

If Sentinel fails, Conductor stops: no browser minutes are spent on a broken build.

## Scribe: requirements → test plan (qa)

1. Parse each requirement: id, title, priority, surfaces, acceptance criteria
   (`AC-nnn.n Given …, when …, then ….`), business rules.
2. Split Given / Then into clauses on "and" (never inside quotes).
3. One **acceptance case** per criterion. Surface = `ui` if the Given has a
   signed-in user, else `api`.
4. **Derived cases** from business rules, using standard test-design techniques:

| Rule shape | Technique | Cases |
|---|---|---|
| "X must be between A and B." | boundary value analysis + type partition | A−1 reject, A accept, B accept, B+1 reject, A+0.5 reject |
| "X must be one of: …" | equivalence partitioning | every valid value; an unknown value, wrong case and empty rejected |
| "X must be at least N characters." / "An urgent request needs X of at least N characters." | boundary value analysis | N−1 reject, N accept (with the condition applied) |
| "Only members/reviewers can Y." | negative authorization | the other role gets 403 |
| anything else | — | listed as *informational* in the report, so nothing is silently dropped |

Current numbers: 4 requirements, 17 acceptance criteria, 10 rules → 36 cases
(17 acceptance, 8 boundary, 8 partition, 3 role), 3 informational rules.

**LLM mode** (`QE_LLM_PROVIDER=anthropic`): Scribe sends the informational
rules to Claude and saves the proposals to `.qe/plan.llm-suggestions.json`,
tagged `origin: llm`. They are not compiled until a person accepts them.

## Forge: the Playwright code agent (qa)

Forge compiles the plan into ordinary Playwright TypeScript, one spec per
requirement.

- **Step library** (`agents/qa/steps.ts`): regular expressions for Given /
  When / Then phrases, each bound to code that uses the framework's fixtures
  and page objects. The same idea as Cucumber step definitions, but the output
  is plain Playwright code a reviewer can read, with no runtime step matching.
- Each step declares the **fixtures** and **imports** it needs; Forge builds
  the test signature (`async ({ memberPage, data }) =>`) and the import block
  from them.
- Rule-derived cases compile through **field bindings** (`"estimated cost"` →
  `estimatedCost` on `POST /api/requests`) and **action bindings** (`"read the
  audit log"` → `GET /api/requests/:id/audit`).
- Every test gets tags (`@generated @REQ-101 @P1 @api @boundary`) and
  annotations (`requirement`, `case`, `source`), which Herald uses for traceability.
- A phrase with no binding becomes `test.fixme(true, "Forge: no step
  definition for: …")`: a visible, counted **coverage gap**, which fails the
  "requirement gaps" gate.
- **Deterministic**: the same plan always produces byte-identical files.
  `forge --check` (CI) fails on **drift**: a requirement changed without
  regenerating, or someone hand-edited a generated file.
- **LLM mode**: for each gap Forge asks Claude for a draft body and writes it
  to `qa/tests/drafts/`. CI does not run drafts; a person promotes a good one
  into a step definition.

Current numbers: 36/36 cases compiled, 0 gaps, 4 spec files.

## Medic: self-healing, driven by test quality (qa)

**1. Classify** every non-passing test from its error and page snapshot:

| Category | Signal | Action |
|---|---|---|
| locator-drift | locator not found (`<element(s) not found>`, or never resolved) | try to heal |
| product-defect | element / endpoint answered with the wrong value (`Expected … Received …`, locator resolved) | **never heal**; file a defect with expected vs received |
| environment | `ECONNREFUSED`, `net::ERR_*`, socket errors | re-run after recovery |
| timing | timeout with no clear cause | a person looks |
| flaky | failed, then passed on retry | record in history; quarantine at 2 flakes in 10 runs |

The order matters. Playwright's call log says "waiting for getBy…" for every
assertion, even when the element was found. Medic first checks whether the
element resolved; if it did and the value was wrong, the product is wrong.
(The first version of this rule got it backwards on a real run. A unit test
now pins the real Playwright 1.63 message.)

**2. Heal locator drift only when every gate passes:**

| Gate | Threshold | Why |
|---|---|---|
| Spec quality score | ≥ 70 | a brittle test (sleeps, CSS selectors, too few assertions) gets rewritten, not patched |
| Old name absent from the page snapshot | required | if it is still there, the cause is timing or visibility, not drift |
| Best candidate (same role) similarity | ≥ 0.40 | token Jaccard (60%) + normalised Levenshtein (40%) |
| Margin over the runner-up | ≥ 0.15 | no guessing between look-alikes |
| Registry entry | exactly one | locators live in one file; inline locators are not auto-healed |
| Verification | patched test passes 3/3 (`--repeat-each=3 --retries=0`) | otherwise the change is reverted |

The candidates come from Playwright's `error-context.md`, which holds an ARIA
snapshot of the page at the moment of failure (`- button "Send request"
[ref=e23]`). A heal is a **one-line change to `qa/src/locators.ts`**, written
to `reports/qe/heal.patch`. Medic never edits a spec and never changes an
assertion. One registry fix often heals many tests: in the UI-change
scenario, one entry fixed 7 failures across 3 spec files and 2 projects.

With an LLM enabled, Medic may ask the model to break a tie between
candidates; the answer still has to pass the 3/3 re-run.

**3. Test quality scan** (`agents/qa/quality.ts`), 100 minus penalties:
`waitForTimeout` −25, `test.only` −30, CSS/XPath locator −15, `force: true` −10,
`networkidle` −10, empty `test.skip()` −5, fewer assertions than tests −15,
no `@REQ` tag −10 (each rule counted at most twice). All suites currently score 100.

## Herald: reporting and the release decision (qa)

See [05-reporting.md](05-reporting.md).

## The interactive agents from Playwright

`npx playwright init-agents --loop=claude` generated
`qe-platform/.claude/agents/playwright-test-{planner,generator,healer}.md` and
`.mcp.json` (Playwright's test MCP server). Open `qe-platform/` in Claude Code
and ask, for example, "use the playwright-test-planner agent to explore the
review queue". They explore the live app from `qa/tests/ui/seed.spec.ts`.

How the two sets fit together:

| | Playwright's agents | Scribe / Forge / Medic |
|---|---|---|
| Driven by | a person, in an editor session | CI, on every change |
| Input | the running app (exploration) | written requirements (specification) |
| Output | plans in `specs/`, tests, fixes to review | deterministic specs, triage, patches, reports |
| Model | always an LLM | rules first; LLM optional and verified |
| Good for | exploratory testing, first drafts, debugging one failure | regression, traceability, release gates |

Regenerate the Playwright agent files after every Playwright upgrade
(`npx playwright init-agents --loop=claude`).

## Switching the LLM on

```bash
export QE_LLM_PROVIDER=anthropic           # default: mock (rules only)
export QE_LLM_MODEL=claude-opus-5-5        # default
ant auth login                             # or set ANTHROPIC_API_KEY
npm run agents -- --full
```

`agents/core/llm.ts` calls the Messages API through the official SDK with
server-side refusal fallback enabled. Model output is parsed as JSON, never
executed directly, and lands only in suggestion or draft files. Before turning
this on for real requirements, check what data leaves the network: the
requirements here are synthetic, and real specs or PHI need approval first.
