import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { canDecide, costBand, summarize, validateDecision, validateNewRequest } from "./domain.ts";

const valid = { procedureCode: "MRI-LUMBAR", estimatedCost: 1200, urgency: "routine", clinicalNote: "" };

describe("validateNewRequest", () => {
  it("accepts a valid routine request", () => {
    assert.equal(validateNewRequest(valid).ok, true);
  });
  for (const [cost, ok] of [[0, false], [1, true], [100000, true], [100001, false], [12.5, false]] as const) {
    it(`estimatedCost ${cost} -> ${ok ? "accepted" : "rejected"} (boundary)`, () => {
      assert.equal(validateNewRequest({ ...valid, estimatedCost: cost }).ok, ok);
    });
  }
  it("rejects an unknown procedure code", () => {
    const r = validateNewRequest({ ...valid, procedureCode: "XRAY-ANKLE" });
    assert.equal(r.ok, false);
    if (!r.ok) assert.equal(r.errors[0]?.field, "procedureCode");
  });
  it("requires a 20-character note on urgent requests", () => {
    assert.equal(validateNewRequest({ ...valid, urgency: "urgent", clinicalNote: "x".repeat(19) }).ok, false);
    assert.equal(validateNewRequest({ ...valid, urgency: "urgent", clinicalNote: "x".repeat(20) }).ok, true);
  });
  it("reports every invalid field, not just the first", () => {
    const r = validateNewRequest({ procedureCode: "?", estimatedCost: -1, urgency: "soon" });
    assert.equal(r.ok, false);
    if (!r.ok) assert.deepEqual(r.errors.map((e) => e.field), ["procedureCode", "estimatedCost", "urgency"]);
  });
});

describe("validateDecision", () => {
  it("lets an approval through without a reason", () => {
    assert.equal(validateDecision({ decision: "approve" }).ok, true);
  });
  it("needs a 10-character reason to deny", () => {
    assert.equal(validateDecision({ decision: "deny", reason: "too short" }).ok, false);
    assert.equal(validateDecision({ decision: "deny", reason: "not covered" }).ok, true);
  });
});

describe("state and analytics helpers", () => {
  it("only lets submitted requests be decided", () => {
    assert.equal(canDecide("submitted"), true);
    assert.equal(canDecide("approved"), false);
  });
  it("bands cost", () => {
    assert.deepEqual([999, 1000, 9999, 10000].map(costBand), ["under-1k", "1k-10k", "1k-10k", "10k-plus"]);
  });
  it("keeps the clinical note text out of the summary", () => {
    const s = summarize({ number: "CR-000001", procedureCode: "CT-HEAD", estimatedCost: 500, urgency: "urgent", status: "submitted", clinicalNote: "Patient Jane Doe, DOB 1980-02-02" });
    assert.ok(!s.includes("Jane"));
    assert.ok(s.includes("32 characters"));
  });
});
