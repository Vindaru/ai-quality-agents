/**
 * Two ways in, one set of authorization rules:
 *  - the SPA uses a backend-for-frontend (BFF) session: the server runs the
 *    code flow, keeps the tokens, and gives the browser an httpOnly cookie
 *  - API clients send `Authorization: Bearer <access token>`
 * Either way the request ends up with the same verified claims.
 */
import express, { type NextFunction, type Request, type Response } from "express";
import { config } from "./config.ts";
import { exchange, pkceChallenge, randomToken, verifyAccessToken, type AccessClaims } from "./idp.ts";
import { problem } from "./problem.ts";

const WEB_CLIENT = "careflow-web";
const CALLBACK = `${config.baseUrl}/auth/callback`;
const SESSION_COOKIE = "cf_session";

const pendingLogins = new Map<string, { verifier: string; returnTo: string; expiresAt: number }>();
const sessions = new Map<string, { accessToken: string; claims: AccessClaims }>();

declare module "express-serve-static-core" {
  interface Request {
    user?: AccessClaims;
  }
}

function readCookie(req: Request, name: string): string | undefined {
  const header = req.headers.cookie ?? "";
  for (const part of header.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return decodeURIComponent(v.join("="));
  }
  return undefined;
}

export const authRouter = express.Router();

authRouter.get("/login", (req, res) => {
  const verifier = randomToken();
  const state = randomToken();
  const returnTo = typeof req.query.returnTo === "string" && req.query.returnTo.startsWith("/") && !req.query.returnTo.startsWith("//")
    ? req.query.returnTo
    : "/";
  pendingLogins.set(state, { verifier, returnTo, expiresAt: Date.now() + 5 * 60_000 });
  const url = new URL(`${config.baseUrl}/idp/authorize`);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: WEB_CLIENT,
    redirect_uri: CALLBACK,
    scope: "openid profile requests:read requests:write requests:review",
    state,
    code_challenge: pkceChallenge(verifier),
    code_challenge_method: "S256",
  }).toString();
  res.redirect(302, url.toString());
});

authRouter.get("/callback", async (req, res) => {
  const state = String(req.query.state ?? "");
  const pending = pendingLogins.get(state);
  pendingLogins.delete(state);
  if (!pending || pending.expiresAt < Date.now()) {
    res.status(400).type("text/plain").send("Login expired or state mismatch. Start again from the home page.");
    return;
  }
  if (req.query.error) {
    res.status(400).type("text/plain").send(`Login failed: ${String(req.query.error)}`);
    return;
  }
  const result = await exchange({
    grant_type: "authorization_code",
    code: String(req.query.code ?? ""),
    client_id: WEB_CLIENT,
    redirect_uri: CALLBACK,
    code_verifier: pending.verifier,
  });
  if (result.status !== 200) {
    res.status(400).type("text/plain").send("Login failed.");
    return;
  }
  const accessToken = String(result.body.access_token);
  const sid = randomToken();
  sessions.set(sid, { accessToken, claims: await verifyAccessToken(accessToken) });
  res.cookie(SESSION_COOKIE, sid, {
    httpOnly: true,
    sameSite: "lax",
    secure: config.baseUrl.startsWith("https://"),
    path: "/",
    maxAge: config.accessTokenTtlSeconds * 1000,
  });
  res.redirect(302, pending.returnTo);
});

authRouter.get("/me", async (req, res) => {
  const claims = await resolveClaims(req);
  if (!claims) {
    res.json({ authenticated: false });
    return;
  }
  res.json({ authenticated: true, user: { id: claims.sub, name: claims.name, role: claims.role, scope: claims.scope } });
});

authRouter.post("/logout", (req, res) => {
  const sid = readCookie(req, SESSION_COOKIE);
  if (sid) sessions.delete(sid);
  res.clearCookie(SESSION_COOKIE, { path: "/" });
  res.status(204).end();
});

async function resolveClaims(req: Request): Promise<AccessClaims | undefined> {
  const header = req.headers.authorization;
  if (header?.startsWith("Bearer ")) {
    try {
      return await verifyAccessToken(header.slice(7));
    } catch {
      return undefined;
    }
  }
  const sid = readCookie(req, SESSION_COOKIE);
  const session = sid ? sessions.get(sid) : undefined;
  if (!session) return undefined;
  try {
    return await verifyAccessToken(session.accessToken); // re-checks expiry on every call
  } catch {
    sessions.delete(sid!);
    return undefined;
  }
}

/** Require a valid identity and (optionally) a scope. RFC 6750 error semantics. */
export function requireAuth(scope?: string) {
  return async (req: Request, res: Response, next: NextFunction) => {
    const claims = await resolveClaims(req);
    if (!claims) {
      res.set("WWW-Authenticate", 'Bearer realm="careflow", error="invalid_token"');
      problem(res, 401, "unauthorized", "Authentication required", "Send a valid bearer token or sign in.");
      return;
    }
    if (scope && !claims.scope.split(" ").includes(scope)) {
      res.set("WWW-Authenticate", `Bearer realm="careflow", error="insufficient_scope", scope="${scope}"`);
      problem(res, 403, "insufficient-scope", "Insufficient scope", `This operation needs the ${scope} scope.`);
      return;
    }
    req.user = claims;
    next();
  };
}
