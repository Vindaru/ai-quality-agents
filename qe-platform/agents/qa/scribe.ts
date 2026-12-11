/**
 * SCRIBE: requirements -> test plan.
 *
 * Reads requirements/*.md and writes:
 *   .qe/plan.json                 every test case, with the requirement and source it came from
 *   reports/qe/traceability.md    requirement -> acceptance criterion / rule -> test case
 *
 * Two engines:
 *  1. Rule engine (always on, deterministic): each acceptance criterion becomes
 *     one case; each business rule is matched against known shapes and expanded
 *     with classic test-design techniques:
 *       range           -> boundary value analysis (min-1, min, max, max+1) + a type partition
 *       allowed values  -> equivalence partitions (each valid value, invalid representatives)
 *       minimum length  -> boundary at n-1 / n
 *       "Only X can Y"  -> negative authorization case for the other role
 *  2. LLM (QE_LLM_PROVIDER=anthropic): proposes extra cases for rules the
 *     engine cannot parse. They are tagged origin "llm" and need human review.
 */
import { readdirSync, readFileSync } from "node:fs";
import { mkdirSync, writeFileSync } from "node:fs";
import { extractJson, llmFromEnv } from "../core/llm.ts";
import { isMain, log, path, QE_DIR, REPORT_DIR, writeJson } from "../core/io.ts";
import type { AcceptanceCriterion, Priority, Requirement, Surface, TestCase, TestPlan } from "../core/types.ts";

const AGENT = "scribe";

export function parseRequirement(markdown: string, file: string): Requirement {
  const head = /^# (REQ-\d+) (.+)$/m.exec(markdown);
  if (!head) throw new Error(`${file}: missing "# REQ-nnn Title" heading`);
  const priority = (/^Priority:\s*(P[12])/m.exec(markdown)?.[1] ?? "P2") as Priority;
  const surfaces = (/^Surfaces:\s*(.+)$/m.exec(markdown)?.[1] ?? "api").split(",").map((s) => s.trim() as Surface);
  const section = (name: string) => {
    const m = new RegExp(`^## ${name}\\s*\\n([\\s\\S]*?)(?=^## |$(?![\\s\\S]))`, "m").exec(markdown);
    return m ? m[1]! : "";
  };
  const criteria: AcceptanceCriterion[] = [];
  for (const m of section("Acceptance criteria").matchAll(/^- (AC-\d+\.\d+) (.+)$/gm)) {
    const text = m[2]!.trim();
    const gwt = /^Given (.+?), when (.+?), then (.+?)\.?$/i.exec(text);
    if (!gwt) throw new Error(`${file}: ${m[1]} is not in Given / when / then form`);
    criteria.push({ id: m[1]!, text, given: splitClauses(gwt[1]!), when: gwt[2]!, then: splitClauses(gwt[3]!) });
  }
  const rules = [...section("Business rules").matchAll(/^- (.+)$/gm)].map((m) => m[1]!.trim());
  return { id: head[1]!, title: head[2]!.trim(), file, priority, surfaces, criteria, rules };
}

/** Split "a submitted request and a signed-in reviewer" into clauses, ignoring "and" inside quotes. */
export function splitClauses(text: string): string[] {
  const parts: string[] = [];
  let current = "";
  let quoted = false;
  const words = text.split(" ");
  for (const w of words) {
    if (!quoted && w === "and" && current) {
      parts.push(current.trim());
      current = "";
      continue;
    }
    if ((w.match(/"/g)?.length ?? 0) % 2 === 1) quoted = !quoted;
    current += `${w} `;
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function surfaceOf(ac: AcceptanceCriterion): Surface {
  return ac.given.some((g) => /signed-in/.test(g)) ? "ui" : "api";
}

const lc = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);

/** Expand one business rule into cases. Returns [] when the rule has no machine-readable shape. */
export function deriveFromRule(rule: string): Omit<TestCase, "id" | "requirement" | "priority" | "origin">[] {
  const source = `RULE: ${rule}`;
  let m = /^(.+?) must be between (\d+) and (\d+)\.$/.exec(rule);
  if (m) {
    const subject = lc(m[1]!);
    const [min, max] = [Number(m[2]), Number(m[3])];
    const bva: [number, "accept" | "reject", string][] = [
      [min - 1, "reject", "just below the minimum"],
      [min, "accept", "at the minimum"],
      [max, "accept", "at the maximum"],
      [max + 1, "reject", "just above the maximum"],
      [min + 0.5, "reject", "not a whole number"],
    ];
    return bva.map(([value, expect, why]) => ({
      kind: why === "not a whole number" ? "partition" : "boundary",
      surface: "api",
      title: `${subject} ${value} (${why}) is ${expect === "accept" ? "accepted" : "rejected"}`,
      source,
      subject,
      value,
      expect,
    }));
  }
  m = /^(.+?) must be one of: (.+)\.$/.exec(rule);
  if (m) {
    const subject = lc(m[1]!);
    const values = m[2]!.split(",").map((v) => v.trim());
    const valid = values.map((value) => ({ value, expect: "accept" as const, why: "valid partition" }));
    const invalid = [
      { value: "UNKNOWN-CODE", expect: "reject" as const, why: "invalid partition" },
      { value: values[0]!.toLowerCase(), expect: "reject" as const, why: "wrong case" },
      { value: "", expect: "reject" as const, why: "empty" },
    ];
    return [...valid, ...invalid].map(({ value, expect, why }) => ({
      kind: "partition",
      surface: "api",
      title: `${subject} "${value}" (${why}) is ${expect === "accept" ? "accepted" : "rejected"}`,
      source,
      subject,
      value,
      expect,
    }));
  }
  m = /^(?:An? (\w+) \w+ needs an? (.+?)|(.+?) must be) (?:of )?at least (\d+) characters\.$/.exec(rule);
  if (m) {
    const condition = m[1];
    const subject = lc((m[2] ?? m[3])!);
    const n = Number(m[4]);
    return ([[n - 1, "reject"], [n, "accept"]] as const).map(([len, expect]) => ({
      kind: "boundary",
      surface: "api",
      title: `${condition ? `${condition}: ` : ""}${subject} of ${len} characters is ${expect === "accept" ? "accepted" : "rejected"}`,
      source,
      subject,
      value: len,
      condition,
      expect,
    }));
  }
  m = /^Only (members|reviewers) can (.+)\.$/.exec(rule);
  if (m) {
    const allowed = m[1] === "members" ? "member" : "reviewer";
    const actor = allowed === "member" ? "reviewer" : "member";
    return [
      {
        kind: "role",
        surface: "api",
        title: `a ${actor} cannot ${m[2]} (403)`,
        source,
        actor,
        action: m[2]!,
        expect: "forbidden",
      },
    ];
  }
  return [];
}

export function buildPlan(requirements: Requirement[]): TestPlan {
  const cases: TestCase[] = [];
  const informationalRules: TestPlan["informationalRules"] = [];
  for (const req of requirements) {
    let n = 0;
    const nextId = () => `TC-${req.id.slice(4)}-${String(++n).padStart(2, "0")}`;
    for (const ac of req.criteria) {
      cases.push({
        id: nextId(),
        requirement: req.id,
        priority: req.priority,
        kind: "acceptance",
        surface: surfaceOf(ac),
        title: `${ac.id}: when ${ac.when}, then ${ac.then.join(" and ")}`,
        source: ac.id,
        origin: "rule-engine",
        given: ac.given,
        when: ac.when,
        then: ac.then,
      });
    }
    for (const rule of req.rules) {
      const derived = deriveFromRule(rule);
      if (!derived.length) informationalRules.push({ requirement: req.id, rule });
      for (const d of derived) cases.push({ ...d, id: nextId(), requirement: req.id, priority: req.priority, origin: "rule-engine" });
    }
  }
  return { requirements, cases, informationalRules };
}

export function loadRequirements(dir = path("requirements")): Requirement[] {
  return readdirSync(dir)
    .filter((f) => /^REQ-.*\.md$/.test(f))
    .sort()
    .map((f) => parseRequirement(readFileSync(`${dir}/${f}`, "utf8"), `requirements/${f}`));
}

export function traceabilityMarkdown(plan: TestPlan): string {
  const lines = ["# Traceability matrix", "", "Generated by Scribe from `requirements/`. Do not edit by hand.", ""];
  lines.push("| Requirement | Priority | Source | Test case | Kind | Surface | Case |", "|---|---|---|---|---|---|---|");
  for (const c of plan.cases) {
    const src = c.source.startsWith("RULE") ? `rule: ${c.source.slice(6)}` : c.source;
    lines.push(`| ${c.requirement} | ${c.priority} | ${src.replace(/\|/g, "\\|")} | ${c.id} | ${c.kind} | ${c.surface} | ${c.title.replace(/\|/g, "\\|")} |`);
  }
  if (plan.informationalRules.length) {
    lines.push("", "## Rules with no derived case", "", "Covered by acceptance criteria or hand-written suites; listed so nothing is silently skipped.", "");
    for (const r of plan.informationalRules) lines.push(`- ${r.requirement}: ${r.rule}`);
  }
  return `${lines.join("\n")}\n`;
}

async function llmSuggestions(plan: TestPlan): Promise<TestCase[]> {
  const llm = llmFromEnv();
  if (!plan.informationalRules.length) return [];
  const reply = await llm.complete(
    "You are a senior test analyst. Derive API test cases from business rules. Reply with JSON only.",
    `For each rule below, propose at most 3 test cases as a JSON array of {"requirement","title","expect"} where expect is "accept", "reject" or "forbidden". Rules:\n${plan.informationalRules.map((r) => `- ${r.requirement}: ${r.rule}`).join("\n")}`,
  );
  if (!reply) return [];
  const proposed = extractJson<{ requirement: string; title: string; expect: TestCase["expect"] }[]>(reply) ?? [];
  return proposed.map((p, i) => ({
    id: `TC-LLM-${String(i + 1).padStart(2, "0")}`,
    requirement: p.requirement,
    priority: "P2",
    kind: "acceptance",
    surface: "api",
    title: p.title,
    source: "LLM suggestion (needs review)",
    origin: "llm",
    expect: p.expect,
  }));
}

export async function runScribe(): Promise<TestPlan> {
  const requirements = loadRequirements();
  const plan = buildPlan(requirements);
  const suggestions = await llmSuggestions(plan);
  writeJson(`${QE_DIR}/plan.json`, plan);
  if (suggestions.length) writeJson(`${QE_DIR}/plan.llm-suggestions.json`, suggestions);
  mkdirSync(REPORT_DIR, { recursive: true });
  writeFileSync(`${REPORT_DIR}/traceability.md`, traceabilityMarkdown(plan));
  const byKind = plan.cases.reduce<Record<string, number>>((acc, c) => ((acc[c.kind] = (acc[c.kind] ?? 0) + 1), acc), {});
  log(AGENT, `${requirements.length} requirements, ${requirements.reduce((n, r) => n + r.criteria.length, 0)} acceptance criteria, ${requirements.reduce((n, r) => n + r.rules.length, 0)} rules`);
  log(AGENT, `${plan.cases.length} test cases ${JSON.stringify(byKind)}; ${plan.informationalRules.length} rules informational; ${suggestions.length} LLM suggestions`);
  return plan;
}

if (isMain(import.meta.url)) await runScribe();
