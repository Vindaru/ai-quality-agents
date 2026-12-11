import { z } from "zod";

// Response contracts. .strict() makes an unexpected extra field fail the test:
// that is how silent contract drift (or a leaked internal field) gets caught.

export const CareRequestSchema = z
  .object({
    id: z.uuid(),
    number: z.string().regex(/^CR-\d{6}$/),
    member: z.object({ id: z.string(), displayName: z.string() }).strict(),
    procedureCode: z.enum(["MRI-LUMBAR", "CT-HEAD", "PT-KNEE", "SLEEP-STUDY"]),
    procedureName: z.string().min(1),
    estimatedCost: z.number().int().min(1).max(100000),
    urgency: z.enum(["routine", "urgent"]),
    clinicalNote: z.string(),
    status: z.enum(["submitted", "approved", "denied"]),
    decisionReason: z.string().nullable(),
    decidedBy: z.string().nullable(),
    createdAt: z.iso.datetime(),
    decidedAt: z.iso.datetime().nullable(),
  })
  .strict();
export type CareRequest = z.infer<typeof CareRequestSchema>;

export const RequestListSchema = z.object({ items: z.array(CareRequestSchema), total: z.number().int().min(0) }).strict();

export const ProblemSchema = z
  .object({
    type: z.url(),
    title: z.string(),
    status: z.number().int().min(400).max(599),
    detail: z.string(),
    errors: z.array(z.object({ field: z.string(), message: z.string() }).strict()).optional(),
    traceId: z.string().optional(),
  })
  .strict();
export type Problem = z.infer<typeof ProblemSchema>;

export const TokenResponseSchema = z
  .object({
    access_token: z.string(),
    token_type: z.literal("Bearer"),
    expires_in: z.number().int().positive(),
    scope: z.string(),
    id_token: z.string(),
    refresh_token: z.string(),
  })
  .strict();
export type TokenResponse = z.infer<typeof TokenResponseSchema>;

export const OAuthErrorSchema = z.object({ error: z.string(), error_description: z.string() }).strict();

export const AuditListSchema = z.object({
  items: z.array(z.object({ actorId: z.string(), action: z.string(), details: z.record(z.string(), z.unknown()), at: z.string() }).strict()),
});
