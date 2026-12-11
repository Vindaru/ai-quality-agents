/**
 * Static test-quality scan, used by Medic (heal gate) and Herald (report).
 * A test that is already brittle is not auto-healed: it gets rewritten by a person.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { relative } from "node:path";
import { path, ROOT } from "../core/io.ts";

export interface QualityFinding {
  rule: string;
  penalty: number;
  line: number;
}

export interface QualityScore {
  file: string;
  score: number;
  tests: number;
  assertions: number;
  findings: QualityFinding[];
}

const RULES: { rule: string; pattern: RegExp; penalty: number }[] = [
  { rule: "hard sleep (waitForTimeout)", pattern: /\.waitForTimeout\(/, penalty: 25 },
  { rule: "focused test left in (test.only)", pattern: /\btest\.only\(/, penalty: 30 },
  { rule: "CSS / XPath locator instead of role or test id", pattern: /\.locator\(\s*["'`](?:\.|#|\/\/|xpath=|css=|[a-z]+\[)|nth-child/, penalty: 15 },
  { rule: "force-click bypasses actionability checks", pattern: /force:\s*true/, penalty: 10 },
  { rule: "skip without a reason", pattern: /\btest\.skip\(\s*\)/, penalty: 5 },
  { rule: "networkidle wait (unreliable in SPAs)", pattern: /networkidle/, penalty: 10 },
];

export function scoreSource(file: string, src: string): QualityScore {
  const findings: QualityFinding[] = [];
  src.split("\n").forEach((line, i) => {
    for (const r of RULES) if (r.pattern.test(line)) findings.push({ rule: r.rule, penalty: r.penalty, line: i + 1 });
  });
  const tests = (src.match(/^\s*(?:test|setup)\(/gm) ?? []).length;
  const assertions = (src.match(/\bexpect(?:\.soft)?\(/g) ?? []).length + (src.match(/\.expect[A-Z]\w*\(/g) ?? []).length;
  if (tests > 0 && assertions < tests) findings.push({ rule: "fewer assertions than tests", penalty: 15, line: 0 });
  if (tests > 0 && !file.includes("/setup/") && !/@REQ-\d+/.test(src)) findings.push({ rule: "no requirement tag (untraceable)", penalty: 10, line: 0 });
  // Cap repeated findings of the same rule so one bad helper does not zero the file.
  const byRule = new Map<string, number>();
  let penalty = 0;
  for (const f of findings) {
    const seen = byRule.get(f.rule) ?? 0;
    if (seen < 2) penalty += f.penalty;
    byRule.set(f.rule, seen + 1);
  }
  return { file, score: Math.max(0, 100 - penalty), tests, assertions, findings };
}

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const full = `${dir}/${f}`;
    return statSync(full).isDirectory() ? walk(full) : /\.(spec|setup)\.ts$/.test(f) ? [full] : [];
  });
}

export function scanSuite(dir = path("qa/tests")): QualityScore[] {
  return walk(dir).sort().map((f) => scoreSource(relative(ROOT, f), readFileSync(f, "utf8")));
}
