import { useEffect, useState } from "react";
import { useLocation, useParams } from "react-router-dom";
import { api, ApiError, type CareRequest, type User } from "../api.ts";

export function RequestDetail({ user }: { user: User }) {
  const { id } = useParams();
  const location = useLocation();
  const [request, setRequest] = useState<CareRequest | null>(null);
  const [error, setError] = useState("");
  const [decisionError, setDecisionError] = useState("");
  const [summary, setSummary] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [reason, setReason] = useState("");
  const justSubmitted = (location.state as { justSubmitted?: boolean } | null)?.justSubmitted;

  useEffect(() => {
    api<CareRequest>(`/api/requests/${id}`)
      .then(setRequest)
      .catch((e: unknown) => setError(e instanceof ApiError && e.problem.status === 404 ? "This request does not exist or you cannot see it." : "Something went wrong. Please try again."));
  }, [id]);

  async function decide(decision: "approve" | "deny") {
    setDecisionError("");
    try {
      setRequest(await api<CareRequest>(`/api/requests/${id}/decision`, { method: "POST", body: JSON.stringify({ decision, reason }) }));
    } catch (err) {
      setDecisionError(err instanceof ApiError ? (err.problem.errors?.[0]?.message ?? err.problem.detail) : "Something went wrong. Please try again.");
    }
  }

  function streamSummary() {
    setSummary("");
    setStreaming(true);
    const source = new EventSource(`/api/requests/${id}/summary`);
    source.addEventListener("token", (ev) => setSummary((s) => s + (JSON.parse((ev as MessageEvent).data) as { text: string }).text));
    source.addEventListener("done", () => {
      source.close();
      setStreaming(false);
    });
    source.onerror = () => {
      source.close();
      setStreaming(false);
    };
  }

  if (error) return <p role="alert" className="error">{error}</p>;
  if (!request) return <p aria-busy="true">Loading…</p>;

  return (
    <section>
      {justSubmitted && <p role="status" className="success">Request {request.number} submitted</p>}
      <h1>Request {request.number}</h1>
      <dl className="facts">
        <dt>Status</dt><dd><span className={`badge ${request.status}`} data-testid="request-status">{request.status}</span></dd>
        <dt>Procedure</dt><dd>{request.procedureName}</dd>
        <dt>Estimated cost</dt><dd>${request.estimatedCost.toLocaleString("en-US")}</dd>
        <dt>Urgency</dt><dd>{request.urgency}</dd>
        {user.role === "reviewer" && (<><dt>Member</dt><dd>{request.member.displayName}</dd></>)}
        {request.decisionReason && (<><dt>Decision reason</dt><dd>{request.decisionReason}</dd></>)}
      </dl>

      {user.role === "reviewer" && request.status === "submitted" && (
        <div className="decision">
          <h2>Decision</h2>
          <label htmlFor="reason">Reason</label>
          <textarea id="reason" name="reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} />
          {decisionError && <p role="alert" className="field-error">{decisionError}</p>}
          <div className="row">
            <button type="button" onClick={() => decide("approve")}>Approve</button>
            <button type="button" className="danger" onClick={() => decide("deny")}>Deny</button>
          </div>
        </div>
      )}

      <section aria-labelledby="summary-heading" className="summary">
        <h2 id="summary-heading">AI summary</h2>
        <button type="button" onClick={streamSummary} disabled={streaming}>Generate summary</button>
        <p aria-live="polite" data-testid="summary-text">{summary}</p>
      </section>
    </section>
  );
}
