# 6. CI/CD

Workflow: [`.github/workflows/qe-platform.yml`](../../.github/workflows/qe-platform.yml).

```
pull_request / push to main / nightly / manual
        │
        ▼
 dev-agents  (ubuntu, ~1 min)            Atlas → Sentinel        fail fast: no browser minutes on a broken build
        │ needs
        ▼
 qa-agents   (ubuntu + Postgres service)  npm ci → install Chromium → Conductor --ci --skip-sentinel
        │                                 (Atlas → Scribe → Forge --check → Playwright → Medic → Herald)
        ▼
 artifacts: playwright-report/ (HTML + traces), reports/qe/ (quality report, JUnit, JSON, heal.patch), .qe/ (agent state)
 job summary: Herald's markdown report
```

| Trigger | Scope |
|---|---|
| pull request touching `qe-platform/**` | Atlas's impact selection (tags / projects) |
| push to `main` | full regression |
| nightly (`17 6 * * *`) | full regression; the place for k6 and real-device runs |
| manual (`workflow_dispatch`) with `simulate` | demo a UI change or a product bug in CI |

Details that matter:

- `fetch-depth: 0`, so Atlas can find the merge base with the target branch.
- `QE_RUN_ID` = run id + attempt: data written by a run can be traced back to it.
- The database is a **service container**: fresh per job, so tests are
  hermetic and no cleanup is needed.
- `CI=true` switches Playwright to `forbidOnly`, one retry and 2 workers, and
  makes `webServer` start a fresh app instead of reusing one.
- Forge runs in `--check` mode: if a requirement changed and the generated
  specs were not regenerated and committed, the job fails with the file names.
- Medic heals inside the CI checkout only. The result is a **patch artifact
  for review**, never a commit or a merge.
- The `simulate` input reaches the script through an environment variable
  and a `case` allow-list, never by `${{ }}` interpolation into shell (script
  injection guard).
- `permissions: contents: read` and a `concurrency` group that cancels
  superseded runs on the same branch.

## Scaling the suite

When the browser project grows past a few minutes:

```yaml
strategy:
  matrix:
    shard: [1/4, 2/4, 3/4, 4/4]
steps:
  - run: npx playwright test --project=chromium --shard=${{ matrix.shard }} --reporter=blob
  # upload each blob-report/, then in a follow-up job:
  - run: npx playwright merge-reports --reporter=html,json,junit ./all-blob-reports
```

Herald then runs once on the merged JSON.

## Branch protection (recommended)

Require `dev agents (Atlas, Sentinel)` and `qa agents (…)` to pass before merge;
require one review for changes under `qa/src/locators.ts` (heals) and
`agents/qa/steps.ts` (the step library), using CODEOWNERS.
