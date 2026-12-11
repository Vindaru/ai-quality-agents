# 5. Reporting

Reporting is how a test run turns into a decision. Each audience gets its own layer:

| Audience | Artifact | Made by |
|---|---|---|
| Engineer debugging a failure | `playwright-report/` (HTML), traces for failures (`npx playwright show-trace`), screenshots, `error-context.md` with the ARIA snapshot | Playwright |
| CI systems, test management tools | `reports/qe/junit.xml`, `reports/qe/playwright-results.json` | Playwright |
| Reviewer of a pull request | `reports/qe/quality-report.md`, appended to the GitHub **job summary** | Herald |
| Release manager / QA lead | the same report as self-contained HTML (`quality-report.html`), release decision first | Herald |
| Auditor / product owner | `reports/qe/traceability.md`: requirement → criterion / rule → test case | Scribe |
| Dashboards and trends | `reports/qe/summary.json` (one per run, timestamped) | Herald |
| Code reviewer of a heal | `reports/qe/heal.patch` | Medic |

## The release decision

Herald evaluates explicit gates. Any failed **blocking** gate makes the run
**NO-GO**; failed non-blocking gates give **GO WITH REVIEW**; otherwise **GO**.

| Gate | Threshold | Blocking |
|---|---|---|
| P1 acceptance and rule cases passing (healed counts as passing) | 100% | yes |
| Product defects found by tests | 0 | yes |
| Unexplained failures (environment / timing) | 0 | yes |
| Requirement gaps (unbound steps) | 0 | yes |
| Generated specs in sync with requirements | no drift | yes |
| Dev gate (Sentinel) | pass | yes |
| Flaky rate | ≤ 2% | no |
| Test code quality | average ≥ 85, none < 70 | no |
| Self-heals awaiting review | 0 | no |

Every gate prints its threshold and its actual value, so a NO-GO always
says exactly why.

## Report sections

1. Release decision and the gate table
2. Run totals and per-project results
3. Requirement coverage: criteria, planned cases, automated, passing,
   hand-written tests, gaps, status
4. Failure triage from Medic: category, evidence, action
5. Product defects, with expected vs received and where the trace is
6. Self-heals awaiting review, with confidence, runner-up, quality score and verification
7. Quarantine recommendations
8. Test code quality per spec
9. What each agent did
10. Slowest tests (a performance budget for the suite)

## Three real runs

| Run | Report |
|---|---|
| Clean, full regression: 73/73, **GO** | [sample-reports/1-clean-run.md](sample-reports/1-clean-run.md) |
| UI copy change: 7 failures, 1 heal verified 3/3, **GO WITH REVIEW** | [sample-reports/2-ui-change-healed.md](sample-reports/2-ui-change-healed.md), patch: [2-heal.patch](sample-reports/2-heal.patch) |
| Product bug: 1 failure filed as a defect, not healed, **NO-GO** | [sample-reports/3-product-bug.md](sample-reports/3-product-bug.md) |
| Traceability matrix | [sample-reports/traceability.md](sample-reports/traceability.md) |

The product-bug run shows why traceability matters. Exactly one test caught
the injected bug: the acceptance case for AC-102.1, generated from the
requirement. The defect is reported against REQ-102 with "expected approved,
received denied".

## Trends

Upload `summary.json` from every run (CI already uploads `reports/qe/`). Pass
rate, flaky rate, heals per week, defects per requirement and suite duration
over time come straight from those files. Load them into whatever the team
already uses (a spreadsheet, Grafana, Allure TestOps, a warehouse table).
