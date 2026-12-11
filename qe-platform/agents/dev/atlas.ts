/**
 * ATLAS: change-impact analysis. Turns "what changed" into "what must run".
 *
 * Every agent runs on every change, but each one scoped to its part:
 * Atlas maps changed paths to components and to a Playwright selection
 * (projects + tags), so a docs-only change does not run the browser suite and
 * a REQ-102 wording change runs REQ-102's tests first. Anything it cannot map
 * (or a run on main / nightly) falls back to the full regression suite.
 * This is the "affected tests" idea large monorepos use to keep pre-merge CI fast.
 */
import { spawnSync } from "node:child_process";
import { isMain, log, QE_DIR, ROOT, writeJson } from "../core/io.ts";
import type { AgentResult } from "../core/types.ts";

const AGENT = "atlas";

export interface Impact {
  changed: string[];
  components: string[];
  scribe: boolean;
  forge: boolean;
  playwright: { projects: string[]; grep?: string; full: boolean };
  reasons: string[];
}

const ALL_PROJECTS = ["api", "chromium", "mobile"];

export function analyse(changed: string[], opts: { full?: boolean } = {}): Impact {
  const components = new Set<string>();
  const projects = new Set<string>();
  const tags = new Set<string>();
  const reasons: string[] = [];
  let full = !!opts.full;
  let scribe = false;
  let forge = false;
  for (const f of changed) {
    if (/^app\/server\/(idp|auth)\.ts$/.test(f)) {
      components.add("auth");
      ALL_PROJECTS.forEach((p) => projects.add(p));
      reasons.push(`${f}: identity and session code -> every project`);
    } else if (/^app\/server\/(schema\.sql|db\.ts)$/.test(f)) {
      components.add("database");
      ALL_PROJECTS.forEach((p) => projects.add(p));
      reasons.push(`${f}: schema / data access -> every project`);
    } else if (/^app\/server\//.test(f)) {
      components.add("api");
      ALL_PROJECTS.forEach((p) => projects.add(p));
      reasons.push(`${f}: API change, the UI depends on it -> every project`);
    } else if (/^app\/web\//.test(f)) {
      components.add("ui");
      ["chromium", "mobile"].forEach((p) => projects.add(p));
      reasons.push(`${f}: UI change -> browser projects`);
    } else if (/^requirements\/(REQ-\d+)/.test(f)) {
      const req = /^requirements\/(REQ-\d+)/.exec(f)![1]!;
      components.add("requirements");
      scribe = forge = true;
      tags.add(`@${req}`);
      ALL_PROJECTS.forEach((p) => projects.add(p));
      reasons.push(`${f}: requirement changed -> Scribe + Forge, tests tagged @${req}`);
    } else if (/^agents\/qa\/steps\.ts$/.test(f)) {
      components.add("agents");
      forge = true;
      projects.add("chromium");
      tags.add("@generated");
      reasons.push(`${f}: step library -> Forge regenerates, generated specs run`);
    } else if (/^(qa\/|playwright\.config\.ts)/.test(f)) {
      components.add("tests");
      full = true;
      reasons.push(`${f}: test framework change -> full suite`);
    } else if (/^agents\//.test(f)) {
      components.add("agents");
      scribe = forge = true;
      full = true;
      reasons.push(`${f}: agent change -> full pipeline`);
    } else if (/^(package(-lock)?\.json|tsconfig\.json|vite\.config\.ts|docker-compose\.yml|\.gitignore)$/.test(f)) {
      components.add("build");
      full = true;
      reasons.push(`${f}: build or dependency change -> full suite`);
    } else if (/\.md$|^docs\//.test(f)) {
      components.add("docs");
      reasons.push(`${f}: documentation -> no test impact`);
    } else {
      full = true;
      reasons.push(`${f}: unmapped path -> full suite (safe default)`);
    }
  }
  if (full) {
    return { changed, components: [...components], scribe: true, forge: true, playwright: { projects: ALL_PROJECTS, full: true }, reasons };
  }
  // A tag selection narrows the run only when nothing broader (code) changed.
  const codeChanged = components.has("api") || components.has("ui") || components.has("auth") || components.has("database");
  return {
    changed,
    components: [...components],
    scribe,
    forge,
    playwright: { projects: [...projects], grep: !codeChanged && tags.size ? [...tags].join("|") : undefined, full: false },
    reasons,
  };
}

function git(args: string[]): string {
  const r = spawnSync("git", args, { cwd: ROOT, encoding: "utf8" });
  return r.status === 0 ? r.stdout : "";
}

/** Changed files (relative to qe-platform/) and their diff, against QE_BASE_REF (default origin/main) plus the working tree. */
export function changedFiles(): { files: string[]; diff: string; base: string } {
  const base = process.env.QE_BASE_REF ?? "origin/main";
  const mergeBase = git(["merge-base", base, "HEAD"]).trim();
  const range = mergeBase ? [mergeBase] : [];
  const committed = git(["diff", "--name-only", "--relative", ...range]).split("\n");
  const untracked = git(["ls-files", "--others", "--exclude-standard"]).split("\n");
  const files = [...new Set([...committed, ...untracked])].filter(Boolean).sort();
  return { files, diff: git(["diff", "--relative", ...range]), base: mergeBase ? base : "(no merge base: full run)" };
}

export function runAtlas(opts: { full?: boolean } = {}): AgentResult {
  const { files, diff, base } = changedFiles();
  const impact = analyse(files, { full: opts.full || !files.length || base.startsWith("(") });
  const sel = impact.playwright;
  const summary = `${files.length} changed files vs ${base}; components: ${impact.components.join(", ") || "none"}; run: ${sel.full ? "full suite" : `projects ${sel.projects.join(", ") || "none"}${sel.grep ? `, tags ${sel.grep}` : ""}`}`;
  const result: AgentResult = { agent: AGENT, status: "pass", summary, details: { ...impact, diff } };
  writeJson(`${QE_DIR}/atlas.json`, result);
  log(AGENT, summary);
  for (const r of impact.reasons.slice(0, 12)) log(AGENT, `  ${r}`);
  if (impact.reasons.length > 12) log(AGENT, `  … ${impact.reasons.length - 12} more`);
  return result;
}

if (isMain(import.meta.url)) runAtlas({ full: process.argv.includes("--full") });
