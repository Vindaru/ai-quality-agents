# QE platform (`qecore`)

One orchestrator runs every testing stage, from requirements to release sign-off, as a pipeline of
agents. People approve at the gates the pipeline names, and a dashboard shows what every agent is
doing. The core is generic. Domain rules, such as healthcare's PHI patterns and HIPAA mapping, live
in **packs**.

- **Phase 0** is the foundation: the data model, the event store, the durable orchestrator,
  tracing with optional Langfuse export, and the dashboard.
- **Phase 1** connects the existing agents as native stages. They hand back **records**
  (requirements, test cases, results, defects) instead of console text. The platform builds a
  traceability matrix from those records, and the release gates read their coverage from it.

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
| `pipelines/careflow-defect-drill.yaml` | same | test design, Playwright with a planted bug, triage, release readiness | NO-GO: TC-102-01 fails, Medic files a product defect on REQ-102 |

GO WITH REVIEW is the honest verdict until a stage measures every blocking gate. The healthcare
pack's `open_security_findings_high` has no stage until the red team phase, and the CareFlow
pipelines don't yet measure the PHI gates.

## Security notes

- The dashboard binds to 127.0.0.1. It has no login: the approver's name is what they type. Put
  single sign-on in front of it before the dashboard is shared.
- Use synthetic data only. The guard is a second line of defence, not permission to use real PHI.
- Langfuse is opt-in. Install it with `pip install -e ".[langfuse]"` and set
  `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` in your shell, never in a file.
  This was tested against the Langfuse 5.3 SDK, but not against a live Langfuse server.

## Phases

| Phase | Scope | State |
|---|---|---|
| 0. Foundation | Model, store, orchestrator, packs, tracing, dashboard | done |
| 1. Wire the agents | The CareFlow and eval agents as native stages, records, traceability, review of the test design, conditional gates | done |
| 2. Adapters | Jira (requirements in, defects out, with deduplication by fingerprint), GitHub (PR checks), SSO | next |
| 3. Analysis | Root-cause clustering across runs, a release risk score | |
| 4. Red team | AI red team plus AppSec, under written rules of engagement: in scope only, not production, a kill switch, an audit log | |
| 5. Second product | ClaimStream through the same core | |
| 6. Monitor | Scheduled runs, trends, alerts | |
