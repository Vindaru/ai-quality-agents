import { expect, test } from "../../src/fixtures.ts";
import { aRequest } from "../../src/data/factory.ts";
import { CareflowApi } from "../../src/api/client.ts";
import { OAuthErrorSchema, TokenResponseSchema } from "../../src/api/schemas.ts";
import { pkcePair, QA_CLIENT } from "../../src/auth/oauth.ts";

// Authorization is probed directly through HTTP, never through the login screen.
test.describe("OAuth 2.0 / OIDC flow", { tag: ["@security", "@REQ-103"] }, () => {
  test("discovery document advertises code flow with S256 PKCE only", async ({ request }) => {
    const doc = await (await request.get("/idp/.well-known/openid-configuration")).json();
    expect(doc.response_types_supported).toEqual(["code"]);
    expect(doc.code_challenge_methods_supported).toEqual(["S256"]);
    const jwks = await (await request.get("/idp/jwks")).json();
    expect(jwks.keys[0]).toMatchObject({ kty: "RSA", alg: "RS256", use: "sig" });
  });

  test("a wrong PKCE verifier is rejected", async ({ oauth }) => {
    const { challenge } = pkcePair();
    const code = await oauth.authorizeAndLogin("member", { challenge });
    const res = await oauth.exchangeCode(code, pkcePair().verifier);
    expect(res.status()).toBe(400);
    expect(OAuthErrorSchema.parse(await res.json()).error).toBe("invalid_grant");
  });

  test("an authorization code works exactly once", async ({ oauth }) => {
    const { verifier, challenge } = pkcePair();
    const code = await oauth.authorizeAndLogin("member", { challenge });
    expect((await oauth.exchangeCode(code, verifier)).status()).toBe(200);
    const replay = await oauth.exchangeCode(code, verifier);
    expect(replay.status()).toBe(400);
    expect((await replay.json()).error).toBe("invalid_grant");
  });

  test("an unregistered redirect URI is refused without redirecting", async ({ request }) => {
    const res = await request.get("/idp/authorize", {
      params: { response_type: "code", client_id: QA_CLIENT, redirect_uri: "https://evil.example/cb", code_challenge: pkcePair().challenge, code_challenge_method: "S256" },
      maxRedirects: 0,
    });
    expect(res.status()).toBe(400);
    expect(res.headers()["location"]).toBeUndefined();
  });

  test("plain (non-S256) PKCE is refused", async ({ request }) => {
    const res = await request.get("/idp/authorize", {
      params: { response_type: "code", client_id: QA_CLIENT, redirect_uri: "http://localhost/qa-callback", code_challenge: "abc", code_challenge_method: "plain", state: "s1" },
      maxRedirects: 0,
    });
    expect(res.status()).toBe(302);
    const loc = new URL(res.headers()["location"]!);
    expect(loc.searchParams.get("error")).toBe("invalid_request");
    expect(loc.searchParams.get("state")).toBe("s1");
  });

  test("refresh tokens rotate: the old one stops working", async ({ oauth }) => {
    const first = await oauth.tokensFor("member");
    const refreshed = await oauth.token({ grant_type: "refresh_token", refresh_token: first.refresh_token, client_id: QA_CLIENT });
    expect(refreshed.status()).toBe(200);
    TokenResponseSchema.parse(await refreshed.json());
    const reused = await oauth.token({ grant_type: "refresh_token", refresh_token: first.refresh_token, client_id: QA_CLIENT });
    expect(reused.status()).toBe(400);
  });

  test("a member asking for the reviewer scope does not get it", async ({ oauth }) => {
    const tokens = await oauth.tokensFor("member", ["openid", "requests:read", "requests:review"]);
    expect(tokens.scope.split(" ")).toEqual(["openid", "requests:read"]);
  });
});

test.describe("Authorization boundaries", { tag: ["@security", "@REQ-103"] }, () => {
  test("no token: 401 with a WWW-Authenticate challenge", async ({ anonApi }) => {
    const res = await anonApi.listRequests();
    expect(res.status()).toBe(401);
    expect(res.headers()["www-authenticate"]).toContain('error="invalid_token"');
  });

  test("a tampered token is rejected", async ({ oauth }) => {
    const { access_token } = await oauth.tokensFor("member");
    const [h, p, s] = access_token.split(".");
    const claims = JSON.parse(Buffer.from(p!, "base64url").toString());
    claims.role = "reviewer";
    claims.scope += " requests:review";
    const forged = `${h}.${Buffer.from(JSON.stringify(claims)).toString("base64url")}.${s}`;
    const api = await CareflowApi.withToken(forged);
    expect((await api.listRequests()).status()).toBe(401);
    await api.dispose();
  });

  test("a token signed with alg=none is rejected", async () => {
    const enc = (o: object) => Buffer.from(JSON.stringify(o)).toString("base64url");
    const api = await CareflowApi.withToken(`${enc({ alg: "none" })}.${enc({ sub: "u-casey", role: "reviewer", scope: "requests:review" })}.`);
    expect((await api.listRequests()).status()).toBe(401);
    await api.dispose();
  });

  test("a member cannot read another member's request (404, not 403)", async ({ data, otherMemberApi }) => {
    const req = await data.submittedRequest();
    expect((await otherMemberApi.getRequest(req.id)).status()).toBe(404);
    expect((await otherMemberApi.summary(req.id)).status()).toBe(404);
  });

  test("a member cannot decide or read the audit log", async ({ data, memberApi }) => {
    const req = await data.submittedRequest();
    const decide = await memberApi.decide(req.id, "approve");
    expect(decide.status()).toBe(403);
    expect(decide.headers()["www-authenticate"]).toContain('error="insufficient_scope"');
    expect((await memberApi.audit(req.id)).status()).toBe(403);
  });

  test("a reviewer cannot submit requests", async ({ reviewerApi }) => {
    expect((await reviewerApi.createRequest(aRequest())).status()).toBe(403);
  });

  test("a read-only token cannot create", async ({ oauth }) => {
    const { access_token } = await oauth.tokensFor("member", ["openid", "requests:read"]);
    const api = await CareflowApi.withToken(access_token);
    const res = await api.createRequest(aRequest());
    expect(res.status()).toBe(403);
    expect(res.headers()["www-authenticate"]).toContain('scope="requests:write"');
    await api.dispose();
  });
});
