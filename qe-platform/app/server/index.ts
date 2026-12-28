import { randomUUID } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import express, { type NextFunction, type Request, type Response } from "express";
import { apiRouter } from "./api.ts";
import { authRouter } from "./auth.ts";
import { config } from "./config.ts";
import { migrate } from "./db.ts";
import { idpRouter } from "./idp.ts";
import { problem } from "./problem.ts";

export const app = express();
app.disable("x-powered-by");

// One id per request, echoed back and written to every log line, so a single
// request can be followed from the browser trace to the API log to the DB row.
app.use((req, res, next) => {
  const id = (req.headers["x-request-id"] as string | undefined) ?? randomUUID();
  res.set("X-Request-Id", id);
  res.set("X-Content-Type-Options", "nosniff");
  const start = performance.now();
  res.on("finish", () => {
    if (req.path.startsWith("/assets")) return;
    console.log(JSON.stringify({ level: "info", msg: "request", requestId: id, method: req.method, path: req.path, status: res.statusCode, ms: Math.round(performance.now() - start) }));
  });
  next();
});

app.use("/idp", idpRouter);
app.use("/auth", authRouter);
app.use("/api", express.json({ limit: "32kb" }), (_req, res, next) => {
  res.set("Cache-Control", "no-store");
  next();
}, apiRouter);
app.use("/api", (_req, res) => problem(res, 404, "not-found", "Not found", "No such endpoint."));

// The SPA: static assets, and index.html for every client-side route.
const dist = new URL("../web/dist/", import.meta.url);
if (existsSync(dist)) {
  app.use(express.static(dist.pathname, { index: false }));
  const html = readFileSync(new URL("index.html", dist), "utf8").replace(
    "</head>",
    `<script>window.__CAREFLOW__=${JSON.stringify({ uiVariant: config.uiVariant })}</script></head>`,
  );
  app.get(/^\/(?!api|auth|idp).*/, (_req, res) => res.type("html").send(html));
}

app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  const e = err as { type?: string; status?: number };
  if (e.type === "entity.parse.failed") return problem(res, 400, "malformed-json", "Malformed JSON", "The request body is not valid JSON.");
  if (e.type === "entity.too.large") return problem(res, 413, "too-large", "Payload too large", "The request body is over 32 KB.");
  console.error(JSON.stringify({ level: "error", msg: String(err), requestId: res.getHeader("X-Request-Id") }));
  problem(res, 500, "internal", "Internal error", "Something went wrong.");
});

await migrate();
app.listen(config.port, () => {
  console.log(JSON.stringify({ level: "info", msg: "careflow listening", url: config.baseUrl, uiVariant: config.uiVariant, fault: config.fault || "none" }));
});
