export interface User {
  id: string;
  name: string;
  role: "member" | "reviewer";
}

export interface CareRequest {
  id: string;
  number: string;
  member: { id: string; displayName: string };
  procedureCode: string;
  procedureName: string;
  estimatedCost: number;
  urgency: "routine" | "urgent";
  clinicalNote: string;
  status: "submitted" | "approved" | "denied";
  decisionReason: string | null;
  createdAt: string;
  decidedAt: string | null;
}

export interface Problem {
  status: number;
  title: string;
  detail: string;
  errors?: { field: string; message: string }[];
}

export class ApiError extends Error {
  constructor(public problem: Problem) {
    super(problem.detail);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) {
    let body: Problem;
    try {
      body = (await res.json()) as Problem;
    } catch {
      body = { status: res.status, title: "Error", detail: "Something went wrong. Please try again." };
    }
    throw new ApiError(body);
  }
  return (await res.json()) as T;
}

declare global {
  interface Window {
    __CAREFLOW__?: { uiVariant?: string };
  }
}
export const uiVariant = () => window.__CAREFLOW__?.uiVariant ?? "v1";
