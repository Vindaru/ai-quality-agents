import { expect, request as pwRequest, type APIRequestContext, type APIResponse } from "@playwright/test";
import { BASE_URL } from "../env.ts";
import { CareRequestSchema, type CareRequest } from "./schemas.ts";

export interface NewRequestBody {
  procedureCode?: unknown;
  estimatedCost?: unknown;
  urgency?: unknown;
  clinicalNote?: unknown;
}

/**
 * Thin typed client over the REST API. Methods return the raw APIResponse so
 * a test can assert on status, headers and error payloads; the *Ok helpers
 * assert success and validate the schema for tests that only need the data.
 */
export class CareflowApi {
  private constructor(private readonly http: APIRequestContext) {}

  static async withToken(token: string | null) {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    return new CareflowApi(await pwRequest.newContext({ baseURL: BASE_URL, extraHTTPHeaders: headers }));
  }

  createRequest(body: NewRequestBody | string) {
    return this.http.post("/api/requests", typeof body === "string" ? { data: body, headers: { "Content-Type": "application/json" } } : { data: body });
  }
  getRequest(id: string) {
    return this.http.get(`/api/requests/${id}`);
  }
  listRequests(params: Record<string, string | number> = {}) {
    return this.http.get("/api/requests", { params });
  }
  decide(id: string, decision: unknown, reason?: unknown) {
    return this.http.post(`/api/requests/${id}/decision`, { data: { decision, reason } });
  }
  audit(id: string) {
    return this.http.get(`/api/requests/${id}/audit`);
  }
  summary(id: string) {
    return this.http.get(`/api/requests/${id}/summary`);
  }

  async createOk(body: NewRequestBody): Promise<CareRequest> {
    return parseOk(await this.createRequest(body), 201);
  }
  async decideOk(id: string, decision: "approve" | "deny", reason?: string): Promise<CareRequest> {
    return parseOk(await this.decide(id, decision, reason), 200);
  }

  async dispose() {
    await this.http.dispose();
  }
}

async function parseOk(res: APIResponse, status: number): Promise<CareRequest> {
  expect(res.status(), await res.text()).toBe(status);
  return CareRequestSchema.parse(await res.json());
}

/** Parse a text/event-stream body into events. */
export function parseSse(body: string): { event: string; data: unknown }[] {
  return body
    .split("\n\n")
    .filter((block) => block.trim())
    .map((block) => {
      const event = /^event: (.*)$/m.exec(block)?.[1] ?? "message";
      const data = /^data: (.*)$/m.exec(block)?.[1] ?? "null";
      return { event, data: JSON.parse(data) };
    });
}
