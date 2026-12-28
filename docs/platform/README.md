# QE platform (`qecore`)

One orchestrator runs every testing stage, from requirements to release sign-off, as a pipeline of
agents. People approve at the gates the pipeline names, and a dashboard shows what every agent is
doing. The core is generic. Domain rules, such as healthcare's PHI patterns and HIPAA mapping, live
in **packs**.

Phase 0 (this folder) is the foundation: the data model, the event store, the durable
orchestrator, tracing with optional Langfuse export, and the dashboard.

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

### Built-in agents

- **`requirements`** reads requirement files (`# REQ-101 Title`, `- AC-101.1 ...`) into the
  common model. The stage fails if a requirement has no acceptance criteria.
- **`command`** runs an existing tool, such as pytest, the eval gate, Playwright or the CareFlow
  agents, and reads metrics from its output with regexes. The command comes only from the
  pipeline file, as a list of arguments, never through a shell and never from model output.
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

## Pipelines

| File | Needs | Stages |
|---|---|---|
| `pipelines/ai-quality-release.yaml` | Python only | requirements (approval), unit tests, AI eval quality gate, release readiness (approval) |
| `pipelines/careflow-qe.yaml` | Node 22, `npm ci`, Postgres | change impact, build gate, requirements, test design (approval), generated specs check, Playwright, self-healing triage, report, release readiness (approval) |

The first pipeline currently ends at **GO WITH REVIEW**, because no stage measures the healthcare
pack's `open_security_findings_high` gate yet. The red team phase adds that stage.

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
| 1. Wire the agents | The existing RAG and CareFlow agents as native stages, with human review of the test design | next |
| 2. Adapters | Jira (requirements in, defects out, with deduplication by fingerprint), GitHub (PR checks), SSO | |
| 3. Analysis | Root-cause clustering across runs, a release risk score | |
| 4. Red team | AI red team plus AppSec, under written rules of engagement: in scope only, not production, a kill switch, an audit log | |
| 5. Second product | ClaimStream through the same core | |
| 6. Monitor | Scheduled runs, trends, alerts | |
