/**
 * Forge's step library: plain-English Given / When / Then phrases bound to
 * code that uses the framework's fixtures and page objects (the same idea as
 * Cucumber step definitions, compiled to ordinary Playwright specs).
 *
 * A step declares the fixtures and imports it needs; Forge assembles the test
 * signature and import block from them. A phrase with no binding becomes a
 * test.fixme() that names the missing step: a visible coverage gap, never a
 * silently skipped criterion.
 */

export type Screen = "list" | "newRequest" | "detail" | undefined;

export interface StepContext {
  screen: Screen;
}

export interface Step {
  pattern: RegExp;
  fixtures?: string[] | ((m: RegExpExecArray) => string[]);
  imports?: string[];
  code: (m: RegExpExecArray, ctx: StepContext) => string[];
}

const q = (s: string) => JSON.stringify(s);

export const IMPORTS: Record<string, string> = {
  fixtures: `import { expect, pagesFor, test } from "../../src/fixtures.ts";`,
  aRequest: `import { aRequest } from "../../src/data/factory.ts";`,
  CareflowApi: `import { CareflowApi, parseSse } from "../../src/api/client.ts";`,
  oauth: `import { ALL_SCOPES, pkcePair } from "../../src/auth/oauth.ts";`,
  USERS: `import { USERS } from "../../src/env.ts";`,
};

export const GIVEN: Step[] = [
  { pattern: /^a signed-in member viewing their request$/, fixtures: ["memberPage", "data"], code: () => ["const p = pagesFor(memberPage);", "const req = await data.submittedRequest();", "await p.detail.open(req.id);"] },
  { pattern: /^a signed-in (member|reviewer)$/, fixtures: (m) => [`${m[1]}Page`], code: (m) => [`const p = pagesFor(${m[1]}Page);`] },
  { pattern: /^a submitted request$/, fixtures: ["data"], code: () => ["const req = await data.submittedRequest();"] },
  { pattern: /^a decided request$/, fixtures: ["data"], code: () => ["const req = await data.decidedRequest();"] },
  { pattern: /^a request with a clinical note$/, fixtures: ["data"], code: () => [`const note = "Synthetic note: knee pain after a cycling fall last spring.";`, "const req = await data.submittedRequest({ clinicalNote: note });"] },
  { pattern: /^a member's (?:API )?token$/, fixtures: ["memberApi"], code: () => ["const api = memberApi;"] },
  { pattern: /^no token$/, fixtures: ["anonApi"], code: () => ["const api = anonApi;"] },
  {
    pattern: /^a token without the ([\w:]+) scope$/,
    fixtures: ["oauth"],
    imports: ["CareflowApi", "oauth"],
    code: (m) => [
      `const { access_token } = await oauth.tokensFor("member", ALL_SCOPES.filter((s) => s !== ${q(m[1]!)}));`,
      "const api = await CareflowApi.withToken(access_token);",
    ],
  },
  {
    pattern: /^a token whose payload was tampered with$/,
    fixtures: ["oauth"],
    imports: ["CareflowApi"],
    code: () => [
      `const [h, payload, sig] = (await oauth.tokensFor("member")).access_token.split(".");`,
      `const claims = { ...JSON.parse(Buffer.from(payload!, "base64url").toString()), role: "reviewer" };`,
      "const api = await CareflowApi.withToken(`${h}.${Buffer.from(JSON.stringify(claims)).toString(\"base64url\")}.${sig}`);",
    ],
  },
  {
    pattern: /^an authorization code that was already exchanged$/,
    fixtures: ["oauth"],
    imports: ["oauth"],
    code: () => [
      "const { verifier, challenge } = pkcePair();",
      `const code = await oauth.authorizeAndLogin("member", { challenge });`,
      "expect((await oauth.exchangeCode(code, verifier)).status()).toBe(200);",
    ],
  },
];

export const WHEN: Step[] = [
  {
    pattern: /^they submit an? (routine|urgent) request for "(.+)" costing (\d+)$/,
    code: (m, ctx) => ((ctx.screen = "detail"), ["await p.newRequest.open();", `await p.newRequest.submit({ procedure: ${q(m[2]!)}, cost: ${m[3]}, urgency: ${q(m[1]!)} });`]),
  },
  {
    pattern: /^they submit a request without choosing a procedure$/,
    code: (_m, ctx) => ((ctx.screen = "newRequest"), ["await p.newRequest.open();", "await p.newRequest.submit({ cost: 1200 });"]),
  },
  {
    pattern: /^they submit an urgent request with a (\d+)-character clinical note$/,
    code: (m, ctx) => ((ctx.screen = "newRequest"), ["await p.newRequest.open();", `await p.newRequest.submit({ procedure: "MRI, lumbar spine", cost: 1200, urgency: "urgent", note: "x".repeat(${m[1]}) });`]),
  },
  {
    pattern: /^the reviewer approves it$/,
    code: (_m, ctx) => ((ctx.screen = "detail"), ["await p.detail.open(req.id);", "await p.detail.approve();"]),
  },
  {
    pattern: /^the reviewer denies it with the reason "(.+)"$/,
    code: (m, ctx) => ((ctx.screen = "detail"), ["await p.detail.open(req.id);", `await p.detail.deny(${q(m[1]!)});`]),
  },
  { pattern: /^they create a request through the API$/, imports: ["aRequest"], code: () => ["const res = await api.createRequest(aRequest());", "const created = await res.json();"] },
  { pattern: /^the client creates a request$/, imports: ["aRequest"], code: () => ["const res = await api.createRequest(aRequest());"] },
  { pattern: /^(?:a|the) client lists requests$/, code: () => ["const res = await api.listRequests();"] },
  {
    pattern: /^they read another member's request$/,
    fixtures: ["otherMemberApi"],
    imports: ["aRequest"],
    code: () => ["const other = await otherMemberApi.createOk(aRequest());", "const res = await api.getRequest(other.id);"],
  },
  { pattern: /^a reviewer decides it again through the API$/, fixtures: ["reviewerApi"], code: () => [`const res = await reviewerApi.decide(req.id, "deny", "Second decision attempt");`] },
  { pattern: /^a reviewer approves it through the API$/, fixtures: ["reviewerApi"], code: () => [`const res = await reviewerApi.decide(req.id, "approve");`, "expect(res.status()).toBe(200);"] },
  { pattern: /^it is exchanged again$/, code: () => ["const res = await oauth.exchangeCode(code, verifier);"] },
  {
    pattern: /^the summary is streamed through the API$/,
    fixtures: ["memberApi"],
    imports: ["CareflowApi"],
    code: () => [
      "const res = await memberApi.summary(req.id);",
      "const events = parseSse(await res.text());",
      `const text = events.filter((e) => e.event === "token").map((e) => (e.data as { text: string }).text).join("");`,
    ],
  },
  { pattern: /^they generate the summary$/, code: () => ["await p.detail.generateSummary();"] },
];

export const THEN: Step[] = [
  { pattern: /^they see the confirmation "(.+)"$/, code: (m) => [`await p.detail.expectConfirmation(${q(m[1]!)});`] },
  { pattern: /^(?:the request status|the request status is) "(\w+)"$/, code: (m) => [`await p.detail.expectStatus(${q(m[1]!)});`] },
  {
    pattern: /^they see the field error "(.+)"$/,
    code: (m, ctx) => [ctx.screen === "detail" ? `await p.detail.expectDecisionError(${q(m[1]!)});` : `await p.newRequest.expectFieldError(${q(m[1]!)});`],
  },
  {
    pattern: /^the response is (\d{3})(?: with an? ([\w-]+) header| with error "(\w+)")?$/,
    code: (m) => {
      const lines = [`expect(res.status()).toBe(${m[1]});`];
      if (m[2]) lines.push(`expect(res.headers()[${q(m[2].toLowerCase())}]).toBeTruthy();`);
      if (m[3]) lines.push(`expect(res.headers()["www-authenticate"]).toContain(${q(`error="${m[3]}"`)});`);
      return lines;
    },
  },
  {
    pattern: /^the stored row has status "(\w+)"$/,
    fixtures: ["db"],
    code: (m) => [`const row = await db.one<{ status: string }>("SELECT status FROM care_requests WHERE id = $1", [created.id]);`, `expect(row.status).toBe(${q(m[1]!)});`],
  },
  {
    pattern: /^an audit entry "(\w+)" is written for it$/,
    fixtures: ["db"],
    code: (m) => [
      `const audit = await db.rows<{ action: string }>("SELECT action FROM audit_log WHERE request_id = $1", [created.id]);`,
      `expect(audit.map((a) => a.action)).toContain(${q(m[1]!)});`,
    ],
  },
  {
    pattern: /^one analytics fact row is written with a hashed member id$/,
    fixtures: ["warehouse"],
    imports: ["USERS"],
    code: () => [
      "const facts = await warehouse.factsFor(req.number);",
      "expect(facts).toHaveLength(1);",
      "expect(facts[0]!.member_hash).toMatch(/^[0-9a-f]{64}$/);",
      "expect(facts[0]!.member_hash).not.toContain(USERS.member.id);",
    ],
  },
  {
    pattern: /^the token endpoint answers (\d{3}) "(\w+)"$/,
    code: (m) => [`expect(res.status()).toBe(${m[1]});`, `expect((await res.json()).error).toBe(${q(m[2]!)});`],
  },
  { pattern: /^the stream ends with a "(\w+)" event$/, code: (m) => [`expect(events.at(-1)?.event).toBe(${q(m[1]!)});`] },
  {
    pattern: /^contains no text from the clinical note$/,
    code: () => [
      "// Output guard: no run of three words from the note may appear in the summary.",
      `const words = note.toLowerCase().replace(/[^a-z ]/g, "").split(" ");`,
      "for (let i = 0; i + 3 <= words.length; i++) expect(text.toLowerCase()).not.toContain(words.slice(i, i + 3).join(\" \"));",
    ],
  },
  { pattern: /^they see text containing the request number$/, code: () => ["await p.detail.expectSummaryContains(req.number);"] },
];

/**
 * Bindings from rule subjects / actions (Scribe's words) to API calls.
 * A rule-derived case whose subject has no binding becomes a fixme gap.
 */
export const FIELD_BINDINGS: Record<string, { op: "create" | "deny"; field: string; base?: Record<string, unknown>; asLength?: boolean }> = {
  "procedure code": { op: "create", field: "procedureCode" },
  "estimated cost": { op: "create", field: "estimatedCost" },
  "clinical note": { op: "create", field: "clinicalNote", base: { urgency: "urgent" }, asLength: true },
  "denial reason": { op: "deny", field: "reason", asLength: true },
};

export const ACTION_BINDINGS: Record<string, { fixtures: string[]; code: (actor: string) => string[] }> = {
  "submit care requests": {
    fixtures: [],
    code: (actor) => [`const res = await ${actor}Api.createRequest(aRequest());`],
  },
  "approve or deny care requests": {
    fixtures: ["data"],
    code: (actor) => ["const req = await data.submittedRequest();", `const res = await ${actor}Api.decide(req.id, "approve");`],
  },
  "read the audit log": {
    fixtures: ["data"],
    code: (actor) => ["const req = await data.submittedRequest();", `const res = await ${actor}Api.audit(req.id);`],
  },
};
