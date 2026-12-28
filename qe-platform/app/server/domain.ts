// Pure business rules: no I/O, so they are unit-tested in milliseconds
// (the "small" tests at the bottom of the pyramid).

export const PROCEDURES = [
  { code: "MRI-LUMBAR", name: "MRI, lumbar spine" },
  { code: "CT-HEAD", name: "CT scan, head" },
  { code: "PT-KNEE", name: "Physical therapy, knee" },
  { code: "SLEEP-STUDY", name: "Overnight sleep study" },
] as const;

export const COST_MIN = 1;
export const COST_MAX = 100_000;
export const URGENT_NOTE_MIN = 20;
export const DENIAL_REASON_MIN = 10;

export type Urgency = "routine" | "urgent";
export type Status = "submitted" | "approved" | "denied";

export interface NewRequest {
  procedureCode: string;
  estimatedCost: number;
  urgency: Urgency;
  clinicalNote: string;
}

export interface FieldError {
  field: string;
  message: string;
}

type Result<T> = { ok: true; value: T } | { ok: false; errors: FieldError[] };

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export function validateNewRequest(body: unknown): Result<NewRequest> {
  if (!isRecord(body)) return { ok: false, errors: [{ field: "body", message: "must be a JSON object" }] };
  const errors: FieldError[] = [];
  const code = body.procedureCode;
  if (typeof code !== "string" || !PROCEDURES.some((p) => p.code === code)) {
    errors.push({ field: "procedureCode", message: `must be one of ${PROCEDURES.map((p) => p.code).join(", ")}` });
  }
  const cost = body.estimatedCost;
  if (typeof cost !== "number" || !Number.isInteger(cost) || cost < COST_MIN || cost > COST_MAX) {
    errors.push({ field: "estimatedCost", message: `must be a whole number between ${COST_MIN} and ${COST_MAX}` });
  }
  const urgency = body.urgency ?? "routine";
  if (urgency !== "routine" && urgency !== "urgent") {
    errors.push({ field: "urgency", message: "must be routine or urgent" });
  }
  const note = body.clinicalNote ?? "";
  if (typeof note !== "string" || note.length > 2000) {
    errors.push({ field: "clinicalNote", message: "must be text of at most 2000 characters" });
  } else if (urgency === "urgent" && note.trim().length < URGENT_NOTE_MIN) {
    errors.push({ field: "clinicalNote", message: `an urgent request needs a clinical note of at least ${URGENT_NOTE_MIN} characters` });
  }
  if (errors.length) return { ok: false, errors };
  return {
    ok: true,
    value: { procedureCode: code as string, estimatedCost: cost as number, urgency: urgency as Urgency, clinicalNote: (note as string).trim() },
  };
}

export interface Decision {
  decision: "approve" | "deny";
  reason: string;
}

export function validateDecision(body: unknown): Result<Decision> {
  if (!isRecord(body)) return { ok: false, errors: [{ field: "body", message: "must be a JSON object" }] };
  const errors: FieldError[] = [];
  const decision = body.decision;
  if (decision !== "approve" && decision !== "deny") {
    errors.push({ field: "decision", message: "must be approve or deny" });
  }
  const reason = typeof body.reason === "string" ? body.reason.trim() : "";
  if (decision === "deny" && reason.length < DENIAL_REASON_MIN) {
    errors.push({ field: "reason", message: `a denial needs a reason of at least ${DENIAL_REASON_MIN} characters` });
  }
  if (errors.length) return { ok: false, errors };
  return { ok: true, value: { decision: decision as Decision["decision"], reason } };
}

export function canDecide(status: Status): boolean {
  return status === "submitted";
}

export function costBand(cost: number): string {
  if (cost < 1_000) return "under-1k";
  if (cost < 10_000) return "1k-10k";
  return "10k-plus";
}

export function procedureName(code: string): string {
  return PROCEDURES.find((p) => p.code === code)?.name ?? code;
}

/**
 * The "AI summary" the API streams. Deterministic here so tests are exact; in
 * production an LLM writes it and the eval harness (src/aiq in this repo)
 * scores it. Either way it must never contain member identity or the free-text
 * clinical note, which can hold PHI.
 */
export function summarize(r: { number: string; procedureCode: string; estimatedCost: number; urgency: Urgency; status: Status; clinicalNote: string }): string {
  const note = r.clinicalNote ? `A clinical note of ${r.clinicalNote.length} characters is attached.` : "No clinical note is attached.";
  return [
    `Request ${r.number} asks for ${procedureName(r.procedureCode)}.`,
    `It is ${r.urgency} with an estimated cost in the ${costBand(r.estimatedCost)} band.`,
    note,
    `Current status: ${r.status}.`,
  ].join(" ");
}
