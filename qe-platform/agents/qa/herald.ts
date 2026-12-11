/**
 * HERALD: reporting and the release decision.
 *
 * Joins everything the other agents wrote into one report a person can act on:
 *   reports/qe/quality-report.md    (also appended to the GitHub job summary)
 *   reports/qe/quality-report.html  (self-contained, uploaded as an artifact)
 *   reports/qe/summary.json         (machine-readable, for trend dashboards)
 *
 * The release decision is a set of explicit gates, each listed with its
 * threshold and actual value, so a NO-GO always says exactly why.
 */
import { appendFileSync, existsSync, writeFileSync } from "node:fs";
import { isMain, log, QE_DIR, readJson, REPORT_DIR, writeJson } from "../core/io.ts";
import type { AgentResult, TestPlan } from "../core/types.ts";
import { flattenReport, type Failure, type Heal, type PwReport } from "./medic.ts";
import { scanSuite } from "./quality.ts";

const AGENT = "herald";

interface MedicOut {
  failures: Failure[];
  heals: Heal[];
  quarantine: { testId: string; flakes: number; window: number }[];
  patch: string | null;
}

interface Gate {
  name: string;
  threshold: string;
  actual: string;
  pass: boolean;
  blocking: boolean;
}

type Verdict = "GO" | "GO WITH REVIEW" | "NO-GO";

export function buildSummary() {
  const plan = readJson<TestPlan>(`${QE_DIR}/plan.json`);
  const forge = readJson<{ gaps: { case: string; requirement: string; missing: string[] }[]; drift: string[] }>(`${QE_DIR}/forge.json`, { gaps: [], drift: [] });
  const medic = readJson<MedicOut>(`${QE_DIR}/medic.json`, { failures: [], heals: [], quarantine: [], patch: null });
  const sentinel = readJson<AgentResult | null>(`${QE_DIR}/sentinel.json`, null);
  const atlas = readJson<AgentResult | null>(`${QE_DIR}/atlas.json`, null);
  const report = readJson<PwReport>(`${REPORT_DIR}/playwright-results.json`);
  const quality = scanSuite();

  const tests = flattenReport(report).map(({ spec, test, path }) => {
    const text = [spec.title, ...path, ...(spec.tags ?? [])].join(" ");
    return {
      title: [...path.slice(1), spec.title].filter(Boolean).join(" › "),
      file: spec.file,
      project: test.projectName,
      status: test.status,
      duration: test.results.reduce((n, r) => n + (r.duration ?? 0), 0),
      caseId: test.annotations.find((a) => a.type === "case")?.description,
      requirements: [...new Set([...text.matchAll(/@?(REQ-\d+)/g)].map((m) => m[1]!))],
    };
  });
  const executed = tests.filter((t) => t.status !== "skipped");
  const passed = executed.filter((t) => t.status === "expected").length;
  const failed = executed.filter((t) => t.status === "unexpected").length;
  const flaky = executed.filter((t) => t.status === "flaky").length;

  const healedKey = (project: string, title: string) => `${project}|${title}`;
  const healedTitles = new Set(medic.failures.filter((f) => f.heal?.verified).map((f) => healedKey(f.project, f.title)));
  const defects = medic.failures.filter((f) => f.category === "product-defect");

  const requirements = plan.requirements.map((r) => {
    const planned = plan.cases.filter((c) => c.requirement === r.id);
    const related = executed.filter((t) => t.requirements.includes(r.id));
    const caseStatus = planned.map((c) => {
      const run = executed.filter((t) => t.caseId === c.id);
      const status = !run.length ? "not run" : run.every((t) => t.status === "expected") ? "pass" : run.some((t) => t.status === "unexpected") ? (run.every((t) => t.status !== "unexpected" || healedTitles.has(healedKey(t.project, t.title))) ? "healed" : "fail") : "flaky";
      return { ...c, status };
    });
    const failing = related.filter((t) => t.status === "unexpected" && !healedTitles.has(healedKey(t.project, t.title))).length;
    return {
      id: r.id,
      title: r.title,
      priority: r.priority,
      criteria: r.criteria.length,
      planned: planned.length,
      automated: caseStatus.filter((c) => c.status !== "not run").length,
      passing: caseStatus.filter((c) => c.status === "pass").length,
      handWritten: related.filter((t) => !t.caseId).length,
      failing,
      gaps: forge.gaps.filter((g) => g.requirement === r.id).length,
      status: failing ? "failing" : caseStatus.some((c) => c.status === "not run") ? "partial" : caseStatus.some((c) => c.status === "healed") ? "healed" : "covered",
      cases: caseStatus,
    };
  });

  const p1 = requirements.filter((r) => r.priority === "P1");
  const p1Cases = p1.flatMap((r) => r.cases);
  const p1Passing = p1Cases.filter((c) => c.status === "pass" || c.status === "healed").length;
  const flakyRate = executed.length ? flaky / executed.length : 0;
  const avgQuality = quality.reduce((n, q) => n + q.score, 0) / (quality.length || 1);
  const lowQuality = quality.filter((q) => q.score < 70);
  const unexplained = medic.failures.filter((f) => f.category !== "flaky" && !f.heal?.verified && f.category !== "product-defect");

  const gates: Gate[] = [
    { name: "P1 acceptance and rule cases passing", threshold: "100%", actual: `${p1Passing}/${p1Cases.length}`, pass: p1Passing === p1Cases.length, blocking: true },
    { name: "Product defects found by tests", threshold: "0", actual: String(defects.length), pass: defects.length === 0, blocking: true },
    { name: "Unexplained failures (environment / timing)", threshold: "0", actual: String(unexplained.length), pass: unexplained.length === 0, blocking: true },
    { name: "Requirement gaps (no step definition)", threshold: "0", actual: String(forge.gaps.length), pass: forge.gaps.length === 0, blocking: true },
    { name: "Generated specs in sync with requirements", threshold: "no drift", actual: forge.drift.length ? forge.drift.join(", ") : "in sync", pass: forge.drift.length === 0, blocking: true },
    { name: "Dev gate (Sentinel)", threshold: "pass", actual: sentinel?.status ?? "not run", pass: !sentinel || sentinel.status !== "fail", blocking: true },
    { name: "Flaky rate", threshold: "≤ 2%", actual: `${(flakyRate * 100).toFixed(1)}%`, pass: flakyRate <= 0.02, blocking: false },
    { name: "Test code quality (average / lowest)", threshold: "avg ≥ 85, none < 70", actual: `${avgQuality.toFixed(0)} / ${Math.min(...quality.map((q) => q.score))}`, pass: avgQuality >= 85 && !lowQuality.length, blocking: false },
    { name: "Self-heals awaiting review", threshold: "0", actual: String(medic.heals.filter((h) => h.verified).length), pass: medic.heals.filter((h) => h.verified).length === 0, blocking: false },
  ];
  const verdict: Verdict = gates.some((g) => g.blocking && !g.pass) ? "NO-GO" : gates.some((g) => !g.pass) ? "GO WITH REVIEW" : "GO";

  const slowest = [...executed].sort((a, b) => b.duration - a.duration).slice(0, 5);
  return {
    verdict,
    gates,
    run: { total: executed.length, passed, failed, flaky, skipped: tests.length - executed.length, durationMs: Math.round(report.stats.duration), healedFailures: healedTitles.size },
    byProject: Object.entries(
      executed.reduce<Record<string, { passed: number; failed: number; flaky: number }>>((acc, t) => {
        const p = (acc[t.project] ??= { passed: 0, failed: 0, flaky: 0 });
        if (t.status === "expected") p.passed++;
        else if (t.status === "unexpected") p.failed++;
        else p.flaky++;
        return acc;
      }, {}),
    ),
    requirements,
    triage: medic.failures,
    heals: medic.heals,
    patch: medic.patch,
    defects,
    quarantine: medic.quarantine,
    quality,
    agents: { atlas, sentinel, informationalRules: plan.informationalRules, forgeGaps: forge.gaps },
    slowest,
  };
}

type Summary = ReturnType<typeof buildSummary>;
const esc = (s: unknown) => String(s).replace(/\|/g, "\\|").replace(/\n/g, " ");
const ok = (b: boolean) => (b ? "✅" : "❌");

export function renderMarkdown(s: Summary): string {
  const L: string[] = [];
  const icon = s.verdict === "GO" ? "🟢" : s.verdict === "NO-GO" ? "🔴" : "🟡";
  L.push(`# CareFlow quality report`, "", `## ${icon} Release decision: ${s.verdict}`, "");
  L.push("| Gate | Threshold | Actual | Result | Blocks release |", "|---|---|---|---|---|");
  for (const g of s.gates) L.push(`| ${g.name} | ${g.threshold} | ${esc(g.actual)} | ${ok(g.pass)} | ${g.blocking ? "yes" : "no"} |`);

  L.push("", "## Run", "", `${s.run.total} tests executed in ${(s.run.durationMs / 1000).toFixed(1)} s: **${s.run.passed} passed, ${s.run.failed} failed, ${s.run.flaky} flaky**${s.run.healedFailures ? ` (${s.run.healedFailures} of the failures self-healed and re-verified)` : ""}.`, "");
  L.push("| Project | Passed | Failed | Flaky |", "|---|---|---|---|");
  for (const [p, c] of s.byProject) L.push(`| ${p} | ${c.passed} | ${c.failed} | ${c.flaky} |`);

  L.push("", "## Requirement coverage", "", "| Requirement | Priority | Criteria | Planned cases | Automated | Passing | Hand-written tests | Gaps | Status |", "|---|---|---|---|---|---|---|---|---|");
  for (const r of s.requirements) L.push(`| ${r.id} ${esc(r.title)} | ${r.priority} | ${r.criteria} | ${r.planned} | ${r.automated} | ${r.passing} | ${r.handWritten} | ${r.gaps} | ${r.status} |`);

  if (s.triage.length) {
    L.push("", "## Failure triage (Medic)", "", "| Test | Category | Evidence | Action |", "|---|---|---|---|");
    for (const f of s.triage) L.push(`| ${esc(f.title)} (${f.project}) | ${f.category} | ${esc(f.evidence)} | ${esc(f.action)} |`);
  }
  if (s.defects.length) {
    L.push("", "## Product defects", "");
    for (const d of s.defects) L.push(`- **${d.requirement ?? "untraced"}**: ${esc(d.title)}: ${esc(d.evidence)}. Trace: \`test-results/\` (open with \`npx playwright show-trace\`).`);
  }
  if (s.heals.length) {
    L.push("", "## Self-heals awaiting review", "", "| Registry entry | From | To | Confidence | Runner-up | Spec quality | Verified |", "|---|---|---|---|---|---|---|");
    for (const h of s.heals) L.push(`| \`${h.registryKey}\` | ${esc(h.from)} | ${esc(h.to)} | ${h.confidence} | ${h.runnerUp} | ${h.qualityScore} | ${h.verified ? "3/3 re-runs" : "no (reverted)"} |`);
    if (s.patch) L.push("", `Patch: \`${s.patch}\`. Apply it in a pull request; it is never merged automatically.`);
  }
  if (s.quarantine.length) {
    L.push("", "## Quarantine recommended", "");
    for (const q of s.quarantine) L.push(`- ${esc(q.testId)}: flaky ${q.flakes} times in the last ${q.window} runs`);
  }
  L.push("", "## Test code quality", "", "| Spec | Score | Tests | Assertions | Findings |", "|---|---|---|---|---|");
  for (const q of s.quality) L.push(`| ${q.file} | ${q.score} | ${q.tests} | ${q.assertions} | ${esc(q.findings.map((f) => f.rule).join("; ") || "none")} |`);

  L.push("", "## Agents", "");
  if (s.agents.atlas) L.push(`- **Atlas** (impact): ${esc(s.agents.atlas.summary)}`);
  if (s.agents.sentinel) L.push(`- **Sentinel** (dev gate): ${s.agents.sentinel.status}: ${esc(s.agents.sentinel.summary)}`);
  L.push(`- **Scribe**: ${s.requirements.reduce((n, r) => n + r.planned, 0)} cases from ${s.requirements.length} requirements; ${s.agents.informationalRules.length} rules informational (covered elsewhere).`);
  L.push(`- **Forge**: ${s.agents.forgeGaps.length} gaps.`);
  L.push(`- **Medic**: ${s.triage.length} non-passing tests triaged, ${s.heals.filter((h) => h.verified).length} verified heals, ${s.defects.length} defects filed.`);

  L.push("", "## Slowest tests", "", "| Test | Project | Duration |", "|---|---|---|");
  for (const t of s.slowest) L.push(`| ${esc(t.title)} | ${t.project} | ${(t.duration / 1000).toFixed(2)} s |`);
  L.push("", "Artifacts: `playwright-report/` (HTML, traces on failure), `reports/qe/junit.xml`, `reports/qe/traceability.md`, `reports/qe/summary.json`.", "");
  return L.join("\n");
}

export function renderHtml(md: string, s: Summary): string {
  // Small markdown-table renderer: enough for this report, no dependency.
  const html: string[] = [];
  const lines = md.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    if (line.startsWith("|")) {
      const rows: string[] = [];
      while (i < lines.length && lines[i]!.startsWith("|")) rows.push(lines[i++]!);
      i--;
      const cells = (r: string) => r.slice(1, -1).split(/(?<!\\)\|/).map((c) => inline(c.trim().replace(/\\\|/g, "|")));
      const [head, , ...body] = rows;
      html.push(`<table><thead><tr>${cells(head!).map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${cells(r).map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
    } else if (line.startsWith("## ")) html.push(`<h2>${inline(line.slice(3))}</h2>`);
    else if (line.startsWith("# ")) html.push(`<h1>${inline(line.slice(2))}</h1>`);
    else if (line.startsWith("- ")) html.push(`<li>${inline(line.slice(2))}</li>`);
    else if (line.trim()) html.push(`<p>${inline(line)}</p>`);
  }
  const color = s.verdict === "GO" ? "#1a7f37" : s.verdict === "NO-GO" ? "#b42318" : "#9a6700";
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>CareFlow quality report: ${s.verdict}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font-family:system-ui,sans-serif;max-width:72rem;margin:2rem auto;padding:0 1rem;color:#1f2328}h2{border-bottom:1px solid #d0d7de;padding-bottom:.3rem;margin-top:2rem}h2:first-of-type{color:${color}}table{border-collapse:collapse;width:100%;font-size:.9rem}th,td{border:1px solid #d0d7de;padding:.35rem .5rem;text-align:left;vertical-align:top}th{background:#f6f8fa}code{background:#f6f8fa;padding:0 .2rem}</style>
</head><body>${html.join("\n")}</body></html>`;
}

function inline(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`(.+?)`/g, "<code>$1</code>");
}

export function runHerald() {
  const summary = buildSummary();
  const md = renderMarkdown(summary);
  writeFileSync(`${REPORT_DIR}/quality-report.md`, md);
  writeFileSync(`${REPORT_DIR}/quality-report.html`, renderHtml(md, summary));
  writeJson(`${REPORT_DIR}/summary.json`, { ...summary, generatedAt: new Date().toISOString() });
  if (process.env.GITHUB_STEP_SUMMARY && existsSync(process.env.GITHUB_STEP_SUMMARY)) appendFileSync(process.env.GITHUB_STEP_SUMMARY, md);
  log(AGENT, `release decision: ${summary.verdict}; ${summary.run.passed}/${summary.run.total} passed; report in reports/qe/quality-report.{md,html}`);
  for (const g of summary.gates.filter((x) => !x.pass)) log(AGENT, `  gate failed${g.blocking ? " (blocking)" : ""}: ${g.name}: ${g.actual} (needs ${g.threshold})`);
  return summary;
}

if (isMain(import.meta.url)) {
  const s = runHerald();
  if (process.argv.includes("--enforce") && s.verdict === "NO-GO") process.exit(1);
}
