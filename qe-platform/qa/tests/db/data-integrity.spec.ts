import { createHash } from "node:crypto";
import { expect, test } from "../../src/fixtures.ts";
import { USERS } from "../../src/env.ts";

// Confirm what the application actually wrote, not what the API said it wrote.
test.describe("Data integrity", { tag: ["@db", "@REQ-101", "@REQ-102"] }, () => {
  test("a created request is stored exactly as submitted, with an audit row", async ({ data, db }) => {
    const req = await data.submittedRequest({ procedureCode: "CT-HEAD", estimatedCost: 4321, urgency: "urgent", clinicalNote: "Synthetic urgent note, long enough." });
    const row = await db.one<{ member_id: string; procedure_code: string; estimated_cost: number; urgency: string; status: string; decided_at: Date | null }>(
      `SELECT member_id, procedure_code, estimated_cost, urgency, status, decided_at FROM care_requests WHERE id = $1`,
      [req.id],
    );
    expect(row).toEqual({ member_id: USERS.member.id, procedure_code: "CT-HEAD", estimated_cost: 4321, urgency: "urgent", status: "submitted", decided_at: null });
    const audit = await db.rows<{ action: string; actor_id: string }>(`SELECT action, actor_id FROM audit_log WHERE request_id = $1`, [req.id]);
    expect(audit).toEqual([{ action: "submitted", actor_id: USERS.member.id }]);
  });

  test("a decision updates the row, appends audit and loads one warehouse fact without the raw member id", async ({ data, reviewerApi, db, warehouse }) => {
    const req = await data.submittedRequest({ estimatedCost: 15000 });
    await reviewerApi.decideOk(req.id, "deny", "Outside the plan's coverage");

    const row = await db.one<{ status: string; decided_by: string; decision_reason: string }>(
      `SELECT status, decided_by, decision_reason FROM care_requests WHERE id = $1`, [req.id]);
    expect(row).toEqual({ status: "denied", decided_by: USERS.reviewer.id, decision_reason: "Outside the plan's coverage" });

    const actions = await db.rows<{ action: string }>(`SELECT action FROM audit_log WHERE request_id = $1 ORDER BY id`, [req.id]);
    expect(actions.map((a) => a.action)).toEqual(["submitted", "denied"]);

    const facts = await warehouse.factsFor(req.number);
    expect(facts).toHaveLength(1);
    const fact = facts[0]!;
    expect(fact).toMatchObject({ procedure_code: "MRI-LUMBAR", cost_band: "10k-plus", status: "denied", urgency: "routine" });
    expect(fact.member_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(fact.member_hash).not.toContain(USERS.member.id);
    expect(fact.member_hash).not.toBe(createHash("sha256").update(USERS.member.id).digest("hex")); // salted, not a bare hash
    expect(Number(fact.decision_hours)).toBeGreaterThanOrEqual(0);
  });

  test("two concurrent decisions: exactly one wins, one fact row", async ({ data, reviewerApi, oauth, db }) => {
    const req = await data.submittedRequest();
    const { CareflowApi } = await import("../../src/api/client.ts");
    const second = await CareflowApi.withToken((await oauth.tokensFor("reviewer")).access_token);
    const [a, b] = await Promise.all([reviewerApi.decide(req.id, "approve"), second.decide(req.id, "deny", "Duplicate of another request")]);
    expect([a.status(), b.status()].sort()).toEqual([200, 409]);
    const { n } = await db.one<{ n: string }>(`SELECT count(*) AS n FROM analytics.request_facts WHERE request_number = $1`, [req.number]);
    expect(Number(n)).toBe(1);
    await second.dispose();
  });

  test("schema constraints hold even if the API is bypassed", async ({ db }) => {
    await expect(
      db.rows(`INSERT INTO care_requests (number, member_id, procedure_code, estimated_cost, urgency) VALUES ('CR-X', 'u-alex', 'CT-HEAD', 0, 'routine')`),
    ).rejects.toThrow(/check constraint/);
  });
});
