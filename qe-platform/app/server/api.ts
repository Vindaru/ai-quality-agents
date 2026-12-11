import { createHash } from "node:crypto";
import express, { type Request, type Response } from "express";
import { requireAuth } from "./auth.ts";
import { config } from "./config.ts";
import { pool } from "./db.ts";
import {
  canDecide,
  costBand,
  PROCEDURES,
  procedureName,
  summarize,
  validateDecision,
  validateNewRequest,
  type Status,
  type Urgency,
} from "./domain.ts";
import { problem } from "./problem.ts";

export const apiRouter = express.Router();

interface Row {
  id: string;
  number: string;
  member_id: string;
  member_name: string;
  procedure_code: string;
  estimated_cost: number;
  urgency: Urgency;
  clinical_note: string;
  status: Status;
  decision_reason: string | null;
  decided_by: string | null;
  created_at: Date;
  decided_at: Date | null;
}

const SELECT = `SELECT r.*, u.display_name AS member_name
                FROM care_requests r JOIN users u ON u.id = r.member_id`;

function toDto(r: Row) {
  return {
    id: r.id,
    number: r.number,
    member: { id: r.member_id, displayName: r.member_name },
    procedureCode: r.procedure_code,
    procedureName: procedureName(r.procedure_code),
    estimatedCost: r.estimated_cost,
    urgency: r.urgency,
    clinicalNote: r.clinical_note,
    status: r.status,
    decisionReason: r.decision_reason,
    decidedBy: r.decided_by,
    createdAt: r.created_at.toISOString(),
    decidedAt: r.decided_at ? r.decided_at.toISOString() : null,
  };
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Load a request the caller may see. Members only see their own: anything else is a 404, not a 403, so ids cannot be probed. */
async function loadVisible(req: Request, res: Response): Promise<Row | undefined> {
  const id = String(req.params.id);
  if (!UUID.test(id)) {
    problem(res, 404, "not-found", "Not found", "No such care request.");
    return undefined;
  }
  const { rows } = await pool.query<Row>(`${SELECT} WHERE r.id = $1`, [id]);
  const row = rows[0];
  if (!row || (req.user!.role === "member" && row.member_id !== req.user!.sub)) {
    problem(res, 404, "not-found", "Not found", "No such care request.");
    return undefined;
  }
  return row;
}

apiRouter.get("/health", async (_req, res) => {
  await pool.query("SELECT 1");
  res.json({ status: "ok" });
});

apiRouter.get("/procedures", requireAuth("requests:read"), (_req, res) => {
  res.json({ items: PROCEDURES });
});

apiRouter.post("/requests", requireAuth("requests:write"), async (req, res) => {
  if (req.user!.role !== "member") {
    problem(res, 403, "forbidden", "Forbidden", "Only members can submit care requests.");
    return;
  }
  const parsed = validateNewRequest(req.body);
  if (!parsed.ok) {
    problem(res, 400, "validation", "Validation failed", "One or more fields are invalid.", parsed.errors);
    return;
  }
  const v = parsed.value;
  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    const { rows: seq } = await client.query<{ n: string }>("SELECT nextval('care_request_number_seq') AS n");
    const number = `CR-${String(seq[0]!.n).padStart(6, "0")}`;
    const { rows } = await client.query<{ id: string }>(
      `INSERT INTO care_requests (number, member_id, procedure_code, estimated_cost, urgency, clinical_note)
       VALUES ($1, $2, $3, $4, $5, $6) RETURNING id`,
      [number, req.user!.sub, v.procedureCode, v.estimatedCost, v.urgency, v.clinicalNote],
    );
    const id = rows[0]!.id;
    await client.query(
      `INSERT INTO audit_log (request_id, actor_id, action, details) VALUES ($1, $2, 'submitted', $3)`,
      [id, req.user!.sub, { procedureCode: v.procedureCode, urgency: v.urgency }],
    );
    await client.query("COMMIT");
    const { rows: created } = await pool.query<Row>(`${SELECT} WHERE r.id = $1`, [id]);
    res.status(201).location(`/api/requests/${id}`).json(toDto(created[0]!));
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    client.release();
  }
});

apiRouter.get("/requests", requireAuth("requests:read"), async (req, res) => {
  const limit = req.query.limit === undefined ? 20 : Number(req.query.limit);
  const status = req.query.status;
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
    problem(res, 400, "validation", "Validation failed", "limit must be a whole number between 1 and 100.", [
      { field: "limit", message: "must be between 1 and 100" },
    ]);
    return;
  }
  if (status !== undefined && !["submitted", "approved", "denied"].includes(String(status))) {
    problem(res, 400, "validation", "Validation failed", "Unknown status filter.", [{ field: "status", message: "must be submitted, approved or denied" }]);
    return;
  }
  const where: string[] = [];
  const args: unknown[] = [];
  if (req.user!.role === "member") {
    args.push(req.user!.sub);
    where.push(`r.member_id = $${args.length}`);
  }
  if (status) {
    args.push(String(status));
    where.push(`r.status = $${args.length}`);
  }
  const clause = where.length ? `WHERE ${where.join(" AND ")}` : "";
  const { rows: count } = await pool.query<{ n: string }>(`SELECT count(*) AS n FROM care_requests r ${clause}`, args);
  args.push(limit);
  const { rows } = await pool.query<Row>(`${SELECT} ${clause} ORDER BY r.created_at DESC LIMIT $${args.length}`, args);
  res.json({ items: rows.map(toDto), total: Number(count[0]!.n) });
});

apiRouter.get("/requests/:id", requireAuth("requests:read"), async (req, res) => {
  const row = await loadVisible(req, res);
  if (row) res.json(toDto(row));
});

apiRouter.post("/requests/:id/decision", requireAuth("requests:review"), async (req, res) => {
  if (req.user!.role !== "reviewer") {
    problem(res, 403, "forbidden", "Forbidden", "Only reviewers can decide care requests.");
    return;
  }
  const row = await loadVisible(req, res);
  if (!row) return;
  const parsed = validateDecision(req.body);
  if (!parsed.ok) {
    problem(res, 400, "validation", "Validation failed", "One or more fields are invalid.", parsed.errors);
    return;
  }
  if (!canDecide(row.status)) {
    problem(res, 409, "already-decided", "Already decided", `Request ${row.number} is already ${row.status}.`);
    return;
  }
  let status: Status = parsed.value.decision === "approve" ? "approved" : "denied";
  if (config.fault === "approve-status" && status === "approved") status = "denied"; // injected product bug
  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    // The status guard in the WHERE clause makes two concurrent decisions safe: one wins, one gets 409.
    const { rows } = await client.query<Row>(
      `UPDATE care_requests SET status = $1, decision_reason = $2, decided_by = $3, decided_at = now()
       WHERE id = $4 AND status = 'submitted' RETURNING *`,
      [status, parsed.value.reason || null, req.user!.sub, row.id],
    );
    if (!rows[0]) {
      await client.query("ROLLBACK");
      problem(res, 409, "already-decided", "Already decided", `Request ${row.number} was decided by someone else.`);
      return;
    }
    await client.query(
      `INSERT INTO audit_log (request_id, actor_id, action, details) VALUES ($1, $2, $3, $4)`,
      [row.id, req.user!.sub, status, { reason: parsed.value.reason || null }],
    );
    const hours = (Date.now() - row.created_at.getTime()) / 3_600_000;
    const memberHash = createHash("sha256").update(`${config.memberHashSalt}:${row.member_id}`).digest("hex");
    await client.query(
      `INSERT INTO analytics.request_facts (request_number, procedure_code, cost_band, urgency, status, member_hash, decision_hours)
       VALUES ($1, $2, $3, $4, $5, $6, $7)`,
      [row.number, row.procedure_code, costBand(row.estimated_cost), row.urgency, status, memberHash, hours.toFixed(2)],
    );
    await client.query("COMMIT");
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    client.release();
  }
  const { rows: updated } = await pool.query<Row>(`${SELECT} WHERE r.id = $1`, [row.id]);
  res.json(toDto(updated[0]!));
});

apiRouter.get("/requests/:id/audit", requireAuth("requests:review"), async (req, res) => {
  const row = await loadVisible(req, res);
  if (!row) return;
  const { rows } = await pool.query(
    `SELECT actor_id AS "actorId", action, details, at FROM audit_log WHERE request_id = $1 ORDER BY id`,
    [row.id],
  );
  res.json({ items: rows });
});

/** Server-sent events: the summary arrives token by token, as an LLM response would. */
apiRouter.get("/requests/:id/summary", requireAuth("requests:read"), async (req, res) => {
  const row = await loadVisible(req, res);
  if (!row) return;
  const text = summarize({
    number: row.number,
    procedureCode: row.procedure_code,
    estimatedCost: row.estimated_cost,
    urgency: row.urgency,
    status: row.status,
    clinicalNote: row.clinical_note,
  });
  res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store", Connection: "keep-alive" });
  const tokens = text.split(/(?<= )/);
  let closed = false;
  req.on("close", () => (closed = true));
  for (const t of tokens) {
    if (closed) return;
    res.write(`event: token\ndata: ${JSON.stringify({ text: t })}\n\n`);
    await new Promise((r) => setTimeout(r, config.streamDelayMs));
  }
  res.write(`event: done\ndata: ${JSON.stringify({ tokens: tokens.length })}\n\n`);
  res.end();
});
