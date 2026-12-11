# Requirements

Written specifications for CareFlow, one file per requirement. They are the
single source of truth the QA agents test against:

- **Scribe** reads these files and writes the test plan (`.qe/plan.json`) and
  the traceability matrix.
- **Forge** turns the plan into Playwright specs under `qa/tests/generated/`.

Format, so both people and agents can read it:

- `# REQ-nnn Title` then `Priority:` (P1 blocks a release, P2 does not) and
  `Surfaces:` (ui, api, db).
- `## Acceptance criteria`: one bullet per criterion, `AC-nnn.n` followed by a
  Given / When / Then sentence.
- `## Business rules`: plain sentences. Scribe recognises ranges ("must be
  between 1 and 100000"), minimum lengths ("at least 10 characters"), allowed
  values ("must be one of: A, B") and role restrictions ("Only reviewers
  can …"), and derives boundary, partition and negative cases from them.

Change a requirement → the agents regenerate the affected tests in the same
pull request, and the diff shows reviewers exactly what changed.
