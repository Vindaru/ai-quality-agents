# CareFlow quality report

## 🟢 Release decision: GO

| Gate | Threshold | Actual | Result | Blocks release |
|---|---|---|---|---|
| P1 acceptance and rule cases passing | 100% | 34/34 | ✅ | yes |
| Product defects found by tests | 0 | 0 | ✅ | yes |
| Unexplained failures (environment / timing) | 0 | 0 | ✅ | yes |
| Requirement gaps (no step definition) | 0 | 0 | ✅ | yes |
| Generated specs in sync with requirements | no drift | in sync | ✅ | yes |
| Dev gate (Sentinel) | pass | pass | ✅ | yes |
| Flaky rate | ≤ 2% | 0.0% | ✅ | no |
| Test code quality (average / lowest) | avg ≥ 85, none < 70 | 100 / 100 | ✅ | no |
| Self-heals awaiting review | 0 | 0 | ✅ | no |

## Run

73 tests executed in 9.2 s: **73 passed, 0 failed, 0 flaky**.

| Project | Passed | Failed | Flaky |
|---|---|---|---|
| setup | 3 | 0 | 0 |
| api | 25 | 0 | 0 |
| chromium | 44 | 0 | 0 |
| mobile | 1 | 0 | 0 |

## Requirement coverage

| Requirement | Priority | Criteria | Planned cases | Automated | Passing | Hand-written tests | Gaps | Status |
|---|---|---|---|---|---|---|---|---|
| REQ-101 Member submits a care request | P1 | 5 | 20 | 20 | 20 | 17 | 0 | covered |
| REQ-102 Reviewer approves or denies a request | P1 | 5 | 8 | 8 | 8 | 5 | 0 | covered |
| REQ-103 Access control on care requests | P1 | 5 | 6 | 6 | 6 | 16 | 0 | covered |
| REQ-104 Streaming AI summary without PHI | P2 | 2 | 2 | 2 | 2 | 1 | 0 | covered |

## Test code quality

| Spec | Score | Tests | Assertions | Findings |
|---|---|---|---|---|
| qa/tests/api/requests.contract.spec.ts | 100 | 6 | 21 | none |
| qa/tests/api/summary-stream.spec.ts | 100 | 1 | 7 | none |
| qa/tests/db/data-integrity.spec.ts | 100 | 4 | 13 | none |
| qa/tests/generated/req-101.spec.ts | 100 | 20 | 30 | none |
| qa/tests/generated/req-102.spec.ts | 100 | 8 | 11 | none |
| qa/tests/generated/req-103.spec.ts | 100 | 6 | 10 | none |
| qa/tests/generated/req-104.spec.ts | 100 | 2 | 3 | none |
| qa/tests/security/oauth.spec.ts | 100 | 14 | 28 | none |
| qa/tests/setup/auth.setup.ts | 100 | 1 | 1 | none |
| qa/tests/ui/mobile.spec.ts | 100 | 1 | 3 | none |
| qa/tests/ui/network.spec.ts | 100 | 4 | 6 | none |
| qa/tests/ui/seed.spec.ts | 100 | 1 | 1 | none |
| qa/tests/ui/sign-in.spec.ts | 100 | 2 | 4 | none |

## Agents

- **Atlas** (impact): 79 changed files vs origin/main; components: docs, build, agents, api, auth, database, ui, tests, requirements; run: full suite
- **Sentinel** (dev gate): pass: typecheck: pass, unit tests: pass, contract: pass, diff review: pass
- **Scribe**: 36 cases from 4 requirements; 3 rules informational (covered elsewhere).
- **Forge**: 0 gaps.
- **Medic**: 0 non-passing tests triaged, 0 verified heals, 0 defects filed.

## Slowest tests

| Test | Project | Duration |
|---|---|---|
| sign in as member | setup | 0.59 s |
| Sign-in through the identity provider › sign out clears the session | chromium | 0.58 s |
| sign in as otherMember | setup | 0.56 s |
| REQ-104 Streaming AI summary without PHI › TC-104-02 AC-104.2: when they generate the summary, then they see text containing the request number | chromium | 0.46 s |
| REQ-101 Member submits a care request › TC-101-01 AC-101.1: when they submit a routine request for "MRI, lumbar spine" costing 1200, then they see the confirmation "submitted" and the request status "submitted" | chromium | 0.46 s |

Artifacts: `playwright-report/` (HTML, traces on failure), `reports/qe/junit.xml`, `reports/qe/traceability.md`, `reports/qe/summary.json`.
