/**
 * SENTINEL: the dev-side gate. Runs before any expensive E2E work, so a broken
 * build fails in seconds, not after a ten-minute browser run.
 *
 * Checks:
 *   typecheck        tsc --noEmit over app, framework and agents
 *   unit             node:test suites (business rules, agent logic)
 *   contract         every route in app/server/api.ts is in openapi.yaml and vice versa
 *   diff review      changed lines scanned for secrets, focused tests, debug output,
 *                    SQL built from request input, destructive migrations
 */
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { parse } from "yaml";
import { isMain, log, path, QE_DIR, readJson, ROOT, writeJson } from "../core/io.ts";
import type { AgentResult } from "../core/types.ts";

const AGENT = "sentinel";

interface Check {
  name: string;
  status: "pass" | "warn" | "fail";
  detail: string;
}

function run(cmd: string, args: string[]): { ok: boolean; out: string } {
  const r = spawnSync(cmd, args, { cwd: ROOT, encoding: "utf8", env: process.env });
  return { ok: r.status === 0, out: `${r.stdout ?? ""}${r.stderr ?? ""}` };
}

export function routesFromSource(src: string): string[] {
  return [...src.matchAll(/apiRouter\.(get|post|put|patch|delete)\("([^"]+)"/g)].map((m) => `${m[1]!.toUpperCase()} /api${m[2]!.replace(/:(\w+)/g, "{$1}")}`).sort();
}

export function routesFromOpenApi(doc: { paths: Record<string, Record<string, unknown>> }): string[] {
  return Object.entries(doc.paths)
    .flatMap(([p, ops]) => Object.keys(ops).filter((k) => ["get", "post", "put", "patch", "delete"].includes(k)).map((k) => `${k.toUpperCase()} ${p}`))
    .sort();
}

export function contractCheck(): Check {
  const code = routesFromSource(readFileSync(path("app/server/api.ts"), "utf8"));
  const spec = routesFromOpenApi(parse(readFileSync(path("app/server/openapi.yaml"), "utf8")));
  const undocumented = code.filter((r) => !spec.includes(r));
  const unimplemented = spec.filter((r) => !code.includes(r));
  if (!undocumented.length && !unimplemented.length) return { name: "contract", status: "pass", detail: `${code.length} routes match openapi.yaml` };
  return { name: "contract", status: "fail", detail: [undocumented.length ? `undocumented: ${undocumented.join(", ")}` : "", unimplemented.length ? `in spec but not implemented: ${unimplemented.join(", ")}` : ""].filter(Boolean).join("; ") };
}

const DIFF_RULES: { rule: string; pattern: RegExp; where: RegExp; level: "fail" | "warn" }[] = [
  { rule: "possible secret", pattern: /(AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|sk-ant-[A-Za-z0-9-]{10,}|ghp_[A-Za-z0-9]{20,})/, where: /./, level: "fail" },
  { rule: "focused test (.only) would skip the rest of the suite", pattern: /\b(test|describe)\.only\(/, where: /^qa\//, level: "fail" },
  { rule: "SQL built from request input", pattern: /query\([^)]*`[^`]*\$\{req\./, where: /^app\/server\//, level: "fail" },
  { rule: "destructive migration", pattern: /\b(DROP\s+(TABLE|COLUMN)|TRUNCATE)\b/i, where: /\.sql$/, level: "warn" },
  { rule: "debug output in app code", pattern: /console\.(log|debug)\((?!JSON\.stringify)/, where: /^app\/(server|web)\/(?!.*index\.ts)/, level: "warn" },
  // Character classes keep this line from matching itself when Sentinel reviews its own diff.
  { rule: "new TODO/FIXME", pattern: /\b(TOD[O]|FIXM[E])\b/, where: /^(app|qa|agents)\//, level: "warn" },
];

/** Scan added lines of a unified diff (paths relative to qe-platform/). */
export function reviewDiff(diff: string): Check {
  const findings: { file: string; rule: string; level: "fail" | "warn" }[] = [];
  let file = "";
  for (const line of diff.split("\n")) {
    const header = /^\+\+\+ b\/(?:qe-platform\/)?(.+)$/.exec(line);
    if (header) {
      file = header[1]!;
      continue;
    }
    if (!line.startsWith("+") || line.startsWith("+++")) continue;
    for (const r of DIFF_RULES) if (r.where.test(file) && r.pattern.test(line)) findings.push({ file, rule: r.rule, level: r.level });
  }
  const status = findings.some((f) => f.level === "fail") ? "fail" : findings.length ? "warn" : "pass";
  return { name: "diff review", status, detail: findings.length ? findings.map((f) => `${f.level}: ${f.file}: ${f.rule}`).join("; ") : "no findings on added lines" };
}

export function runSentinel(opts: { skipUnit?: boolean } = {}): AgentResult {
  const checks: Check[] = [];
  const tsc = run("npx", ["tsc", "--noEmit", "-p", "."]);
  checks.push({ name: "typecheck", status: tsc.ok ? "pass" : "fail", detail: tsc.ok ? "no type errors" : tsc.out.split("\n").slice(0, 5).join(" ") });
  if (!opts.skipUnit) {
    const unit = run("node", ["--import", "tsx", "--test", "app/server/*.test.ts", "agents/**/*.test.ts"]);
    const pass = /# pass (\d+)/.exec(unit.out)?.[1];
    const fail = /# fail (\d+)/.exec(unit.out)?.[1];
    checks.push({ name: "unit tests", status: unit.ok ? "pass" : "fail", detail: `${pass ?? "?"} passed, ${fail ?? "?"} failed` });
  }
  checks.push(contractCheck());
  const atlas = readJson<{ details?: { diff?: string } } | null>(`${QE_DIR}/atlas.json`, null);
  checks.push(reviewDiff(atlas?.details?.diff ?? ""));
  const status = checks.some((c) => c.status === "fail") ? "fail" : checks.some((c) => c.status === "warn") ? "warn" : "pass";
  const result: AgentResult = { agent: AGENT, status, summary: checks.map((c) => `${c.name}: ${c.status}`).join(", "), details: checks };
  writeJson(`${QE_DIR}/sentinel.json`, result);
  for (const c of checks) log(AGENT, `${c.status.toUpperCase().padEnd(4)} ${c.name}: ${c.detail}`);
  return result;
}

if (isMain(import.meta.url)) {
  if (runSentinel().status === "fail") process.exit(1);
}
