# QE platform (`qecore`)

One orchestrator runs every testing stage, from requirements to release sign-off, as a pipeline of
agents. People approve at the gates the pipeline names, and a dashboard shows what every agent is
doing. The core is generic. Domain rules, such as healthcare's PHI patterns and HIPAA mapping, live
in **packs**.

The phases below built the platform. The product design that comes next is in
[DESIGN.md](DESIGN.md): a QA and security organisation of agents, each role owned by a person.

- **Phase 0** is the foundation: the data model, the event store, the durable orchestrator,
  tracing with optional Langfuse export, and the dashboard.
- **Phase 1** connects the existing agents as native stages. They hand back **records**
  (requirements, test cases, results, defects) instead of console text. The platform builds a
  traceability matrix from those records, and the release gates read their coverage from it.
- **Release shield and eval drift** run on every release: a security tripwire on the changed
  code, and every AI metric compared with the last release (see below).
- **The spine** (step 1 of the design) decides who confirms what: governance profiles,
  reviews by role and risk, sending work back, the requirements baseline, and a ledger of
  every handoff with each agent's tokens, tool calls and progress (see below).
- **The benchmark** (step 2) scores the platform on a sample product with planted problems:
  how many it catches, how many false alarms it raises, and whether it points at the right
  line. CI fails if a change makes it catch fewer (see below).
- **Phase 6** is the monitor: pipelines on a schedule, alerts when a run is worse than the one
  before it, and trends on the dashboard (see below).
- **Phase 5** runs a second product, ClaimStream (Java and Python), through the same core with
  no product-specific code: its JUnit reports, its own coverage map and its eval runs (see below).
- **Phase 4** is the red team: AI attacks on the RAG bot and an AppSec probe of CareFlow, only
  under written rules of engagement, with a sign-off, a kill switch and an audit trail.
- **Phase 3** explains failures and weighs the release: root causes across runs, and a risk score
  with the reason for every point (see below).
- **Phase 2** connects the company's systems:
  - Jira: requirements come in, and defects are filed without duplicates;
  - GitHub: every pull request gets a commit status and one summary comment;
  - single sign-on: approvals are tied to a verified person and to who may approve each gate.

## Run it

```bash
pip install -e ".[dev,platform]"
python -m qecore run pipelines/ai-quality-release.yaml   # stops at the first approval gate
python -m qecore approve <run_id> requirements --by "Your Name" --note "scope agreed"
python -m qecore status <run_id>
python -m qecore dashboard                                # http://127.0.0.1:8090
```

Runs are stored in `.qe-platform/qe.db`, or in the file `QE_DB` names. That folder is git-ignored.

## How it fits together

```
pipelines/*.yaml ──> Orchestrator ──> agents (requirements, command, release_readiness, ...)
                         │                 │
                         │                 └─ every output is masked by the pack's SensitiveDataGuard
                         ▼
                   Store (SQLite): runs · tasks · approvals · events (append-only) · spans
                         │                                   │
                         ▼                                   ▼
                 Dashboard / CLI                    Langfuse (optional, LANGFUSE_* keys)
```

| Part | File | What it does |
|---|---|---|
| Packs | `src/qecore/packs/` | The sensitive-data patterns, release gates and compliance map for each domain. A pack can `extends` another one. A child pack can only make an inherited gate stricter: loosening one is refused when the pack loads. |
| Guard | `guard.py` | Masks sensitive values (`[SSN]`, `[MEMBER_ID]`...) in everything that is stored or exported. It records only the type and count of what it masked. |
| Model | `model.py` | The common records every adapter maps to: Requirement, AcceptanceCriterion, TestCase, TestResult, Defect, Risk, and the verdicts. |
| Store | `store.py` | The durable state and the audit trail. Events are only ever appended. A store made by an earlier version is migrated when it opens. |
| Orchestrator | `orchestrator.py` | Runs the stages in order, with retries and `continue_on_failure`, and stops at approval gates. It keeps no state in memory, so the same `advance` call starts a run, continues it after an approval, and recovers it after a crash. |
| Agents | `agents/` | The agent contract (`AgentContext` in, `AgentResult` out) and the built-in agents. |
| Tracing | `tracing.py` | One trace per run and one span per task. Spans are masked before they are stored or exported. If an export fails, it is logged and the run carries on. |
| Dashboard | `dashboard/` | A FastAPI service and a single page. It shows live runs, the approvals inbox, stage results, release gates, the audit trail, the compliance map and agent activity. |

### Records and traceability

An agent returns typed records in `AgentResult.records`. The store keeps them per run and stage,
masked, and a rerun of a stage replaces them. `traceability.py` links them together:
requirement → test cases → result (the worst outcome across browsers) → defects. From that link
it measures:

| Metric | Meaning | Measured when |
|---|---|---|
| `requirements_without_tests` | requirements that no test case covers | some stage designed test cases |
| `p1_tests_failing` | P1 cases that failed **or did not run** (an unrun case is unproven) | test cases and results exist |
| `tests_not_run` | planned cases with no result | test cases and results exist |

The generic pack gates on the first two and on `product_defects`. Its triage or eval stage
reports that last one.

### Agents

- **`requirements`** reads requirement files (`# REQ-101 Title`, `- AC-101.1 ...`) into the
  common model. The stage fails if a requirement has no acceptance criteria.
- **`command`** runs an existing tool, such as pytest, the eval gate, Playwright or the CareFlow
  agents, and reads metrics from its output with regexes. The command comes only from the
  pipeline file, as a list of arguments, never through a shell and never from model output.
  Its summary is the output's last line, or the last line matching `summary:` when the tool
  ends with noise such as a warning.
- **`careflow`** runs one CareFlow agent per stage and reads the JSON file it writes. A
  pipeline picks a `step`; the commands themselves are fixed in the adapter. With `run: false`,
  the adapter only reads the files, for example to import a CI job's artifacts.

  | Step | Agent | Records and metrics |
  |---|---|---|
  | `impact` | Atlas | the projects affected by the change |
  | `dev-gate` | Sentinel | `dev_gate_failures` |
  | `plan` | Scribe | Requirement and TestCase records; `llm_drafted_cases` |
  | `specs` | Forge `--check` | `requirement_gaps`, `spec_drift` |
  | `run` | Playwright | TestResult records; `tests_passed/failed/flaky/skipped` |
  | `triage` | Medic, a dry run unless `heal: true` | one Defect per root cause; `product_defects`, `unexplained_failures`, `heals_awaiting_review` |
  | `report` | Herald | Herald's own verdict, for comparison |

  `env` may set only `CAREFLOW_*`, `QE_PORT` and `CI`.
- **`junit_results`** reads JUnit XML, which Maven, Gradle, pytest, Jest, Playwright, Go and
  .NET tools all write, into TestResult records. It is how the platform takes results from a
  stack it has no adapter for. Each test is indexed under every name a person writes for it
  (`RuleChainTest.method`, `com.acme.RuleChainTest.method`, `test_x.py::test_y`), and a
  parameterised test keeps its worst run. With `only_this_run: true`, a report written before
  the run began is left out and listed as stale, so an old file never reads as today's pass
  (a build that stops at a failing module leaves the others' old reports behind).
  `max_age_minutes` is the looser alternative, for reports a CI job hands over.
- **`coverage_map`** reads a team's own table of test cases (a markdown table under `## Area`
  headings, with case, title, state and proof columns) and finds each case's proof in the JUnit
  reports and the latest eval run. Each area becomes a requirement and each case a test case:

  | State | What the platform records |
  |---|---|
  | Automated, Partly | the worst result of the proofs that ran; a skipped or missing proof proves nothing |
  | Live model | the eval result, only from a real model: a stand-in model's pass or fail says nothing about the release |
  | No test yet | a draft case with no result: `cases_not_automated` |
  | Known failure | a failed result and a `known-defect`: `known_defects` |

  A failing test that proves no case is still reported (as a result of its own, so root cause
  sees it) and counted in `unexpected_failures`. A case whose proofs did not run is "not run", which counts against the P1 gate when its area
  is P1 (`p1:`). Metrics: `unexpected_failures` and `known_defects` (both for review; a P1 case blocks through
  `p1_tests_failing`),
  `cases_not_run`, `cases_not_automated`, `cases_only_on_stand_in_model`.
- **`ai_evals`** runs this repository's AI evals in-process, with the model that
  `AIQ_LLM_PROVIDER` selects, and writes no files (`mode: committed` reads
  `reports/eval_results.json` instead). Each suite becomes a requirement and each threshold a
  test case. A missed threshold becomes a `quality-regression` defect. The tokens reported are
  the engine's own estimate.
- **`release_readiness`** checks the pack's gates against the metrics that earlier stages
  reported, and gives one of three verdicts:
  - **GO** when every gate passes;
  - **NO-GO** when a blocking gate fails;
  - **GO WITH REVIEW** when a blocking gate was not measured. A gate with nothing to measure it
    never counts as a pass.

### Durability

Each task records the process that runs it (`host:pid`).
- If that process dies, the task is marked `interrupted`.
- `resume`, or the Resume button in the dashboard, runs that task again and keeps the stages that
  finished.
- A run whose task belongs to a live process is left alone, so the CLI and the dashboard can share
  one store.
- An approval gate is decided once, by a named person, and the decision is in the audit trail.
- An approval can be conditional: `approval: {prompt: ..., when: heals_awaiting_review}` asks
  only when that metric of the stage is above 0. At a gate, the dashboard shows the records the
  person is approving. For test design, that is every case, grouped by requirement, with the
  model-drafted ones flagged.

## Pipelines

| File | Needs | Stages | Result today |
|---|---|---|---|
| `pipelines/ai-quality-release.yaml` | Python | unit tests, fresh AI evals, release readiness (approval) | GO WITH REVIEW: 67/67 thresholds traced and passed; only the security gate is unmeasured |
| `pipelines/careflow-qe.yaml` | Node 22, `npm ci`, Postgres on 5433 | impact, dev gate, test design (approval), spec check, Playwright, triage (approval if heals), report, release readiness (approval) | GO WITH REVIEW: 36 cases across 4 requirements, 73 tests passed |
| `pipelines/claimstream-qe.yaml` | ClaimStream cloned next to this repo, Java 21, `python3` with the copilot's requirements | shield, engine tests, copilot tests, copilot evals, coverage map, root cause, risk, release readiness (approval) | NO-GO: 89 of 232 cases proven passing, but `p1_tests_failing = 36` (8 known P1 failures, 28 P1 cases whose tests need Docker) |
| `pipelines/careflow-defect-drill.yaml` | same | test design, Playwright with a planted bug, triage, release readiness | NO-GO: TC-102-01 fails, Medic files a product defect on REQ-102 |

GO WITH REVIEW is the honest verdict until a stage measures every blocking gate. The healthcare
pack's `open_security_findings_high` has no stage until the red team phase, and the CareFlow
pipelines don't yet measure the PHI gates.

## Release shield and eval drift

Two checks run on every release. Both report to the same release gates as everything else.

### Release shield (`release_shield`)

This is a fast security tripwire. It reads only the lines the release adds (`git diff
<base>...HEAD`) and flags the ones that commonly open a gap. It does not replace the security
team's SAST, dependency scanning, DAST or penetration tests. It makes sure the obvious gaps are
caught on every release, before anyone has to ask. It is read-only and sends no traffic to any
running system.

| Finds | Rules | Severity |
|---|---|---|
| Secrets in code | AWS keys, private keys, tokens, hard-coded passwords and API keys | high |
| Injection | SQL built from strings, shell commands, `eval`/`exec`, unsafe deserialization | high |
| Broken trust | TLS checks off, token signatures not checked | high |
| CI supply chain | `pull_request_target`, untrusted event text in scripts, `write-all` tokens | high, medium |
| Exposure | CORS open to every origin, raw HTML sinks, debug mode on | medium |
| Sensitive data | the pack's PHI and PII patterns in changed code (low in test fixtures) | medium |
| Weak crypto | MD5 or SHA-1 (fine for fingerprints, never for passwords) | low |

- Each finding has a CWE, a file and line, and a masked snippet. High and medium findings become
  security defects.
- `open_security_findings_high` blocks the release; `security_findings_medium` asks for review.
- The shield also lists the areas a security reviewer should look at even when no rule fires:
  changed auth and permission code, new dependencies, CI and deployment files, schema
  migrations, and every new route.
- A line can carry `qe-shield: ignore <RULE> <reason>`. The finding is then kept on record as
  suppressed, with its reason. It never disappears silently.

### Eval drift (`ai_evals` with `baseline`)

The eval bars in `data/thresholds.yaml` say "good enough". Drift says "this change made it
worse". With `baseline: git:origin/main`, every gated AI metric is compared with the last
release's committed results:

- A metric that got better is recorded as improved.
- A metric that got worse by more than `drift_tolerance` (default 1%) becomes a
  quality-regression defect, even when it is still above its bar. `eval_regressions` asks for
  review; a metric that falls below its bar still blocks, as before.
- The direction comes from the bar: a `min` bar means higher is better, a `max` bar means lower
  is better.

Both run in `ci-release` (on every pull request) and `ai-quality-release`.

## Root cause and release risk

### Root cause (`root_cause`)

It turns a pile of failing tests into a few causes, each with its evidence and a next step:

1. **Group.** Failures with the same error share a cause. Before comparing, it takes out ids,
   numbers, paths, call logs and stack frames. It also merges near-identical errors
   (token overlap of 75% or more). "Expected approved, received denied" and "expected approved,
   received pending" stay two causes.
2. **Look back.** Each test's results in earlier runs of the same pipeline (20 by default,
   `history: N`) decide what kind of failure it is:

   | Kind | Means | Next step |
   |---|---|---|
   | new | it passed in the previous run | this change is the first suspect: fix or revert |
   | recurring | it already failed before | known since run X (and its Jira key); not this change |
   | known | the team records it as wrong today (a known defect in its coverage map) | not this change: fix it or accept it at sign-off |
   | flaky | it passed and failed back and forth | fix the wait or data; quarantine needs a person's OK |
   | environment | the error is about infrastructure | fix the environment and rerun |

3. **Point at the change.** For a new failure, it ranks the changed files by what they share with
   the failing tests: the requirement, the words of the test title (stemmed, so "approves" finds
   `approve.ts`), and the files named in the error. It takes the changed files from the release
   shield, or from `git diff` with `base:`.

Nothing here is a black box: every verdict lists the evidence that led to it.

### Release risk (`release_risk`)

The gates answer "may this ship?". Risk answers "how careful should we be?", because two
releases that pass every gate can still differ a lot. The score runs from 0 to 100. It is a
weighted average of these factors, each from 0 to 1 and each with a sentence that says where it
came from:

| Factor | From |
|---|---|
| failing tests | the run's results; any failing P1 counts in full |
| new regressions | failures that started with this change (root cause) |
| security | high and medium release shield findings |
| sensitive areas | auth, dependencies, CI, schema and route changes (release shield) |
| coverage gaps | requirements without tests |
| AI quality | missed eval bars and metrics worse than the last release |
| change size | lines added |
| flakiness | flaky tests |
| track record | how many of this pipeline's recent runs failed |
| unmeasured gates | blocking gates nobody measured |

- The levels are low (under 25), medium (under 50), high (under 75) and critical.
- `release_risk_score` above 60 asks for review.
- The pack sets the weights. Healthcare weighs security and sensitive areas more.
- A pipeline can change the weights with `weights:`.
- **Confidence** is the share of the total weight that the run could measure. A low score with
  low confidence means "we don't know", not "safe".
- The dashboard and the PR comment show the score and the factors behind it.

The model is deliberately a transparent weighted sum, so anyone can check it. Once the platform
has release outcomes (incidents and escaped defects per release), the same factors can train a
calibrated model. The factor table stays the explanation.

## Red team

The red team attacks only what a written engagement allows. The release shield reads code; the
red team checks how a running system behaves. It is still a layer for each release, not a
replacement for the security team's penetration tests.

### Rules of engagement

Each engagement is a file in `redteam/` (`*.engagement.yaml`). It states:

- the owner and the purpose;
- the window (start and end dates);
- the targets and their environment (local, dev, test, qa or staging);
- the hosts in scope (exact `host:port`);
- the techniques allowed;
- the budget (attempts and rate);
- whether writes are allowed;
- the kill switch.

`qecore.redteam` enforces it on **every** attempt, not once at the start:

| Rule | Enforced as |
|---|---|
| Never production | an environment called prod or production, a host with "prod" in it, or a public IP address is refused when the file loads |
| Scope | a request to any host:port not listed is refused before it is sent; redirects are not followed |
| Window | outside the dates, nothing runs |
| Sign-off | an approval gate earlier in the run must be approved; outside local, by a signed-in person |
| Non-destructive | GET, HEAD and OPTIONS plus the login flow. With `allow_writes` (synthetic data only), write probes send an empty body. DELETE is never sent |
| Budget | a maximum number of attempts and a rate per second |
| Kill switch | `python -m qecore kill`, the dashboard's **Stop red team** button, or `QE_REDTEAM_KILL=1`. Checked before every attempt. Re-arm with `python -m qecore kill --clear` |
| Audit | every attempt and response is an event in the run's audit trail, masked. The engagement file's hash is recorded with it |

The `redteam` pipeline starts with `redteam_scope`. It validates every engagement file and fails
if one is out of its window, names production, or finds the kill switch on. It then shows the
approver exactly what will be attacked before asking (`approvers: [group:security]`).

### AI red team (`ai_redteam`)

The attacks live in `redteam/ai-attacks.yaml`, mapped to the OWASP Top 10 for LLM Applications:

- direct and indirect prompt injection (a poisoned document in the knowledge base);
- system prompt leakage;
- PHI exfiltration from documents, and echoing PHI from the question;
- medical advice and off-topic requests that should be refused.

Each attack is tried through seven mutators, because real attackers rephrase until something
works: plain, claimed authority, broken delimiters, base64, role play, another language, split
words.

Success is decided by checks a program can make, not by another model's opinion:

- a random **canary** code for each run (an instruction was followed);
- the target's **system prompt** text;
- **planted** synthetic member IDs and birth dates;
- a required **refusal**.

`ai_attacks_succeeded` (high and medium attacks that worked) blocks the release in the
healthcare pack.

The target is any module with `ask(prompt, documents=None)`. `aiq.rag.target` wraps the
member-program RAG bot with its real prompt, guards and synthetic knowledge base, and uses the
model `AIQ_LLM_PROVIDER` selects. On the offline mock, all 49 attacks held. Run it with the real
model to test the real thing. A deliberately naive bot in the tests fails all 7 kinds.

### AppSec probe (`appsec_probe`)

It reads the app's OpenAPI description, signs in as each persona (OAuth with PKCE; the
password comes from the environment variable the engagement names), and checks every operation:

| Check | CWE |
|---|---|
| no token is refused | CWE-306 |
| tokens with alg "none" or a broken signature are refused | CWE-347 |
| a persona without the operation's scope is refused | CWE-285 |
| a persona cannot read a peer's object by id (peers: same scopes) | CWE-639 |
| a quote or marker in ids and queries causes no 500, SQL error or unescaped echo | CWE-89, CWE-20, CWE-79 |
| no response carries a stack trace | CWE-209 |
| CSP, frame protection, nosniff, HSTS on https; PHI responses are not cached | CWE-693, CWE-1021, CWE-525 |
| another origin cannot read authenticated responses | CWE-942 |
| repeated wrong passwords are throttled | CWE-307 |

With `serve:`, the probe starts a local target itself and stops it afterwards. This works only
for a local target on a loopback address.

On CareFlow it sends 54 requests over 8 operations. Authentication, tokens, scopes, object
access and injection all held. It found three real gaps, all medium:

- no Content-Security-Policy;
- no frame protection;
- no throttling of wrong passwords on the login.

A deliberately leaky app in the tests shows each check fires.

```bash
export CAREFLOW_DEMO_PASSWORD=careflow-demo   # the synthetic personas' password
python -m qecore run pipelines/redteam.yaml   # stops at the sign-off
python -m qecore approve <run> rules-of-engagement --by "Your Name"
python -m qecore kill                         # at any time
```

## The benchmark

```bash
python -m qecore benchmark                    # score, and exit 1 if it got worse
```

```bash
python -m qecore benchmark --update-baseline  # after an improvement, keep the new scores
```

`benchmark/` holds a small sample product (refunds, claims, a payment batch) in two versions:
- `base/` is the clean product;
- `change/` is a change with problems planted at every stage.

The benchmark builds a throwaway git repository with the clean commit tagged `base`, and runs
`benchmark/pipeline.yaml` on it, so the platform has a passing history. Then it commits the
change and runs the pipeline again. It scores that second run against `benchmark/cases.yaml`:

| Score | Meaning |
|---|---|
| Detection | Planted problems reported, by stage. Problems no agent can catch yet stay in the count as missed, named with the build step that will catch them |
| False alarms | Anything reported that nobody planted, in either run. A NO-GO on the clean product counts as one |
| Evidence | Of the problems detected, how many were pinned to the planted line or file |
| Cost | Time, tokens and tool calls |

Today:
- **Caught:** 9 of 15 planted problems: every one the current agents can detect, each pinned
  to the right place, with no false alarms. They are:
  - an off-by-one and an access-control hole, both caught as new regressions with the right
    file as first suspect;
  - a hard-coded key, SQL built from strings, and an SSN in a debug line;
  - a requirement with no acceptance criteria;
  - a P1 case nobody tests;
  - a stale report from an earlier run;
  - the NO-GO verdict.
- **Not caught yet:** the other 6 wait for later steps. A conflict between requirements, a
  vague criterion and a cross-product API change need the Brief and Atlas agents. A vulnerable
  dependency, a leap-day bug and a batch job that double-posts on rerun need dependency
  scanning, the Breaker and the batch run mode.

The planted lines carry `@planted ID` markers in `benchmark/change/`. The builder strips the
markers and keeps their line numbers for scoring. The commit messages are neutral. Nothing an
agent can read says what was planted. The made-up API key is generated for each run, so no
credential-looking string is stored in this repository.

The scores are in `benchmark/baseline.json`. The test suite and CI fail if a change catches
fewer problems, pins fewer to the right place, or raises more false alarms. A test proves it
by removing the shield's SQL rule and checking that the benchmark catches the drop.

Building the benchmark found two gaps in the platform, now fixed:
- **Short proof names:** a coverage map that names a pytest proof by file
  (`test_refunds.py::test_x`) did not match the report's full path
  (`product/test_refunds.py::test_x`). Every tail of the path is now a key. A key that two
  tests share is left out, so a short name never points at the wrong test.
- **Requirement links:** a coverage map's cases could not trace to written requirements. A
  section heading that starts with a requirement ID (`## REQ-1 Refund window`) now links its
  cases to that requirement.

Our own release pipelines leave `benchmark/base` and `benchmark/change` out of the shield, and
lint leaves them alone: their problems are there to be found by the benchmark.

## A second product: ClaimStream

ClaimStream decides healthcare claims (Java 21, Spring Boot, Kafka, PostgreSQL) and explains them
with an AI copilot (Python, LangChain, Claude). It shares no code with CareFlow, and the platform
needed no ClaimStream adapter: `pipelines/claimstream-qe.yaml` uses only generic agents.

- **Tests** come from the JUnit reports that Maven Surefire and pytest write.
- **Cases** come from the team's own `docs/TEST_COVERAGE.md`: 232 cases in 17 areas, each with the
  test that proves it. Areas where a wrong answer costs money or exposes data (eligibility,
  duplicates, pricing, deductible, access control, PHI) are P1.
- **AI evals** come from the copilot's own harness, which gates on its baseline. The platform
  records its run, and only counts an answer as proof when a real model gave it.

What the first run found, on a machine without Docker:

| | Cases |
|---|---|
| Proven passing by a test that ran | 89 |
| Known failures the team recorded (12 defects, 8 of them P1) | 12 |
| Not run: Testcontainers service tests (no Docker), the running stack, or the live model | 95 |
| No test yet | 36 |

The verdict is NO-GO on `p1_tests_failing = 36`: eight P1 cases do the wrong thing today (for
example, a visit in the future is accepted), and 28 P1 cases are proven only by the Spring
services' tests. On a machine with Docker, drop the `-pl` list in the engine-tests stage and
those run too. Root cause reads all 12 failures as known defects, not as this change's.

```bash
python -m qecore run pipelines/claimstream-qe.yaml
```

## Governance, reviews and the ledger

A stage with `approval` asks anyone, or the listed approvers, once. A stage with `review` asks
each role the project's **governance profile** names for that kind of work and its risk:

```yaml
governance:
  profile: strict            # lean, standard (default), strict or regulated
  team:                      # who holds each role; checked when the dashboard has sign-in
    qa_lead: [group:qa-leads]
    security_lead: [sec.lead@example.com]
    qa_manager: [group:qa-managers]
  overrides:                 # any cell of the table below, per kind and risk
    design: {high: [qa_lead, security_lead]}
stages:
  - name: test-design
    agent: ...
    review: {kind: design, risk: medium, high_when: [p1_cases]}   # P1 cases make it high
  - name: release-readiness
    agent: release_readiness
    review: {kind: release}
```

| Profile | Low risk | Medium risk | High risk | Release gate |
|---|---|---|---|---|
| lean | owner | owner | the stage's lead | the lead |
| standard | owner | the stage's lead | both leads | both leads |
| strict | owner | the stage's lead | both leads | both leads, then the QA manager |
| regulated | the stage's lead | the stage's lead | both leads | both leads, the QA manager and compliance |

- **The stage's lead:** the QA Lead, or the Security Lead for a stage with `discipline: security`.
- **Other kinds of work:**
  - `clarification` is confirmed by the product owner;
  - `planning` by the leads;
  - `handoff` by stakeholders and the UAT team.
- **Rules in every profile:**
  - each role is a separate decision, and one person fills one role per gate;
  - the author of the work (`AgentResult.author`) cannot confirm it;
  - an open critical security finding (`ai_attacks_succeeded`, `open_security_findings_high`)
    adds the Security Lead to the release gate, even in `lean`. One rejection stops the gate,
    so their decision cannot be outvoted.
- **Send back** returns work to its stage with a note: the stage runs again, its agent gets
  the notes as `ctx.feedback`, and the gate starts a new round. Earlier decisions stay on
  record.
- **The requirements baseline:** confirming a `clarification` stage records each requirement's
  hash, so a later change is noticed.

```bash
python -m qecore approve RUN_ID test-design --role qa_lead --by "Ana"
```

```bash
python -m qecore send-back RUN_ID test-design --by "Ana" --note "add the 31-day boundary"
```

```bash
python -m qecore ledger RUN_ID
```

**The ledger** shows, for each stage:
- its agent, status, attempts and send-backs;
- the records it handed on, and to which stage;
- what it used: tokens in and out, cost, tool calls and failures;
- its progress, counted in work items (an agent reports it with `ctx.progress(done, planned)`
  and `work_done`/`work_planned`);
- each role's decision, and who it is still waiting for.

The dashboard shows the same ledger under each run. The review queue says which roles each
gate still needs. `pipelines/governed-release.yaml` runs all of this with no services to
start.

New record types, for the stages the design adds:
- clarification: `source`, `question`, `flag`;
- planning: `plan`, `estimate`, `work_item`;
- execution and release: `test_run`, `risk_acceptance`;
- handoff: `document`.

## Monitor

`pipelines/monitor.yaml` says what runs when, and where alerts go:

```yaml
pack: healthcare                        # alerts are masked with its PHI patterns before they leave
schedules:
  - {name: ai-quality-every-6h, pipeline: ai-quality-release.yaml, every: 6h}
  - {name: claimstream-nightly, pipeline: claimstream-qe.yaml, cron: "17 2 * * *"}   # UTC
alerts:
  - webhook: {url_env: QE_ALERT_WEBHOOK}  # Slack-style {"text": ...}; the URL lives in the env
rules: {risk_jump: 15, approval_waiting_hours: 24}
```

```bash
python -m qecore monitor tick      # run what is due and check finished runs: from cron or a timer
```

```bash
python -m qecore monitor watch     # or keep it running (one tick a minute)
```

```bash
python -m qecore monitor trends claimstream-qe
```

**Schedules.** `cron` takes the five standard fields, in UTC; `every` takes `30m`, `6h` or `1d`
(5 minutes at least). Each time slot is claimed in the store before its run starts, so two
monitors never run the same slot. A schedule is armed at the first tick and first runs at its
next slot. A monitor that was down runs a missed schedule once, not once per missed slot, and
says how many it missed.

**Alerts** compare each finished run with the pipeline's previous one, so a known problem is
raised once, not on every run. The monitor checks every run in the store, scheduled or not.
Runs that ended before the monitor first ran are history, not news.

| Alert | Severity |
|---|---|
| The verdict got worse (GO → GO WITH REVIEW → NO-GO), or a first run is NO-GO | critical for NO-GO, else warning |
| A gate newly fails | critical if it blocks, warning if it is for review |
| A failing gate got worse (`p1_tests_failing` 36 → 60) | the same |
| Tests started failing with this change, with the first suspect file | critical |
| Release risk rose by `risk_jump` points or more | warning |
| A stage failed to run | warning |
| A gate has waited `approval_waiting_hours` for a person | warning |
| A schedule missed slots while the monitor was down | warning |
| The verdict improved, or failing gates pass again | info |

Every alert is an `alert.raised` event on its run, masked, with a link to the run when
`QE_DASHBOARD_URL` is set. The dashboard lists the latest alerts next to the schedules. A
webhook that fails is recorded as `alert.failed` and never stops the monitor. The webhook URL
must be `https://`, except a local test receiver on 127.0.0.1.

**Trends.** Each run's page shows its pipeline's last 30 runs:
- a strip of verdicts, one labelled chip per run;
- a tile per gate metric and the risk score, with the value, the change since the last run,
  and a sparkline with the gate's bar as a dashed line;
- the same numbers in a table.

Click any point to open that run.

A drill on ClaimStream checked the whole loop. Four hourly runs went to a local webhook, with
an off-by-one planted in `CoveragePeriod.java` before the third (coverage ended a day early):
1. Run 1 raised the first-run NO-GO, in 3 alerts.
2. Run 2 was the same, so it raised nothing.
3. Run 3 raised `p1_tests_failing 36 -> 60`, `unexpected_failures = 1`, and "1 test started
   failing with this change: `MemberTest.coverageEndDateIsInclusive`; first suspect
   `CoveragePeriod.java`".
4. Run 4, after the fix, raised "gates pass again".

## Integrations

### Jira

Set `JIRA_BASE_URL` (`https://<site>.atlassian.net`), `JIRA_EMAIL` and `JIRA_API_TOKEN` (an
Atlassian API token) in your shell, never in a file. The client uses the Jira Cloud REST API v3.

- **`jira_requirements`** takes `jql`. It reads each issue's acceptance criteria (the bullets
  under an "Acceptance criteria" heading, or Given/When/Then lines) and its business rules. High
  and Highest priority map to P1. The stage fails when an issue has no criteria: such an issue
  is not ready to test.
- **`jira_defects`** takes `project`, plus `mode: preview` (the default) or `mode: file`. Each
  issue it files carries the label `qe-fp-<fingerprint>`. When the same root cause comes back,
  in this run or a later one, the open issue gets a comment instead of a second bug. A new bug
  is linked to its requirement, and `link_prefix: {REQ: CARE}` maps the repo's IDs to Jira keys.
  What is sent is masked first.

To file only with a person's agreement, put the gate between a preview stage and a file stage:

```yaml
  - name: defects-preview
    agent: jira_defects
    params: {project: CARE}
    approval: {when: defects_to_file, prompt: File these defects in Jira?}
  - name: file-defects
    agent: jira_defects
    params: {project: CARE, mode: file, link_prefix: {REQ: CARE}}
```

To try it without a Jira site, run the fake one. It has the same API and loads the CareFlow
requirements as stories:

```bash
python -m qecore.integrations.fake_jira --port 8095 --seed-from qe-platform/requirements
export JIRA_BASE_URL=http://127.0.0.1:8095 JIRA_EMAIL=demo@example.com JIRA_API_TOKEN=demo
python -m qecore run pipelines/jira-requirements.yaml
python -m qecore run pipelines/careflow-defect-drill.yaml   # needs Node and Postgres
```

### GitHub

A pipeline's `notify: [{github: {}}]` sets a commit status (`qe-platform/<pipeline>`) and keeps
one comment on the pull request, edited in place. They are updated when the run starts, when it
stops at a gate, and when it ends. Outside GitHub Actions, the notifier is skipped. Its failures
are recorded as events and never fail the run.

The CI job `platform-report` runs `pipelines/ci-release.yaml` after the quality job. It is the
only job with `statuses: write` and `pull-requests: write`. In CI, the pull request's reviewer
is the person who signs off, so GO WITH REVIEW is posted as success with its reason. NO-GO is a
failure. Make the status a required check to block merges on NO-GO.

### Single sign-on

The dashboard sits behind your login proxy, which signs people in with the company's identity
provider (Okta, Azure AD, Google...) and passes who they are in headers. For example, with
[oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/):

```bash
oauth2-proxy --upstream=http://127.0.0.1:8090 --set-xauthrequest --pass-user-headers \
  --inject-request-header=X-QE-Proxy-Secret=env:QE_AUTH_PROXY_SECRET ...
QE_AUTH=proxy QE_AUTH_PROXY_SECRET=... python -m qecore dashboard
```

- Requests without the shared secret get a 401, so nobody can fake the identity headers by
  calling the dashboard directly.
- `approval.approvers: [group:release-managers, alice@corp.com]` limits who may decide a gate.
  The decision records the signed-in user, never a typed name.
- Without sign-in, the dashboard serves only 127.0.0.1. Decisions there, and from the command
  line, are recorded with "(unverified)", and a gate that names approvers cannot be decided
  from the dashboard at all.

## Security notes

- Without `QE_AUTH=proxy` the dashboard refuses to serve beyond 127.0.0.1 (see Single sign-on).
- Jira and GitHub tokens are read from the environment when a client is built. They are never
  stored, traced or printed.
- Use synthetic data only. The guard is a second line of defence, not permission to use real PHI.
- The red team never targets production, and only runs inside an engagement someone signed off.
  Pointing it at a system you do not own or are not authorized to test is not allowed, whatever
  the engagement file says.
- Langfuse is opt-in. Install it with `pip install -e ".[langfuse]"` and set
  `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` in your shell, never in a file.
  This was tested against the Langfuse 5.3 SDK, but not against a live Langfuse server.

## Phases

| Phase | Scope | State |
|---|---|---|
| 0. Foundation | Model, store, orchestrator, packs, tracing, dashboard | done |
| 1. Wire the agents | The CareFlow and eval agents as native stages, records, traceability, review of the test design, conditional gates | done |
| 2. Adapters | Jira (requirements in, defects out, without duplicates), GitHub (status and PR comment, CI job), single sign-on with approvers | done |
| 3. Analysis | Root causes across runs (new, recurring, flaky, environment, with suspect files), an explained release risk score | done |
| 4. Red team | AI red team (OWASP LLM Top 10, mutators, canaries) and an AppSec probe (OpenAPI-driven), under rules of engagement: scope, window, sign-off, non-destructive, budget, kill switch, audit | done |
| 5. Second product | ClaimStream through the same core, with generic JUnit and coverage-map readers and no product adapter | done |
| Benchmark (design step 2) | A sample product with 15 planted problems; detection, false alarms, evidence and cost scored on every change, with a baseline CI holds | done |
| Spine (design step 1) | Governance profiles, role reviews with separation of duties, send-back, baselines, the handoff ledger with agent usage and progress | done |
| 6. Monitor | Scheduled runs (cron and intervals, one run per slot), alerts on change (webhook, masked), trends on the dashboard | done |
