import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, type CareRequest, type User } from "../api.ts";

export function RequestList({ user }: { user: User }) {
  const [items, setItems] = useState<CareRequest[] | null>(null);
  const [error, setError] = useState("");
  const reviewer = user.role === "reviewer";

  useEffect(() => {
    const query = reviewer ? "?status=submitted&limit=50" : "?limit=50";
    api<{ items: CareRequest[] }>(`/api/requests${query}`)
      .then((r) => setItems(r.items))
      .catch((e: unknown) => setError(e instanceof ApiError && e.problem.status < 500 ? e.problem.detail : "Something went wrong. Please try again."));
  }, [reviewer]);

  return (
    <section>
      <div className="row">
        <h1>{reviewer ? "Review queue" : "My requests"}</h1>
        {!reviewer && <Link className="button" to="/requests/new">New request</Link>}
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {items === null && !error && <p aria-busy="true">Loading requests…</p>}
      {items?.length === 0 && <p>{reviewer ? "Nothing waiting for review." : "You have no requests yet."}</p>}
      {items && items.length > 0 && (
        <table aria-label={reviewer ? "Review queue" : "My requests"}>
          <thead>
            <tr><th scope="col">Number</th>{reviewer && <th scope="col">Member</th>}<th scope="col">Procedure</th><th scope="col">Urgency</th><th scope="col">Status</th></tr>
          </thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.id}>
                <td><Link to={`/requests/${r.id}`}>{r.number}</Link></td>
                {reviewer && <td>{r.member.displayName}</td>}
                <td>{r.procedureName}</td>
                <td>{r.urgency}</td>
                <td><span className={`badge ${r.status}`}>{r.status}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
