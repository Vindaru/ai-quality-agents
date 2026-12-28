/**
 * A small OpenID Connect provider, standing in for Okta / Entra ID / Cognito.
 *
 * It implements what the tests need to probe directly through HTTP:
 *  - authorization code flow with PKCE (S256 only), exact redirect-URI match
 *  - single-use, 60-second authorization codes (replay -> invalid_grant)
 *  - RS256 access tokens verifiable through the JWKS endpoint
 *  - scopes granted as (requested ∩ allowed for the user's role)
 *  - rotating refresh tokens
 * It is not a production IdP. The point is that the API's authorization
 * checks are exercised against real signed tokens, not mocked middleware.
 */
import { createHash, randomBytes } from "node:crypto";
import express, { type Request, type Response } from "express";
import { exportJWK, generateKeyPair, jwtVerify, SignJWT, type JWTPayload } from "jose";
import { config } from "./config.ts";
import { DEMO_USERS, type Role } from "./db.ts";

const ISSUER = `${config.baseUrl}/idp`;
export const AUDIENCE = "careflow-api";
const { publicKey, privateKey } = await generateKeyPair("RS256");
const KID = "careflow-dev-1";

const ROLE_SCOPES: Record<Role, string[]> = {
  member: ["openid", "profile", "requests:read", "requests:write"],
  reviewer: ["openid", "profile", "requests:read", "requests:review"],
};

// Public clients (no secret), so PKCE is mandatory.
const CLIENTS: Record<string, { redirectUris: string[] }> = {
  "careflow-web": { redirectUris: [`${config.baseUrl}/auth/callback`] },
  // Used by the API test suite to run the code flow without a browser.
  "careflow-qa": { redirectUris: ["http://localhost/qa-callback"] },
};

interface PendingCode {
  clientId: string;
  redirectUri: string;
  userId: string;
  scope: string;
  challenge: string;
  expiresAt: number;
  used: boolean;
}
const codes = new Map<string, PendingCode>();
const refreshTokens = new Map<string, { userId: string; scope: string; clientId: string }>();

export interface AccessClaims extends JWTPayload {
  sub: string;
  role: Role;
  name: string;
  scope: string;
}

const b64url = (buf: Buffer) => buf.toString("base64url");
export const pkceChallenge = (verifier: string) => b64url(createHash("sha256").update(verifier).digest());
export const randomToken = () => b64url(randomBytes(32));

function grantScope(role: Role, requested: string): string {
  const allowed = ROLE_SCOPES[role];
  return requested.split(/\s+/).filter((s) => allowed.includes(s)).join(" ");
}

async function issueTokens(userId: string, scope: string, clientId: string) {
  const user = DEMO_USERS.find((u) => u.id === userId)!;
  const now = Math.floor(Date.now() / 1000);
  const access = await new SignJWT({ role: user.role, name: user.displayName, scope })
    .setProtectedHeader({ alg: "RS256", kid: KID })
    .setIssuer(ISSUER)
    .setAudience(AUDIENCE)
    .setSubject(user.id)
    .setIssuedAt(now)
    .setExpirationTime(now + config.accessTokenTtlSeconds)
    .sign(privateKey);
  const idToken = await new SignJWT({ name: user.displayName, preferred_username: user.username })
    .setProtectedHeader({ alg: "RS256", kid: KID })
    .setIssuer(ISSUER)
    .setAudience(clientId)
    .setSubject(user.id)
    .setIssuedAt(now)
    .setExpirationTime(now + 300)
    .sign(privateKey);
  const refresh = randomToken();
  refreshTokens.set(refresh, { userId, scope, clientId });
  return {
    access_token: access,
    token_type: "Bearer",
    expires_in: config.accessTokenTtlSeconds,
    scope,
    id_token: idToken,
    refresh_token: refresh,
  };
}

export async function verifyAccessToken(token: string): Promise<AccessClaims> {
  const { payload } = await jwtVerify(token, publicKey, { issuer: ISSUER, audience: AUDIENCE, algorithms: ["RS256"] });
  return payload as AccessClaims;
}

type TokenResult = { status: number; body: Record<string, unknown> };
const oauthError = (status: number, error: string, description: string): TokenResult => ({
  status,
  body: { error, error_description: description },
});

/** Token endpoint logic, shared by the HTTP route and the BFF callback. */
export async function exchange(params: Record<string, string | undefined>): Promise<TokenResult> {
  if (params.grant_type === "authorization_code") {
    const pending = params.code ? codes.get(params.code) : undefined;
    if (!pending || pending.expiresAt < Date.now()) return oauthError(400, "invalid_grant", "unknown or expired code");
    if (pending.used) {
      // RFC 6749 §4.1.2: a replayed code must fail (and should revoke what it issued).
      return oauthError(400, "invalid_grant", "authorization code already used");
    }
    if (pending.clientId !== params.client_id || pending.redirectUri !== params.redirect_uri) {
      return oauthError(400, "invalid_grant", "client_id or redirect_uri does not match the authorization request");
    }
    if (!params.code_verifier || pkceChallenge(params.code_verifier) !== pending.challenge) {
      return oauthError(400, "invalid_grant", "PKCE verification failed");
    }
    pending.used = true;
    return { status: 200, body: await issueTokens(pending.userId, pending.scope, pending.clientId) };
  }
  if (params.grant_type === "refresh_token") {
    const stored = params.refresh_token ? refreshTokens.get(params.refresh_token) : undefined;
    if (!stored || stored.clientId !== params.client_id) return oauthError(400, "invalid_grant", "unknown refresh token");
    refreshTokens.delete(params.refresh_token!); // rotation: each refresh token works once
    return { status: 200, body: await issueTokens(stored.userId, stored.scope, stored.clientId) };
  }
  return oauthError(400, "unsupported_grant_type", "use authorization_code or refresh_token");
}

const escapeHtml = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function loginPage(fields: Record<string, string>, error = ""): string {
  const hidden = Object.entries(fields)
    .map(([k, v]) => `<input type="hidden" name="${escapeHtml(k)}" value="${escapeHtml(v)}">`)
    .join("");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sign in · CareFlow ID</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font-family:system-ui,sans-serif;max-width:22rem;margin:4rem auto;padding:0 1rem}label{display:block;margin:.75rem 0 .25rem}input[type=text],input[type=password]{width:100%;padding:.5rem;box-sizing:border-box}button{margin-top:1rem;padding:.5rem 1rem}[role=alert]{color:#b00020}</style>
</head><body><main><h1>CareFlow ID</h1>
${error ? `<p role="alert">${escapeHtml(error)}</p>` : ""}
<form method="post" action="/idp/login">${hidden}
<label for="username">Username</label><input id="username" name="username" type="text" autocomplete="username" required>
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button></form></main></body></html>`;
}

export const idpRouter = express.Router();
idpRouter.use(express.urlencoded({ extended: false }));

idpRouter.get("/.well-known/openid-configuration", (_req, res) => {
  res.json({
    issuer: ISSUER,
    authorization_endpoint: `${ISSUER}/authorize`,
    token_endpoint: `${ISSUER}/token`,
    jwks_uri: `${ISSUER}/jwks`,
    response_types_supported: ["code"],
    grant_types_supported: ["authorization_code", "refresh_token"],
    code_challenge_methods_supported: ["S256"],
    scopes_supported: ["openid", "profile", "requests:read", "requests:write", "requests:review"],
    id_token_signing_alg_values_supported: ["RS256"],
  });
});

idpRouter.get("/jwks", async (_req, res) => {
  res.json({ keys: [{ ...(await exportJWK(publicKey)), kid: KID, alg: "RS256", use: "sig" }] });
});

function authorizeParams(src: Record<string, unknown>) {
  const s = (k: string) => (typeof src[k] === "string" ? (src[k] as string) : "");
  return {
    client_id: s("client_id"),
    redirect_uri: s("redirect_uri"),
    response_type: s("response_type"),
    scope: s("scope"),
    state: s("state"),
    code_challenge: s("code_challenge"),
    code_challenge_method: s("code_challenge_method"),
  };
}

function checkAuthorize(p: ReturnType<typeof authorizeParams>, res: Response): boolean {
  const client = CLIENTS[p.client_id];
  // Never redirect to an unregistered URI: show the error instead (open-redirect guard).
  if (!client || !client.redirectUris.includes(p.redirect_uri)) {
    res.status(400).type("text/plain").send("invalid_request: unknown client_id or redirect_uri");
    return false;
  }
  const fail = (error: string, description: string) => {
    const url = new URL(p.redirect_uri);
    url.searchParams.set("error", error);
    url.searchParams.set("error_description", description);
    if (p.state) url.searchParams.set("state", p.state);
    res.redirect(302, url.toString());
    return false;
  };
  if (p.response_type !== "code") return fail("unsupported_response_type", "only code is supported");
  if (!p.code_challenge || p.code_challenge_method !== "S256") return fail("invalid_request", "PKCE with S256 is required");
  return true;
}

idpRouter.get("/authorize", (req: Request, res: Response) => {
  const p = authorizeParams(req.query);
  if (!checkAuthorize(p, res)) return;
  res.type("html").send(loginPage(p));
});

idpRouter.post("/login", (req: Request, res: Response) => {
  const p = authorizeParams(req.body ?? {});
  if (!checkAuthorize(p, res)) return;
  const user = DEMO_USERS.find((u) => u.username === req.body?.username);
  if (!user || req.body?.password !== config.demoPassword) {
    res.status(401).type("html").send(loginPage(p, "Incorrect username or password."));
    return;
  }
  const code = randomToken();
  codes.set(code, {
    clientId: p.client_id,
    redirectUri: p.redirect_uri,
    userId: user.id,
    scope: grantScope(user.role, p.scope || "openid"),
    challenge: p.code_challenge,
    expiresAt: Date.now() + 60_000,
    used: false,
  });
  const url = new URL(p.redirect_uri);
  url.searchParams.set("code", code);
  if (p.state) url.searchParams.set("state", p.state);
  res.redirect(302, url.toString());
});

idpRouter.post("/token", express.json(), async (req: Request, res: Response) => {
  const result = await exchange((req.body ?? {}) as Record<string, string>);
  res.status(result.status).set("Cache-Control", "no-store").json(result.body);
});
