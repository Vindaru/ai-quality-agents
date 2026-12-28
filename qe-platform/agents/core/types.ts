// Shared data contracts between agents. Every agent reads and writes plain JSON
// files under .qe/ so each step can be run, inspected and re-run on its own.

export type Surface = "ui" | "api" | "db";
export type Priority = "P1" | "P2";

export interface AcceptanceCriterion {
  id: string; // AC-101.1
  text: string;
  given: string[];
  when: string;
  then: string[];
}

export interface Requirement {
  id: string; // REQ-101
  title: string;
  file: string;
  priority: Priority;
  surfaces: Surface[];
  criteria: AcceptanceCriterion[];
  rules: string[];
}

export type CaseKind = "acceptance" | "boundary" | "partition" | "role";

export interface TestCase {
  id: string; // TC-101-01
  requirement: string;
  priority: Priority;
  kind: CaseKind;
  surface: Surface;
  title: string;
  source: string; // "AC-101.1" or "RULE: <sentence>"
  origin: "rule-engine" | "llm";
  // acceptance cases
  given?: string[];
  when?: string;
  then?: string[];
  // rule-derived cases
  subject?: string;
  value?: string | number;
  condition?: string;
  expect?: "accept" | "reject" | "forbidden";
  actor?: "member" | "reviewer";
  action?: string;
}

export interface TestPlan {
  requirements: Requirement[];
  cases: TestCase[];
  informationalRules: { requirement: string; rule: string }[];
}

export interface AgentResult {
  agent: string;
  status: "pass" | "warn" | "fail" | "skipped";
  summary: string;
  details?: unknown;
}
