/**
 * FORGE: the Playwright code agent. Test plan -> TypeScript specs.
 *
 * Reads .qe/plan.json (from Scribe) and writes one spec per requirement to
 * qa/tests/generated/. Output is deterministic: the same plan always gives the
 * same files, so a pull request diff shows exactly which tests a requirement
 * change added, removed or changed.
 *
 *   forge            regenerate the specs
 *   forge --check    fail if the specs on disk differ from what the plan produces
 *                    (someone hand-edited a generated file, or changed a
 *                    requirement without regenerating). Runs in CI.
 *
 * Acceptance cases compile through the step library (agents/qa/steps.ts).
 * Rule-derived cases compile through field and action bindings. Anything
 * without a binding becomes test.fixme() with the missing phrase, and is
 * counted as a coverage gap. With QE_LLM_PROVIDER=anthropic, Forge also asks
 * Claude to draft a body for each gap into qa/tests/drafts/ (not run in CI
 * until a person reviews it and promotes it to a step definition).
 */
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { extractJson, llmFromEnv } from "../core/llm.ts";
import { isMain, log, path, QE_DIR, readJson, writeJson } from "../core/io.ts";
import type { TestCase, TestPlan } from "../core/types.ts";
import { ACTION_BINDINGS, FIELD_BINDINGS, GIVEN, IMPORTS, THEN, WHEN, type Step, type StepContext } from "./steps.ts";

const AGENT = "forge";
const OUT_DIR = path("qa/tests/generated");
const DRAFT_DIR = path("qa/tests/drafts");

interface Compiled {
  body: string[];
  fixtures: Set<string>;
  imports: Set<string>;
  gaps: string[];
}

function bind(phrase: string, library: Step[], ctx: StepContext, out: Compiled): void {
  for (const step of library) {
    const m = step.pattern.exec(phrase);
    if (!m) continue;
    const fx = typeof step.fixtures === "function" ? step.fixtures(m) : (step.fixtures ?? []);
    fx.forEach((f) => out.fixtures.add(f));
    step.imports?.forEach((i) => out.imports.add(i));
    out.body.push(...step.code(m, ctx));
    return;
  }
  out.gaps.push(phrase);
}

function compileAcceptance(c: TestCase): Compiled {
  const out: Compiled = { body: [], fixtures: new Set(), imports: new Set(), gaps: [] };
  const ctx: StepContext = { screen: undefined };
  for (const g of c.given ?? []) bind(g, GIVEN, ctx, out);
  bind(c.when ?? "", WHEN, ctx, out);
  for (const t of c.then ?? []) bind(t, THEN, ctx, out);
  return out;
}

function literal(binding: (typeof FIELD_BINDINGS)[string], value: string | number | undefined): string {
  if (binding.asLength) return `"x".repeat(${value})`;
  return JSON.stringify(value);
}

function compileRule(c: TestCase): Compiled {
  const out: Compiled = { body: [], fixtures: new Set(), imports: new Set(), gaps: [] };
  if (c.kind === "role") {
    const binding = ACTION_BINDINGS[c.action ?? ""];
    if (!binding) {
      out.gaps.push(`action "${c.action}"`);
      return out;
    }
    binding.fixtures.forEach((f) => out.fixtures.add(f));
    out.fixtures.add(`${c.actor}Api`);
    out.imports.add("aRequest");
    out.body.push(...binding.code(c.actor!), "expect(res.status()).toBe(403);");
    return out;
  }
  const binding = FIELD_BINDINGS[c.subject ?? ""];
  if (!binding) {
    out.gaps.push(`field "${c.subject}"`);
    return out;
  }
  const value = literal(binding, c.value);
  const accepted = c.expect === "accept";
  if (binding.op === "create") {
    out.fixtures.add("memberApi");
    out.imports.add("aRequest");
    const base = binding.base ? Object.entries(binding.base).map(([k, v]) => `${k}: ${JSON.stringify(v)}, `).join("") : "";
    out.body.push(`const res = await memberApi.createRequest(aRequest({ ${base}${binding.field}: ${value} }));`);
    out.body.push(`expect(res.status(), await res.text()).toBe(${accepted ? 201 : 400});`);
    if (!accepted) out.body.push(`expect((await res.json()).errors.map((e: { field: string }) => e.field)).toContain(${JSON.stringify(binding.field)});`);
  } else {
    out.fixtures.add("data");
    out.fixtures.add("reviewerApi");
    out.body.push("const req = await data.submittedRequest();");
    out.body.push(`const res = await reviewerApi.decide(req.id, "deny", ${value});`);
    out.body.push(`expect(res.status(), await res.text()).toBe(${accepted ? 200 : 400});`);
  }
  return out;
}

const indent = (lines: string[], n: number) => lines.map((l) => `${" ".repeat(n)}${l}`).join("\n");

export interface ForgeOutput {
  files: Map<string, string>;
  gaps: { case: string; requirement: string; missing: string[] }[];
}

export function generate(plan: TestPlan): ForgeOutput {
  const files = new Map<string, string>();
  const gaps: ForgeOutput["gaps"] = [];
  for (const req of plan.requirements) {
    const cases = plan.cases.filter((c) => c.requirement === req.id && c.origin === "rule-engine");
    const imports = new Set<string>(["fixtures"]);
    const tests: string[] = [];
    for (const c of cases) {
      const compiled = c.kind === "acceptance" ? compileAcceptance(c) : compileRule(c);
      compiled.imports.forEach((i) => imports.add(i));
      const tags = ["@generated", `@${req.id}`, `@${c.priority}`, `@${c.surface}`, `@${c.kind}`];
      const annotations = [
        `{ type: "requirement", description: ${JSON.stringify(req.id)} }`,
        `{ type: "case", description: ${JSON.stringify(c.id)} }`,
        `{ type: "source", description: ${JSON.stringify(c.source)} }`,
      ];
      const meta = `{ tag: ${JSON.stringify(tags)}, annotation: [${annotations.join(", ")}] }`;
      const title = JSON.stringify(`${c.id} ${c.title}`);
      if (compiled.gaps.length) {
        gaps.push({ case: c.id, requirement: req.id, missing: compiled.gaps });
        tests.push(`  test(${title}, ${meta}, async () => {\n    test.fixme(true, ${JSON.stringify(`Forge: no step definition for: ${compiled.gaps.join(" | ")}`)});\n  });`);
        continue;
      }
      const fixtures = [...compiled.fixtures].sort();
      tests.push(`  test(${title}, ${meta}, async ({ ${fixtures.join(", ")} }) => {\n${indent(compiled.body, 4)}\n  });`);
    }
    const importLines = [...imports].sort().map((i) => IMPORTS[i]!);
    const header = [
      `// GENERATED by Forge from ${req.file} via .qe/plan.json. Do not edit by hand:`,
      "// change the requirement or the step library (agents/qa/steps.ts) and run `npm run agent:forge`.",
      ...importLines,
      "",
      `test.describe(${JSON.stringify(`${req.id} ${req.title}`)}, { tag: ["@generated", ${JSON.stringify(`@${req.id}`)}] }, () => {`,
    ];
    files.set(`${req.id.toLowerCase()}.spec.ts`, `${header.join("\n")}\n${tests.join("\n\n")}\n});\n`);
  }
  return { files, gaps };
}

async function draftGaps(gaps: ForgeOutput["gaps"], plan: TestPlan): Promise<number> {
  const llm = llmFromEnv();
  let drafted = 0;
  for (const gap of gaps) {
    const c = plan.cases.find((x) => x.id === gap.case)!;
    const reply = await llm.complete(
      "You write Playwright TypeScript test bodies using an existing framework. Use only the fixtures memberApi, reviewerApi, otherMemberApi, anonApi, oauth, db, warehouse, data, memberPage, reviewerPage and pagesFor(page). Reply with JSON {\"fixtures\": string[], \"body\": string[]}.",
      `Write the body for test case ${c.id}: ${c.title}. Missing step phrases: ${gap.missing.join("; ")}.`,
    );
    const draft = reply ? extractJson<{ fixtures: string[]; body: string[] }>(reply) : null;
    if (!draft) continue;
    mkdirSync(DRAFT_DIR, { recursive: true });
    writeFileSync(
      `${DRAFT_DIR}/${c.id.toLowerCase()}.draft.ts`,
      `// DRAFT by Forge (${llm.name}) for ${c.id}. Review, then turn it into a step definition.\nimport { expect, pagesFor, test } from "../../src/fixtures.ts";\n\ntest(${JSON.stringify(c.title)}, async ({ ${draft.fixtures.join(", ")} }) => {\n${indent(draft.body, 2)}\n});\n`,
    );
    drafted++;
  }
  return drafted;
}

export async function runForge(opts: { check?: boolean } = {}): Promise<{ ok: boolean; gaps: ForgeOutput["gaps"]; files: number; drift: string[] }> {
  const plan = readJson<TestPlan>(`${QE_DIR}/plan.json`);
  const { files, gaps } = generate(plan);
  const drift: string[] = [];
  if (opts.check) {
    const onDisk = existsSync(OUT_DIR) ? readdirSync(OUT_DIR).filter((f) => f.endsWith(".spec.ts")) : [];
    for (const [name, content] of files) {
      if (!existsSync(`${OUT_DIR}/${name}`) || readFileSync(`${OUT_DIR}/${name}`, "utf8") !== content) drift.push(name);
    }
    for (const name of onDisk) if (!files.has(name)) drift.push(name);
    if (drift.length) log(AGENT, `DRIFT: ${drift.join(", ")} out of date. Run \`npm run agent:forge\` and commit the result.`);
    else log(AGENT, `generated specs are up to date (${files.size} files)`);
  } else {
    rmSync(OUT_DIR, { recursive: true, force: true });
    mkdirSync(OUT_DIR, { recursive: true });
    for (const [name, content] of files) writeFileSync(`${OUT_DIR}/${name}`, content);
    const drafted = gaps.length ? await draftGaps(gaps, plan) : 0;
    const total = plan.cases.filter((c) => c.origin === "rule-engine").length;
    log(AGENT, `${files.size} spec files, ${total - gaps.length}/${total} cases compiled, ${gaps.length} gaps${drafted ? `, ${drafted} LLM drafts in qa/tests/drafts/` : ""}`);
  }
  writeJson(`${QE_DIR}/forge.json`, { gaps, drift, files: [...files.keys()] });
  return { ok: drift.length === 0, gaps, files: files.size, drift };
}

if (isMain(import.meta.url)) {
  const result = await runForge({ check: process.argv.includes("--check") });
  if (!result.ok) process.exit(1);
}
