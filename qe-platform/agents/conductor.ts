/**
 * CONDUCTOR: runs every agent on every change, each doing its own part.
 *
 *   dev lane   1. Atlas     what changed, and what must run because of it
 *              2. Sentinel  typecheck, unit tests, API contract, diff review (fail fast)
 *   qa lane    3. Scribe    requirements -> test plan + traceability
 *              4. Forge     plan -> Playwright specs (--ci: check they are in sync instead)
 *              5. Playwright the selected projects / tags
 *              6. Medic     triage every failure; heal locator drift; file defects
 *              7. Herald    report + release decision
 *
 * Usage:
 *   npm run agents                      local: regenerate specs, run the impacted scope
 *   npm run agents -- --full            full regression
 *   npm run agents -- --ci              CI mode: Forge checks instead of writing, NO-GO exits 1
 *   npm run agents -- --simulate=ui-change     relabel a button (Medic should heal it)
 *   npm run agents -- --simulate=product-bug   approve stores "denied" (Medic must NOT heal it)
 */
import { spawnSync } from "node:child_process";
import { log, ROOT } from "./core/io.ts";
import { runAtlas, type Impact } from "./dev/atlas.ts";
import { runSentinel } from "./dev/sentinel.ts";
import { runForge } from "./qa/forge.ts";
import { runHerald } from "./qa/herald.ts";
import { runMedic } from "./qa/medic.ts";
import { runScribe } from "./qa/scribe.ts";

const AGENT = "conductor";
const args = process.argv.slice(2);
const ci = args.includes("--ci") || !!process.env.CI;
const full = args.includes("--full");
const simulate = args.find((a) => a.startsWith("--simulate="))?.split("=")[1];

if (simulate === "ui-change") process.env.CAREFLOW_UI_VARIANT = "v2";
else if (simulate === "product-bug") process.env.CAREFLOW_FAULT = "approve-status";
else if (simulate) throw new Error(`unknown --simulate=${simulate}; use ui-change or product-bug`);
if (simulate) process.env.QE_PORT ??= "3110"; // a separate server, so a dev server on 3100 is not reused

const stage = (n: number, name: string) => log(AGENT, `── ${n}. ${name} ${"─".repeat(Math.max(0, 50 - name.length))}`);

stage(1, "Atlas (dev): change impact");
const atlas = runAtlas({ full: full || !!simulate });
const impact = atlas.details as Impact;

stage(2, "Sentinel (dev): build gate");
// In CI the dev lane is its own job; the QA job passes --skip-sentinel instead of repeating it.
const sentinel = args.includes("--skip-sentinel") ? { status: "skipped" } : runSentinel();
if (sentinel.status === "fail") {
  log(AGENT, "Sentinel failed: skipping the E2E stages (fail fast). Fix the build first.");
  process.exit(1);
}

stage(3, "Scribe (qa): requirements -> plan");
await runScribe();

stage(4, `Forge (qa): plan -> specs${ci ? " (check mode)" : ""}`);
const forge = await runForge({ check: ci });

const pw = impact.playwright;
let ran = false;
if (pw.projects.length) {
  stage(5, `Playwright: ${pw.full ? "full suite" : `${pw.projects.join(", ")}${pw.grep ? ` [${pw.grep}]` : ""}`}`);
  const pwArgs = ["playwright", "test", ...pw.projects.map((p) => `--project=${p}`)];
  if (pw.grep) pwArgs.push(`--grep=${pw.grep}`);
  const res = spawnSync("npx", pwArgs, { cwd: ROOT, stdio: "inherit", env: process.env });
  ran = true;
  log(AGENT, `Playwright exited ${res.status}`);
} else {
  stage(5, "Playwright: nothing impacted, skipped");
}

if (ran) {
  stage(6, "Medic (qa): triage and self-heal");
  // Healing only edits this checkout: in CI the result is a patch artifact for review, never a commit.
  await runMedic({ heal: true });
}

stage(7, "Herald (qa): report and release decision");
const summary = ran ? runHerald() : undefined;
if (!forge.ok) log(AGENT, "Forge drift: generated specs are out of date.");
const verdict = summary?.verdict ?? "GO";
log(AGENT, `done: ${verdict}`);
if (ci && (verdict === "NO-GO" || !forge.ok)) process.exit(1);
