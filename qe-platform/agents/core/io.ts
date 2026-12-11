import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

/** qe-platform/ root, whatever the current directory. */
export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
export const QE_DIR = resolve(ROOT, ".qe");
export const REPORT_DIR = resolve(ROOT, "reports/qe");

export const path = (...parts: string[]) => resolve(ROOT, ...parts);

export function writeJson(file: string, data: unknown): void {
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`);
}

export function readJson<T>(file: string, fallback?: T): T {
  if (!existsSync(file)) {
    if (fallback !== undefined) return fallback;
    throw new Error(`missing ${file}: run the agent that produces it first`);
  }
  return JSON.parse(readFileSync(file, "utf8")) as T;
}

export function log(agent: string, msg: string): void {
  console.log(`[${agent}] ${msg}`);
}

export const isMain = (url: string) => process.argv[1] !== undefined && resolve(process.argv[1]) === fileURLToPath(url);
