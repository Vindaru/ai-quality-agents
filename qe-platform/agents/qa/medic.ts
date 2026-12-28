/**
 * MEDIC: the self-healing agent.
 *
 * Reads the Playwright JSON report and, for every failed or flaky test:
 *  1. classifies the failure from its error and page snapshot
 *       locator-drift   the element the test wants is gone, a similar one is there
 *       product-defect  the element/endpoint answered, with the wrong value
 *       environment     the app or a dependency was unreachable
 *       timing          timed out with no clear cause
 *       flaky           failed, then passed on retry
 *  2. heals ONLY locator drift, and only when every gate passes:
 *       - the spec's static quality score >= 70 (brittle tests get rewritten, not patched)
 *       - the old accessible name is absent from the page snapshot (it really changed)
 *       - exactly one candidate of the same role scores >= 0.40 and leads the
 *         runner-up by >= 0.15 (no guessing between look-alikes)
 *       - the patched test passes 3 times in a row (--repeat-each=3)
 *     The heal is a one-line change to qa/src/locators.ts, written as a patch
 *     for review. Medic never edits specs and never changes an assertion.
 *  3. never heals a product defect: it files it with evidence instead, because
 *     "fixing" the test there would hide the bug the test exists to catch.
 *  4. tracks flakiness across runs (.qe/history.json) and recommends quarantine
 *     at 2+ flaky results in the last 10 runs.
 */
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { relative } from "node:path";
import { isMain, log, path, QE_DIR, readJson, REPORT_DIR, ROOT, writeJson } from "../core/io.ts";
import { llmFromEnv } from "../core/llm.ts";
import { scoreSource } from "./quality.ts";

const AGENT = "medic";
const LOCATORS = path("qa/src/locators.ts");
export const GATES = { minQuality: 70, minConfidence: 0.4, minMargin: 0.15, verifyRuns: 3, quarantineFlakes: 2, historyWindow: 10 };

export type Category = "locator-drift" | "product-defect" | "environment" | "timing" | "flaky";

export interface Failure {
  testId: string;
  title: string;
  file: string;
  line: number;
  project: string;
  requirement?: string;
  category: Category;
  evidence: string;
  action: string;
  heal?: Heal;
}

export interface Heal {
  registryKey: string;
  role: string;
  from: string;
  to: string;
  confidence: number;
  runnerUp: number;
  qualityScore: number;
  verified: boolean;
}

// --- Playwright JSON report ------------------------------------------------

export interface PwResult {
  status: string;
  retry: number;
  duration: number;
  errors?: { message?: string }[];
  error?: { message?: string };
  attachments?: { name: string; path?: string }[];
}
export interface PwTest {
  projectName: string;
  status: "expected" | "unexpected" | "flaky" | "skipped";
  annotations: { type: string; description?: string }[];
  results: PwResult[];
}
export interface PwSpec {
  title: string;
  file: string;
  line: number;
  id: string;
  tags?: string[];
  tests: PwTest[];
}
interface PwSuite {
  title: string;
  specs?: PwSpec[];
  suites?: PwSuite[];
}
export interface PwReport {
  suites: PwSuite[];
  stats: { expected: number; unexpected: number; flaky: number; skipped: number; duration: number };
}

export function flattenReport(report: PwReport): { spec: PwSpec; test: PwTest; path: string[] }[] {
  const out: { spec: PwSpec; test: PwTest; path: string[] }[] = [];
  const visit = (suite: PwSuite, trail: string[]) => {
    for (const spec of suite.specs ?? []) for (const test of spec.tests) out.push({ spec, test, path: trail });
    for (const child of suite.suites ?? []) visit(child, [...trail, child.title]);
  };
  report.suites.forEach((s) => visit(s, [s.title]));
  return out;
}

const stripAnsi = (s: string) => s.replace(/\u001b\[[0-9;]*m/g, "");

// --- Classification ---------------------------------------------------------

export interface LocatorRef {
  kind: "role" | "label" | "testId";
  role?: string;
  name: string;
}

export function failingLocator(message: string): LocatorRef | undefined {
  let m = /getByRole\('(\w+)', \{ name: '((?:[^'\\]|\\.)*)'/.exec(message);
  if (m) return { kind: "role", role: m[1]!, name: m[2]!.replace(/\\'/g, "'") };
  m = /getByLabel\('((?:[^'\\]|\\.)*)'/.exec(message);
  if (m) return { kind: "label", name: m[1]! };
  m = /getByTestId\('([^']+)'\)/.exec(message);
  if (m) return { kind: "testId", name: m[1]! };
  return undefined;
}

export function classify(message: string): Exclude<Category, "flaky"> {
  if (/ECONNREFUSED|ECONNRESET|net::ERR_|socket hang up|getaddrinfo|webServer/.test(message)) return "environment";
  const locator = failingLocator(message);
  // Order matters. "waiting for getBy…" appears in every assertion's call log,
  // so first ask: was the element found? If it resolved and held the wrong
  // value, the product is wrong, not the locator.
  const notFound = /Received[^:\n]*:\s*<element\(s\) not found>|element\(s\) not found|strict mode violation/.test(message);
  const resolved = /locator resolved to|unexpected value/.test(message);
  if (/Expected[\s\S]*Received/.test(message) && !notFound) return "product-defect";
  if (locator && (notFound || (!resolved && /waiting for (getBy|locator)/.test(message)))) return "locator-drift";
  return "timing";
}

// --- Page snapshot candidates ----------------------------------------------

export interface AriaNode {
  role: string;
  name: string;
}

export function parseAriaSnapshot(md: string): AriaNode[] {
  const yaml = /# Page snapshot\s*```yaml\n([\s\S]*?)```/.exec(md)?.[1] ?? md;
  return [...yaml.matchAll(/^\s*- (\w+) "((?:[^"\\]|\\.)*)"/gm)].map((m) => ({ role: m[1]!, name: m[2]! }));
}

const tokens = (s: string) => new Set(s.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean));

function levenshtein(a: string, b: string): number {
  const dp = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let prev = dp[0]!;
    dp[0] = i;
    for (let j = 1; j <= b.length; j++) {
      const tmp = dp[j]!;
      dp[j] = Math.min(dp[j]! + 1, dp[j - 1]! + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = tmp;
    }
  }
  return dp[b.length]!;
}

export function similarity(a: string, b: string): number {
  const ta = tokens(a);
  const tb = tokens(b);
  const inter = [...ta].filter((t) => tb.has(t)).length;
  const jaccard = inter / (new Set([...ta, ...tb]).size || 1);
  const x = a.toLowerCase();
  const y = b.toLowerCase();
  const edit = 1 - levenshtein(x, y) / Math.max(x.length, y.length, 1);
  return Number((0.6 * jaccard + 0.4 * edit).toFixed(3));
}

const LABEL_ROLES = new Set(["textbox", "combobox", "spinbutton", "checkbox", "radio", "searchbox"]);

export function rankCandidates(ref: LocatorRef, nodes: AriaNode[]): { node: AriaNode; score: number }[] {
  const pool = nodes.filter((n) => (ref.kind === "role" ? n.role === ref.role : LABEL_ROLES.has(n.role)));
  const unique = [...new Map(pool.map((n) => [`${n.role}|${n.name}`, n])).values()];
  return unique.map((node) => ({ node, score: similarity(ref.name, node.name) })).sort((a, b) => b.score - a.score);
}

// --- Healing ----------------------------------------------------------------

function registryLine(ref: LocatorRef, src: string): { index: number; key: string } | undefined {
  const lines = src.split("\n");
  const needle =
    ref.kind === "role" ? `role: "${ref.role}", name: ${JSON.stringify(ref.name)}` : ref.kind === "label" ? `label: ${JSON.stringify(ref.name)}` : `testId: ${JSON.stringify(ref.name)}`;
  const hits = lines.map((l, i) => (l.includes(needle) ? i : -1)).filter((i) => i >= 0);
  if (hits.length !== 1) return undefined; // missing or ambiguous: a person decides
  const key = /^\s*(\w+):/.exec(lines[hits[0]!]!)?.[1] ?? "?";
  let section = "";
  for (let i = hits[0]!; i >= 0; i--) {
    const m = /^ {2}(\w+): \{$/.exec(lines[i]!);
    if (m) {
      section = m[1]!;
      break;
    }
  }
  return { index: hits[0]!, key: `${section}.${key}` };
}

function errorContext(result: PwResult, testTitle: string): string {
  const att = result.attachments?.find((a) => a.name === "error-context" && a.path && existsSync(a.path));
  if (att?.path) return readFileSync(att.path, "utf8");
  // Fallback: search test-results/ for the folder of this test.
  const dir = path("test-results");
  if (!existsSync(dir)) return "";
  const slug = testTitle.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 20);
  for (const d of readdirSync(dir)) {
    const f = `${dir}/${d}/error-context.md`;
    if (d.includes(slug) && existsSync(f)) return readFileSync(f, "utf8");
  }
  return "";
}

function verify(file: string, line: number, project: string): boolean {
  const run = spawnSync("npx", ["playwright", "test", `${file}:${line}`, `--project=${project}`, `--repeat-each=${GATES.verifyRuns}`, "--retries=0", "--reporter=line"], {
    cwd: ROOT,
    env: { ...process.env, PLAYWRIGHT_JSON_OUTPUT_NAME: `${QE_DIR}/runs/medic-verify.json` },
    encoding: "utf8",
  });
  return run.status === 0;
}

interface History {
  runs: { at: string; flaky: string[]; failed: string[] }[];
}

export async function runMedic(opts: { reportFile?: string; heal?: boolean } = {}) {
  const reportFile = opts.reportFile ?? `${REPORT_DIR}/playwright-results.json`;
  const report = readJson<PwReport>(reportFile);
  const entries = flattenReport(report);
  const failures: Failure[] = [];
  const llm = llmFromEnv();
  const heal = opts.heal ?? true;
  let locatorSrc = readFileSync(LOCATORS, "utf8");
  const original = locatorSrc;
  const healed = new Map<string, Heal>(); // one registry entry may break many tests

  for (const { spec, test, path: trail } of entries) {
    if (test.status !== "unexpected" && test.status !== "flaky") continue;
    const last = test.results.at(-1)!;
    const message = stripAnsi((last.errors ?? []).map((e) => e.message ?? "").join("\n") || last.error?.message || "");
    const title = [...trail.slice(1), spec.title].filter(Boolean).join(" › ");
    const testId = `${test.projectName}:${spec.file}:${spec.title}`;
    const base = {
      testId,
      title,
      file: `qa/tests/${spec.file}`,
      line: spec.line,
      project: test.projectName,
      requirement: test.annotations.find((a) => a.type === "requirement")?.description ?? /@(REQ-\d+)/.exec(trail.join(" ") + spec.title)?.[1],
    };
    if (test.status === "flaky") {
      failures.push({ ...base, category: "flaky", evidence: "failed, then passed on retry", action: "tracked in .qe/history.json; quarantine at 2 flakes in 10 runs" });
      continue;
    }
    const category = classify(message);
    const firstLine = message.split("\n").find((l) => l.trim()) ?? "";
    if (category === "product-defect") {
      const exp = /Expected[^:\n]*:\s*(.+)/.exec(message)?.[1]?.trim();
      const rec = /Received[^:\n]*:\s*(.+)/.exec(message)?.[1]?.trim();
      failures.push({ ...base, category, evidence: exp && rec ? `expected ${exp}, received ${rec}` : firstLine, action: "NOT healed: filed as a product defect. Changing the test would hide the bug." });
      continue;
    }
    if (category !== "locator-drift") {
      failures.push({ ...base, category, evidence: firstLine, action: category === "environment" ? "re-run after the environment recovers; not a test or product issue" : "needs a person: no confident root cause" });
      continue;
    }

    const ref = failingLocator(message)!;
    const already = [...healed.values()].find((h) => h.from === ref.name && (ref.kind !== "role" || h.role === ref.role));
    if (already) {
      failures.push({ ...base, category, evidence: `locator ${ref.kind} "${ref.name}" not found`, action: already.verified ? "healed by the same registry change" : "same drift as an unhealed failure", heal: already });
      continue;
    }
    const quality = scoreSource(base.file, readFileSync(path(base.file), "utf8")).score;
    const nodes = parseAriaSnapshot(errorContext(last, spec.title));
    const reject = (reason: string) => failures.push({ ...base, category, evidence: `locator ${ref.kind === "role" ? `${ref.role} ` : ""}"${ref.name}" not found`, action: `NOT healed: ${reason}` });

    if (quality < GATES.minQuality) {
      reject(`spec quality ${quality} < ${GATES.minQuality}; rewrite the test instead`);
      continue;
    }
    if (!nodes.length) {
      reject("no page snapshot to compare against");
      continue;
    }
    if (nodes.some((n) => n.name === ref.name && (ref.kind !== "role" || n.role === ref.role))) {
      reject("the element is still on the page (timing or visibility, not drift)");
      continue;
    }
    const ranked = rankCandidates(ref, nodes);
    const best = ranked[0];
    const runnerUp = ranked[1]?.score ?? 0;
    if (!best || best.score < GATES.minConfidence || best.score - runnerUp < GATES.minMargin) {
      // Optional: ask the model to break the tie. Its answer is still verified by re-running.
      const hint = best ? await llm.complete("You repair Playwright locators. Answer with the exact accessible name only, or NONE.", `The test looked for ${ref.kind} "${ref.name}". The page now has: ${ranked.slice(0, 5).map((c) => `${c.node.role} "${c.node.name}"`).join(", ")}. Which one is the same control?`) : null;
      const pick = hint ? ranked.find((c) => c.node.name === hint.trim()) : undefined;
      if (!pick) {
        reject(best ? `no unambiguous candidate (best "${best.node.name}" ${best.score}, runner-up ${runnerUp})` : "no candidate of the same role");
        continue;
      }
    }
    const target = ranked[0]!;
    const reg = registryLine(ref, locatorSrc);
    if (!reg) {
      reject("locator is not in the registry (inline locator in a spec?)");
      continue;
    }
    const h: Heal = { registryKey: reg.key, role: ref.role ?? ref.kind, from: ref.name, to: target.node.name, confidence: target.score, runnerUp, qualityScore: quality, verified: false };
    if (heal) {
      const lines = locatorSrc.split("\n");
      lines[reg.index] = lines[reg.index]!.replace(JSON.stringify(ref.name), JSON.stringify(target.node.name));
      writeFileSync(LOCATORS, lines.join("\n"));
      h.verified = verify(base.file, base.line, base.project);
      if (h.verified) locatorSrc = lines.join("\n");
      else writeFileSync(LOCATORS, locatorSrc); // revert: the candidate did not fix it
    }
    healed.set(reg.key, h);
    failures.push({
      ...base,
      category,
      evidence: `locator ${ref.role ?? ref.kind} "${ref.name}" not found; page has "${target.node.name}" (similarity ${target.score}, runner-up ${runnerUp})`,
      action: h.verified ? `HEALED: ${reg.key} "${h.from}" -> "${h.to}", passed ${GATES.verifyRuns}/${GATES.verifyRuns} re-runs. Patch needs review.` : heal ? "heal attempted, re-run still failed: reverted" : "heal proposed (dry run)",
      heal: h,
    });
  }

  // Patch for review (CI uploads it and comments on the PR; it never merges itself).
  let patch = "";
  if (locatorSrc !== original) {
    // git diff --no-index works whether or not the file is tracked; it exits 1 when files differ.
    const before = `${QE_DIR}/locators.before.ts`;
    writeFileSync(before, original);
    const diff = spawnSync("git", ["diff", "--no-index", "--", relative(ROOT, before), relative(ROOT, LOCATORS)], { cwd: ROOT, encoding: "utf8" });
    patch = diff.stdout.replaceAll(`a/${relative(ROOT, before)}`, `a/${relative(ROOT, LOCATORS)}`);
    writeFileSync(`${REPORT_DIR}/heal.patch`, patch);
  }

  // Flake history across runs.
  const histFile = `${QE_DIR}/history.json`;
  const history = readJson<History>(histFile, { runs: [] });
  history.runs.push({
    at: new Date().toISOString(),
    flaky: failures.filter((f) => f.category === "flaky").map((f) => f.testId),
    failed: failures.filter((f) => f.category !== "flaky").map((f) => f.testId),
  });
  history.runs = history.runs.slice(-GATES.historyWindow);
  writeJson(histFile, history);
  const flakeCounts = new Map<string, number>();
  for (const r of history.runs) for (const t of r.flaky) flakeCounts.set(t, (flakeCounts.get(t) ?? 0) + 1);
  const quarantine = [...flakeCounts].filter(([, n]) => n >= GATES.quarantineFlakes).map(([testId, n]) => ({ testId, flakes: n, window: history.runs.length }));

  const result = { gates: GATES, llm: llm.name, failures, heals: [...healed.values()], quarantine, patch: patch ? "reports/qe/heal.patch" : null };
  writeJson(`${QE_DIR}/medic.json`, result);
  const count = (c: Category) => failures.filter((f) => f.category === c).length;
  log(AGENT, `${failures.length} non-passing tests: ${count("locator-drift")} locator drift, ${count("product-defect")} product defects, ${count("flaky")} flaky, ${count("environment")} environment, ${count("timing")} timing`);
  for (const f of failures) log(AGENT, `  [${f.category}] ${f.title}: ${f.action}`);
  return result;
}

if (isMain(import.meta.url)) await runMedic({ reportFile: process.argv.find((a) => a.endsWith(".json")), heal: !process.argv.includes("--dry-run") });
