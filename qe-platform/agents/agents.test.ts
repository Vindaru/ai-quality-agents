import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { analyse } from "./dev/atlas.ts";
import { contractCheck, reviewDiff, routesFromSource } from "./dev/sentinel.ts";
import { generate } from "./qa/forge.ts";
import { classify, failingLocator, parseAriaSnapshot, rankCandidates, similarity } from "./qa/medic.ts";
import { scoreSource } from "./qa/quality.ts";
import { buildPlan, deriveFromRule, parseRequirement, splitClauses } from "./qa/scribe.ts";

const REQ = `# REQ-900 Sample
Priority: P1
Surfaces: ui, api

## Acceptance criteria

- AC-900.1 Given a submitted request and a signed-in reviewer, when the reviewer approves it, then the request status is "approved".
- AC-900.2 Given a signed-in member, when they teleport the request to Mars, then the response is 200.

## Business rules

- Estimated cost must be between 1 and 100000.
- Only reviewers can read the audit log.
- Requests are lovely.
`;

describe("Scribe", () => {
  const req = parseRequirement(REQ, "requirements/REQ-900.md");
  it("parses heading, priority, criteria and rules", () => {
    assert.equal(req.id, "REQ-900");
    assert.equal(req.priority, "P1");
    assert.equal(req.criteria.length, 2);
    assert.deepEqual(req.criteria[0]!.given, ["a submitted request", "a signed-in reviewer"]);
    assert.equal(req.rules.length, 3);
  });
  it("does not split on 'and' inside quotes", () => {
    assert.deepEqual(splitClauses('they see "salt and pepper" and the status is "x"'), ['they see "salt and pepper"', 'the status is "x"']);
  });
  it("derives boundary values from a range rule", () => {
    const cases = deriveFromRule("Estimated cost must be between 1 and 100000.");
    assert.deepEqual(cases.map((c) => [c.value, c.expect]), [[0, "reject"], [1, "accept"], [100000, "accept"], [100001, "reject"], [1.5, "reject"]]);
  });
  it("derives a negative role case", () => {
    const [c] = deriveFromRule("Only reviewers can read the audit log.");
    assert.equal(c!.actor, "member");
    assert.equal(c!.expect, "forbidden");
  });
  it("keeps unparseable rules visible as informational", () => {
    const plan = buildPlan([req]);
    assert.deepEqual(plan.informationalRules, [{ requirement: "REQ-900", rule: "Requests are lovely." }]);
    assert.equal(plan.cases.length, 2 + 5 + 1);
  });
});

describe("Forge", () => {
  const plan = buildPlan([parseRequirement(REQ, "requirements/REQ-900.md")]);
  const out = generate(plan);
  const spec = out.files.get("req-900.spec.ts")!;
  it("compiles bound steps into page-object calls", () => {
    assert.match(spec, /const req = await data\.submittedRequest\(\);\n\s+const p = pagesFor\(reviewerPage\);/);
    assert.match(spec, /await p\.detail\.expectStatus\("approved"\);/);
  });
  it("turns an unbound step into a visible fixme gap", () => {
    assert.equal(out.gaps.length, 1);
    assert.deepEqual(out.gaps[0]!.missing, ["they teleport the request to Mars"]);
    assert.match(spec, /test\.fixme\(true, "Forge: no step definition for: they teleport the request to Mars"\)/);
  });
  it("is deterministic", () => {
    assert.equal(generate(plan).files.get("req-900.spec.ts"), spec);
  });
  it("tags every test with its requirement and case for traceability", () => {
    assert.match(spec, /\{ type: "case", description: "TC-900-01" \}/);
  });
});

describe("Medic", () => {
  const drift = "Error: locator.click: Timeout 10000ms exceeded.\nCall log:\n  - waiting for getByRole('button', { name: 'Submit request', exact: true })";
  // Real Playwright 1.63 output: the call log says "waiting for" even though the element was found.
  const defect = "Error: expect(locator).toHaveText(expected) failed\n\nLocator:  getByTestId('request-status')\nExpected: \"approved\"\nReceived: \"denied\"\n\nCall log:\n  - waiting for getByTestId('request-status')\n    14 × locator resolved to <span>denied</span>\n       - unexpected value \"denied\"";
  const missingInAssertion = "Error: expect(locator).toBeVisible() failed\n\nLocator: getByRole('button', { name: 'Approve' })\nExpected: visible\nReceived: <element(s) not found>\nCall log:\n  - waiting for getByRole('button', { name: 'Approve' })";
  const snapshot = '# Page snapshot\n\n```yaml\n- button "Sign out" [ref=e6]\n- button "Send request" [ref=e23]\n- heading "New care request" [level=1]\n```';
  it("classifies failures", () => {
    assert.equal(classify(drift), "locator-drift");
    assert.equal(classify(defect), "product-defect");
    assert.equal(classify(missingInAssertion), "locator-drift");
    assert.equal(classify("apiRequestContext.post: connect ECONNREFUSED 127.0.0.1:3100"), "environment");
    assert.equal(classify("Test timeout of 30000ms exceeded."), "timing");
  });
  it("extracts the failing locator", () => {
    assert.deepEqual(failingLocator(drift), { kind: "role", role: "button", name: "Submit request" });
  });
  it("ranks same-role candidates from the aria snapshot", () => {
    const ranked = rankCandidates({ kind: "role", role: "button", name: "Submit request" }, parseAriaSnapshot(snapshot));
    assert.equal(ranked[0]!.node.name, "Send request");
    assert.ok(ranked[0]!.score - ranked[1]!.score >= 0.15, "clear margin over the runner-up");
    assert.ok(!ranked.some((c) => c.node.role === "heading"), "other roles are never candidates");
  });
  it("scores identical names 1 and unrelated names low", () => {
    assert.equal(similarity("Approve", "Approve"), 1);
    assert.ok(similarity("Approve", "Sign out") < 0.2);
  });
});

describe("Quality scan", () => {
  it("penalises sleeps, CSS locators and missing assertions", () => {
    const bad = `test("x @REQ-1", async ({ page }) => {\n  await page.waitForTimeout(500);\n  await page.locator(".btn-primary").click({ force: true });\n});`;
    const s = scoreSource("bad.spec.ts", bad);
    assert.equal(s.score, 100 - 25 - 15 - 10 - 15);
    assert.ok(s.score < 70, "too brittle to auto-heal");
  });
});

describe("Atlas", () => {
  it("runs nothing for docs-only changes", () => {
    const i = analyse(["docs/x.md", "README.md"]);
    assert.deepEqual(i.playwright.projects, []);
  });
  it("narrows a requirement change to its tag", () => {
    const i = analyse(["requirements/REQ-102-review-decision.md"]);
    assert.equal(i.playwright.grep, "@REQ-102");
    assert.equal(i.scribe && i.forge, true);
  });
  it("widens to every project when server code changes", () => {
    const i = analyse(["requirements/REQ-102-review-decision.md", "app/server/api.ts"]);
    assert.equal(i.playwright.grep, undefined);
    assert.deepEqual(i.playwright.projects.sort(), ["api", "chromium", "mobile"]);
  });
  it("falls back to the full suite for unknown paths", () => {
    assert.equal(analyse(["something/else.bin"]).playwright.full, true);
  });
});

describe("Sentinel", () => {
  it("reads express routes", () => {
    assert.deepEqual(routesFromSource(`apiRouter.get("/requests/:id", h);\napiRouter.post("/requests", h);`), ["GET /api/requests/{id}", "POST /api/requests"]);
  });
  it("finds the real routes documented", () => {
    assert.equal(contractCheck().status, "pass");
  });
  it("blocks secrets and focused tests on added lines only", () => {
    // The fake key is built at run time: written out whole, it would trip this same rule when
    // Sentinel reviews a diff that adds this file.
    const fakeKey = "AKIA" + "ABCDEFGHIJKLMNOP";
    const diff = `+++ b/qa/tests/x.spec.ts\n+test.only('x', () => {});\n-test.only('old')\n+++ b/app/server/k.ts\n+const k = '${fakeKey}';`;
    const r = reviewDiff(diff);
    assert.equal(r.status, "fail");
    assert.match(r.detail, /focused test/);
    assert.match(r.detail, /possible secret/);
  });
});
