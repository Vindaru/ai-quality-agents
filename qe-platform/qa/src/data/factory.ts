import type { CareflowApi, NewRequestBody } from "../api/client.ts";
import type { CareRequest } from "../api/schemas.ts";
import { RUN_ID } from "../env.ts";

/**
 * Test data strategy:
 *  - every test creates the data it needs through the public API (no shared
 *    fixtures rows, no ordering between tests, safe under parallel workers)
 *  - valid defaults + per-test overrides (builder pattern), so a test states
 *    only what matters to it
 *  - each record is stamped with the run id, so leftovers in a shared
 *    environment can be traced and swept (see docs/qe-platform/test-data.md)
 */
export function aRequest(overrides: NewRequestBody = {}): Required<NewRequestBody> {
  return {
    procedureCode: "MRI-LUMBAR",
    estimatedCost: 1200,
    urgency: "routine",
    clinicalNote: `Synthetic note for QA run ${RUN_ID}.`,
    ...overrides,
  } as Required<NewRequestBody>;
}

export class DataFactory {
  constructor(
    private readonly memberApi: CareflowApi,
    private readonly reviewerApi: CareflowApi,
  ) {}

  submittedRequest(overrides: NewRequestBody = {}): Promise<CareRequest> {
    return this.memberApi.createOk(aRequest(overrides));
  }

  async decidedRequest(decision: "approve" | "deny" = "approve"): Promise<CareRequest> {
    const req = await this.submittedRequest();
    return this.reviewerApi.decideOk(req.id, decision, decision === "deny" ? "Not covered by the plan" : undefined);
  }
}
