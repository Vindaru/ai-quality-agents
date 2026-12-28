import type { Response } from "express";
import type { FieldError } from "./domain.ts";

/** RFC 9457 problem details: one error shape for every 4xx/5xx the API returns. */
export function problem(res: Response, status: number, slug: string, title: string, detail: string, errors?: FieldError[]): void {
  res
    .status(status)
    .type("application/problem+json")
    .json({ type: `https://careflow.example/problems/${slug}`, title, status, detail, ...(errors ? { errors } : {}), traceId: res.getHeader("X-Request-Id") });
}
