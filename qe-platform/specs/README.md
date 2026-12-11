# Specs (interactive agent plans)

Markdown test plans written by Playwright's **planner** agent when a person runs
it interactively (in Claude Code: "use the playwright-test-planner agent to plan
tests for the review queue"). The planner explores the running app through the
Playwright MCP server, starting from `qa/tests/ui/seed.spec.ts`.

These plans are exploratory input. What ships in CI is still driven by the
written requirements in `requirements/`, compiled by Scribe and Forge. A good
plan found here gets promoted into a requirement's acceptance criteria.
