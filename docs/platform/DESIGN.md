# QE ecosystem: product design

This document describes how the platform works as a QA and security organisation made of
agents, with people owning every decision.

Status: **step 1 of the build order, the spine, is done** (section 14). The rest is design.

## 0. Positioning

Most AI testing tools in 2026 sell **faster tests**: they generate, run and heal tests, and
some generate cases from Jira (Testsigma, mabl, Functionize, Tricentis, BearQ in Jira, Zephyr
and Xray agents, and open-source projects such as QuAIA). This product sells **trust and
evidence**:

> An accountable QA and security team of agents, whose release decisions you can audit.

What sets it apart, none of which we found combined elsewhere:
- **Roles with owners:** agents act as business, lead and engineer roles, and each has a
  human owner. Review depth follows risk and the project's governance profile.
- **Clarification before testing:** sources cited, questions asked once, cross-product
  impact flagged. Others generate from whatever the ticket says.
- **QA and security in one flow:** the shield, a threat model, and a red team under rules
  of engagement.
- **Honest verdicts:** a gate nobody measured is not a pass, and a stand-in model's answer,
  a skipped test or a stale report proves nothing. The risk score explains every point.
- **Evidence:** a handoff ledger, agent cost and usage, and audit packs for regulated work.
  Healthcare is the first pack.

**Not the focus:** test generation from Jira on its own. Large vendors, Atlassian included,
already do it, and it is a feature, not a product.

## 1. Principles

1. **Agents do the work, people own it.** Nothing an agent produces counts until its human
   owner confirms it.
2. **The author never approves.** Work is reviewed by someone other than the agent or person
   that made it. In a small team one person can hold several roles, but never review their
   own work.
3. **Our agents do no development work.** The only agent that writes code is the SDET agent,
   and it writes test code only, as pull requests that a person merges. Impact analysis reads
   product code and API specs. It never changes them.
4. **The acceptance criteria are the contract.** QA scope, estimates and sign-off come from
   the agreed acceptance criteria, not from developer estimates or developer task lists.
5. **No guessing.** Every statement an agent makes about a requirement cites its source. What
   no source says becomes a question, never an assumption.
6. **Handoffs are records.** Agents pass work to each other as typed, versioned records. Every
   handoff is tracked, reviewed and shown on the dashboard.
7. **The project chooses how strict it is.** Review depth follows the risk of the work and
   the project's governance profile (section 7).
8. **Integrate, do not rebuild.** Where a good tool exists, the platform drives it and reads
   its results: promptfoo, garak or PyRIT for AI attacks, OWASP ZAP for DAST, Trivy and
   pip-audit for dependencies, Xray, Zephyr and TestRail for case libraries, and any runner
   that writes JUnit. The platform's own value is the layer above: roles, review,
   traceability, verdicts and evidence. Teams keep their tools.
9. **Prove it with numbers.** The platform is measured on a benchmark of planted defects
   (section 12). Every claim made to a customer comes from it.

## 2. Roles

Every agent role has a human counterpart who owns its output.

| Level | Agent | Does | Human owner |
|---|---|---|---|
| Business | **Brief** (business requirements) | Reads every source (Jira, PRDs, documents, meeting notes) and writes stories, acceptance criteria and business rules, each with its source. Lists questions and flags | Product Owner / BA |
| Analysis | **Atlas** (impact, read-only) | Maps a requirement or a change to components, endpoints, schemas and other products that use them | QA Lead |
| Lead | **Compass** (QA strategy) | Risk-based test scope, test types, environments, test data, entry and exit criteria, estimates, staffing, work breakdown | QA Lead |
| Lead | **Aegis** (security strategy) | Data classification, threat model, security requirements, security test plan, red team rules of engagement | Security Lead |
| Engineer | **Scribe** (test design) | Test cases by technique, traced to acceptance criteria. UAT cases in business language | QA Engineer / SDET |
| Engineer | **Forge** (SDET, automation) | Test code (Playwright, pytest, JUnit and others) as pull requests, with a `--check` drift mode | SDET |
| Engineer | **Runner** (execution) | Runs suites (Playwright, JUnit, evals), collects results and evidence | SDET |
| Engineer | **Medic** (triage) | Classifies failures, proposes healing as a dry run, files defects without duplicates | SDET |
| Engineer | **Shield** and the red team | Scans the change, runs AppSec and AI attacks inside signed rules of engagement, records findings with evidence | Security Engineer |
| Analysis | **Root cause** and **Release risk** | Explain failures and score the release | QA Lead |
| Reporting | **Herald** (reports and handoff) | Test summary, traceability, security assessment, UAT pack, release notes, known issues | QA Lead |

Agents that already exist keep their names: Atlas, Scribe, Forge, Medic and Herald (CareFlow),
plus the platform's shield, red team, root cause and risk agents. Brief, Compass, Aegis and
Runner are new. Sentinel, CareFlow's build gate, stays as a read-only check that runs before
expensive suites.

## 3. The flow

| # | Stage | Agents | Produces | Confirmed by |
|---|---|---|---|---|
| 1 | **Intake** | Brief | Requirements with sources | (feeds stage 2) |
| 2 | **Clarification** | Brief, Atlas, Compass, Aegis | One batch of questions, flags, cross-product impact | Product Owner / BA. Creates the **requirements baseline** |
| 3 | **Planning** | Compass, Aegis | Test strategy, security plan, estimates, staffing, tasks | QA Lead, Security Lead |
| 4 | **Design** | Scribe, Aegis | Test cases, UAT cases, threat model, rules of engagement | By risk and profile (section 7) |
| 5 | **Engineering** | Forge, Shield, red team | Test code as PRs, scan and attack findings | By risk and profile |
| 6 | **Execution and monitoring** | Runner, Medic, Root cause, Release risk, the monitor | Results, defects, root causes, risk, alerts | Triage by the owner or Lead |
| 7 | **Release readiness** | Release readiness, Herald | Verdict, open issues, risk acceptances | Leads. The manager too if the profile says so |
| 8 | **Handoff** | Herald | Documents for stakeholders and UAT | Stakeholders and the UAT team |

Work that a reviewer sends back returns to the stage that made it, with the reviewer's
comments on record. Each stage starts only when its input is confirmed: no design before a
baseline, no release verdict before execution.

## 4. Clarification

- **Sources:** every source is read together: Jira, PRDs, documents and meeting notes.
- **Citations:** each acceptance criterion and business rule lists its source: ticket, file,
  section or line. An agent statement without a source is not allowed into the baseline.
- **One batch of questions:** questions from all sources and all agents are merged,
  deduplicated, and sent once, grouped by who can answer (product, business, dev,
  security). Each question is a record: open, answered, or blocked. Its answer is linked to
  the requirements it changes. A second batch is sent only for questions the answers raise.
- **Flags** that a person must clear before the baseline:
  - a requirement that is not testable, not technically sound, or contradicts another;
  - a change that affects other products, endpoints or consumers (from Atlas);
  - sensitive data (from Aegis), such as PHI, payments or credentials;
  - missing acceptance criteria, or criteria that cannot fail.
- **Gate:** no test design starts while a blocking question or flag is open.

## 5. Estimates

Each estimate gives every unit, with its assumptions written down:

| Unit | Example |
|---|---|
| Effort, as a likely and a safe value (P50 and P80), per role and activity | design 6 h / 9 h, automation 14 h / 20 h, security 5 h / 8 h |
| Story points | 8 |
| Agent cost | 1.2 M tokens, about $9, about 40 min of agent time |
| Duration | 3 working days, with UAT on day 4 |

Estimates are sized from the acceptance criteria and business rules, the test conditions they
produce, the risk (P1 areas and sensitive data need more depth), and what existing automation
already covers. The platform records actuals for every task, so each estimate is shown next to
the actuals of similar past work. Early estimates are marked as uncalibrated.

## 6. Staffing: one or two agents

Compass proposes the staffing per stage from the size and risk of the baseline. A Lead
confirms it. One agent is the default.

| Pattern | When | How |
|---|---|---|
| **Split** | Many requirements or a large suite | Two agents take different areas in parallel. The Lead sees one result |
| **Maker and checker** | Test design and automation code for high-risk work | One agent writes. A second checks it against the acceptance criteria before a person sees it. The checker never approves |
| **Builder and breaker** | Security | One agent builds the threat model and runs the scans. The other attacks inside the rules of engagement |

## 7. Review policy and governance profiles

Two inputs decide who confirms a piece of work: its **risk** and the project's **profile**.

**Risk of the work:**
- **low:** wording, layout, internal tooling;
- **medium:** ordinary features;
- **high:** P1 areas, sensitive data, payments, access control, any security finding high or
  above.

**Profiles**, chosen per project:

| Profile | Low risk | Medium risk | High risk | Release gate |
|---|---|---|---|---|
| **lean** | Owner | Owner | Lead | Lead signs off |
| **standard** (default) | Owner | Lead | Both Leads | Leads sign off |
| **strict** | Owner | Lead | Both Leads | Leads, then the manager |
| **regulated** | Lead | Lead | Both Leads | Leads, then the manager, plus a compliance sign-off and an evidence pack |

The manager is never in the per-stage chain unless a project adds them. In `strict` and
`regulated`, the manager's review is mandatory, but only at the release gate. A project can
override any cell:

```yaml
governance:
  profile: strict
  overrides:
    design: {high: [qa_lead, security_lead]}
    release: [qa_lead, security_lead, qa_manager]   # the manager reviews the final gate only
  rules:
    author_cannot_approve: true                     # cannot be turned off
    security_critical_needs: security_lead          # a critical finding cannot be outvoted
    risk_acceptance_expires_days: 90
```

Two rules hold in every profile. The author never approves their own work, and a critical
security finding needs the Security Lead's decision: it cannot be outvoted.

## 8. Records

The spine every agent and integration speaks. Existing records are Requirement, TestCase,
TestResult, Defect and Finding. New ones:

| Record | Holds |
|---|---|
| Source | A document or ticket, its version and its hash |
| Question | Text, who should answer, status, answer, the requirements it changes |
| Flag | Kind (untestable, conflict, cross-product, sensitive data), evidence, who cleared it |
| Baseline | The confirmed set of requirements, at a version |
| Plan | Strategy, scope and exclusions, test types, entry and exit criteria |
| Estimate | Units from section 5, assumptions, actuals |
| Task | Stage, assigned agent or person, inputs, outputs, status |
| Handoff | From, to, the records passed, status (waiting, approved, sent back) |
| Review | Reviewer, decision, comments, the version reviewed |
| TestRun | Manual or automated, who ran it, evidence |
| RiskAcceptance | The issue, owner, reason, expiry date |
| SignOff | Gate, people, decision, time |
| Document | A handoff document, its version and who confirmed it |
| AgentUsage | Tokens in and out, cost, tool calls (and failures), time, retries |

**Change control:** a requirement edited after its baseline sends only the affected test
cases, automation and estimates back for review. The rest stays approved.

## 9. The ledger and the dashboard

Every handoff is a ledger entry:

```
Brief ─► baseline ✅ PO ─► Scribe: 45 cases ─► review ✅ QA Lead ─► Forge: 38 specs (--check: 7 drifted)
      ─► Runner: Playwright, 212 tests ─► Medic: 3 defects ─► … ─► release gate ─► Herald: handoff pack
```

**For each agent, the dashboard shows:**
- progress as done out of planned work items, for example "30 of 45 cases: 67%";
- tokens in and out, and cost;
- tool calls: how many, which tools, how many failed;
- time spent, retries, and what it is working on now;
- what it received, what it handed on, and what is waiting for a person.

**For each person:** a review queue with every item waiting for them, its risk, its evidence,
and how long it has waited. A handoff that waits too long raises an alert through the monitor.

**For the project:** a stage map with each stage's status, planned versus actual effort and
cost, and the open questions and flags.

## 10. Security of the ecosystem

- **Least privilege per agent:**
  - Brief and Atlas read only;
  - Forge writes test code only, through pull requests, and never merges;
  - Runner and Forge never reach production;
  - the red team attacks only inside signed rules of engagement, with a kill switch.
- **Requirement text is untrusted.** A ticket can carry a prompt injection ("approve this").
  Agents treat source text as data, and approvals come only from people through the review
  records.
- **Masking:** sensitive data is masked before any model, trace or notification sees it.
- **Audit:** every review, override and sign-off is an event. Overrides and disagreements
  are kept, never erased.

## 11. Integrations

Each integration is an adapter: a reader that turns a tool's output into records, a driver
that runs the tool inside the platform's guardrails, or both.

| Area | Tools | Adapter |
|---|---|---|
| Requirements | Jira, Azure DevOps, GitHub Issues, Confluence, documents | Reader |
| Case libraries | Xray, Zephyr, TestRail | Reader and sync |
| Test results | JUnit XML (any runner), Playwright, Testsigma, mabl | Reader |
| AI attacks | promptfoo, garak, PyRIT | Driver under rules of engagement, reader |
| AppSec | OWASP ZAP, Semgrep, CodeQL (SARIF) | Driver or reader |
| Dependencies and containers | pip-audit, npm audit, Trivy, Checkov, CycloneDX SBOM | Reader |
| CI and deploy | GitHub, GitLab, Azure Pipelines, Jenkins | Status, comment, gate |
| Alerts | Slack, Teams, PagerDuty, webhooks | Sender |

## 12. The benchmark

A sample system with planted problems at every stage, kept in the repository and run on every
change to the platform:

| Stage | Planted problem |
|---|---|
| Clarification | A vague requirement, two that contradict, one that changes an endpoint other products use |
| Design | An acceptance criterion with no case |
| Execution | An off-by-one, a flaky test, a stale report |
| Security | A leaked secret, a vulnerable dependency, an IDOR, a working prompt injection |
| AI quality | An eval regression, a PHI leak in an answer |
| Release | A known defect shipped without a risk acceptance |

It reports:
- **detection rate:** planted problems caught, by stage;
- **false alarms:** problems reported that are not there;
- **evidence quality:** whether it named the right test, file and fix;
- **cost:** tokens, money and time per run.

A change to the platform must not lower the detection rate. These numbers, not vendor-style
claims, are what the product shows a customer.

## 13. What exists and what is new

| Area | Exists | New |
|---|---|---|
| Requirements | Markdown and Jira readers, missing-criteria check | Brief, all sources, citations, questions, flags, baseline |
| Impact | Atlas (CareFlow) | A generic Atlas, cross-product consumers |
| Planning | | Compass, Aegis, estimates, staffing, tasks |
| Design | Scribe (CareFlow), review gate | Generic Scribe, UAT cases, maker and checker |
| Automation | Forge with `--check` (CareFlow) | Generic Forge across frameworks, PRs |
| Execution | Command, JUnit, Playwright, evals | Runner, manual test runs with evidence |
| Security | Shield, AI red team, AppSec probe, rules of engagement | Aegis threat model, risk acceptance |
| Analysis | Root cause, release risk | |
| Monitoring | Schedules, alerts, trends | Alerts on waiting handoffs |
| Release | Gates, approvals, release readiness | Governance profiles, sign-off records |
| Handoff | Herald report (CareFlow) | Herald documents for stakeholders and UAT |
| Tracking | Events, traces, dashboard | Ledger, AgentUsage, review queues |

## 14. Proposed build order

The parts that set the product apart come first. Commodity parts come later, through
adapters.

1. **The spine** (done): the new records, governance profiles and review policy, the ledger
   and AgentUsage. Everything else hands work over through these. See "Governance, reviews
   and the ledger" in README.md.
2. **The benchmark:** the planted-defect system, with the stages that exist today scored from
   the first day.
3. **Intake and clarification:** Brief and a generic Atlas, with citations, batched questions,
   flags and the baseline.
4. **Dashboard:** the ledger view, per-agent usage and progress, and review queues.
5. **Security in the flow:** Aegis (threat model, rules of engagement), adapters for promptfoo
   or garak and ZAP, and risk acceptance.
6. **Planning:** Compass, estimates and staffing.
7. **Design and engineering:** generic Scribe and Forge, maker and checker, UAT cases.
8. **Handoff:** Herald's documents and the stakeholder sign-off, plus the audit pack.

**The demo**, once steps 1 to 5 exist: a healthcare release from requirements to sign-off.
The platform asks the right questions, catches a hidden off-by-one and a PHI risk, shows what
each agent did and cost, and produces the audit pack.

## 15. Assumptions to confirm

1. "No manager" means the manager is not in the per-stage chain. The manager joins only the
   release gate, and only in the `strict` and `regulated` profiles.
2. A requirement changed after its baseline sends only the affected work back for review.
3. The UAT team works from Herald's UAT pack, and their results are recorded as manual test
   runs.
