import { expect, test } from "../../src/fixtures.ts";
import { aRequest } from "../../src/data/factory.ts";
import { CareRequestSchema, ProblemSchema, RequestListSchema } from "../../src/api/schemas.ts";

test.describe("Care requests API contract", { tag: ["@api", "@REQ-101"] }, () => {
  test("create returns 201, a Location header and a body that matches the schema", async ({ memberApi }) => {
    const res = await memberApi.createRequest(aRequest());
    expect(res.status()).toBe(201);
    const body = CareRequestSchema.parse(await res.json());
    expect(res.headers()["location"]).toBe(`/api/requests/${body.id}`);
    expect(res.headers()["content-type"]).toContain("application/json");
    expect(res.headers()["cache-control"]).toBe("no-store");
    expect(res.headers()["x-request-id"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(body).toMatchObject({ status: "submitted", procedureCode: "MRI-LUMBAR", decidedAt: null });
  });

  test("validation errors use problem+json and name every bad field", async ({ memberApi }) => {
    const res = await memberApi.createRequest({ procedureCode: "NOPE", estimatedCost: -5, urgency: "soon" });
    expect(res.status()).toBe(400);
    expect(res.headers()["content-type"]).toContain("application/problem+json");
    const problem = ProblemSchema.parse(await res.json());
    expect(problem.errors?.map((e) => e.field)).toEqual(["procedureCode", "estimatedCost", "urgency"]);
    expect(problem.traceId).toBe(res.headers()["x-request-id"]);
  });

  test("malformed JSON is a 400 problem, not a 500", async ({ memberApi }) => {
    const res = await memberApi.createRequest('{"procedureCode": ');
    expect(res.status()).toBe(400);
    expect(ProblemSchema.parse(await res.json()).title).toBe("Malformed JSON");
  });

  test("a body over 32 KB is rejected with 413", async ({ memberApi }) => {
    const res = await memberApi.createRequest(aRequest({ clinicalNote: "x".repeat(40_000) }));
    expect(res.status()).toBe(413);
  });

  test("list paginates, filters by status and validates its query", { tag: "@REQ-102" }, async ({ memberApi, reviewerApi, data }) => {
    await data.submittedRequest();
    const page = RequestListSchema.parse(await (await memberApi.listRequests({ limit: 1 })).json());
    expect(page.items).toHaveLength(1);
    expect(page.total).toBeGreaterThanOrEqual(1);

    const queue = RequestListSchema.parse(await (await reviewerApi.listRequests({ status: "submitted", limit: 100 })).json());
    expect(queue.items.every((r) => r.status === "submitted")).toBe(true);

    for (const limit of [0, 101, "ten"]) {
      const bad = await memberApi.listRequests({ limit });
      expect(bad.status(), `limit=${limit}`).toBe(400);
    }
    expect((await memberApi.listRequests({ status: "pending" })).status()).toBe(400);
  });

  test("unknown ids and unknown routes are 404 problems", async ({ memberApi }) => {
    expect((await memberApi.getRequest("00000000-0000-0000-0000-000000000000")).status()).toBe(404);
    expect((await memberApi.getRequest("not-a-uuid")).status()).toBe(404);
    const res = await memberApi.listRequests({ limit: 1 }).then(() => memberApi.audit("00000000-0000-0000-0000-000000000000"));
    expect(res.status()).toBe(403); // members lack requests:review, checked before the lookup
  });
});
