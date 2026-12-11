import { createHash, randomBytes } from "node:crypto";
import { expect, request as pwRequest, type APIRequestContext } from "@playwright/test";
import { BASE_URL, DEMO_PASSWORD, USERS, type Persona } from "../env.ts";
import { TokenResponseSchema, type TokenResponse } from "../api/schemas.ts";

export const QA_CLIENT = "careflow-qa";
export const QA_REDIRECT = "http://localhost/qa-callback";
export const ALL_SCOPES = ["openid", "profile", "requests:read", "requests:write", "requests:review"];

export function pkcePair() {
  const verifier = randomBytes(32).toString("base64url");
  return { verifier, challenge: createHash("sha256").update(verifier).digest("base64url") };
}

/**
 * Run the authorization code flow with PKCE over plain HTTP: no browser, no
 * login screen. Steps are exposed separately so security tests can break each
 * one on purpose (wrong verifier, replayed code, foreign redirect URI).
 */
export class OAuthClient {
  constructor(private readonly http: APIRequestContext) {}

  static async create() {
    return new OAuthClient(await pwRequest.newContext({ baseURL: BASE_URL }));
  }

  async authorizeAndLogin(persona: Persona, opts: { scopes?: string[]; challenge: string; state?: string; redirectUri?: string }) {
    const params = {
      response_type: "code",
      client_id: QA_CLIENT,
      redirect_uri: opts.redirectUri ?? QA_REDIRECT,
      scope: (opts.scopes ?? ALL_SCOPES).join(" "),
      state: opts.state ?? randomBytes(8).toString("hex"),
      code_challenge: opts.challenge,
      code_challenge_method: "S256",
    };
    const res = await this.http.post("/idp/login", {
      form: { ...params, username: USERS[persona].username, password: DEMO_PASSWORD },
      maxRedirects: 0,
    });
    expect(res.status(), "IdP login should redirect back with a code").toBe(302);
    const location = new URL(res.headers().location!);
    expect(location.searchParams.get("state")).toBe(params.state);
    return location.searchParams.get("code")!;
  }

  token(form: Record<string, string>) {
    return this.http.post("/idp/token", { form });
  }

  exchangeCode(code: string, verifier: string, redirectUri = QA_REDIRECT) {
    return this.token({ grant_type: "authorization_code", code, client_id: QA_CLIENT, redirect_uri: redirectUri, code_verifier: verifier });
  }

  /** Happy path: a validated token response for the persona. */
  async tokensFor(persona: Persona, scopes?: string[]): Promise<TokenResponse> {
    const { verifier, challenge } = pkcePair();
    const code = await this.authorizeAndLogin(persona, { scopes, challenge });
    const res = await this.exchangeCode(code, verifier);
    expect(res.status()).toBe(200);
    return TokenResponseSchema.parse(await res.json());
  }

  async dispose() {
    await this.http.dispose();
  }
}
