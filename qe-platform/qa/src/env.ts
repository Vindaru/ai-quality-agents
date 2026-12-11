export const BASE_URL = process.env.CAREFLOW_BASE_URL ?? `http://localhost:${process.env.QE_PORT ?? 3100}`;
export const DATABASE_URL = process.env.DATABASE_URL ?? "postgres://careflow:careflow@localhost:5433/careflow";
export const DEMO_PASSWORD = process.env.CAREFLOW_DEMO_PASSWORD ?? "careflow-demo";

export const USERS = {
  member: { id: "u-alex", username: "alex.member", name: "Alex Rivera" },
  otherMember: { id: "u-blake", username: "blake.member", name: "Blake Chen" },
  reviewer: { id: "u-casey", username: "casey.reviewer", name: "Casey Morgan" },
} as const;
export type Persona = keyof typeof USERS;

/** Saved browser sessions, written once by tests/setup/auth.setup.ts and reused by every UI test. */
export const STORAGE: Record<Persona, string> = {
  member: "qa/.auth/member.json",
  otherMember: "qa/.auth/other-member.json",
  reviewer: "qa/.auth/reviewer.json",
};

/** Unique per run, stamped into test data so rows can be traced back to the run that wrote them. */
export const RUN_ID = process.env.QE_RUN_ID ?? `local-${Date.now().toString(36)}`;
