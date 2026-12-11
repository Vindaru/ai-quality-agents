import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError, uiVariant, type CareRequest } from "../api.ts";

export function NewRequest() {
  const navigate = useNavigate();
  const [procedures, setProcedures] = useState<{ code: string; name: string }[]>([]);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<{ items: { code: string; name: string }[] }>("/api/procedures").then((r) => setProcedures(r.items)).catch(() => setError("Something went wrong. Please try again."));
  }, []);

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const cost = String(f.get("estimatedCost") ?? "");
    setBusy(true);
    setError("");
    setFieldErrors({});
    try {
      const created = await api<CareRequest>("/api/requests", {
        method: "POST",
        body: JSON.stringify({
          procedureCode: f.get("procedureCode"),
          estimatedCost: cost === "" ? null : Number(cost),
          urgency: f.get("urgency"),
          clinicalNote: f.get("clinicalNote") ?? "",
        }),
      });
      navigate(`/requests/${created.id}`, { state: { justSubmitted: true } });
    } catch (err) {
      if (err instanceof ApiError && err.problem.errors) {
        setFieldErrors(Object.fromEntries(err.problem.errors.map((x) => [x.field, x.message])));
      } else {
        setError("Something went wrong. Please try again.");
      }
    } finally {
      setBusy(false);
    }
  }

  const fieldError = (name: string) =>
    fieldErrors[name] ? <p id={`${name}-error`} className="field-error" role="alert">{fieldErrors[name]}</p> : null;

  // The v2 variant relabels the button: a harmless copy change that breaks
  // tests pinned to the old label, used to exercise the self-healing agent.
  const submitLabel = uiVariant() === "v2" ? "Send request" : "Submit request";

  return (
    <section>
      <h1>New care request</h1>
      {error && <p role="alert" className="error">{error}</p>}
      <form onSubmit={onSubmit} noValidate>
        <label htmlFor="procedureCode">Procedure</label>
        <select id="procedureCode" name="procedureCode" defaultValue="" aria-invalid={!!fieldErrors.procedureCode} aria-describedby="procedureCode-error">
          <option value="" disabled>Choose a procedure</option>
          {procedures.map((p) => <option key={p.code} value={p.code}>{p.name}</option>)}
        </select>
        {fieldError("procedureCode")}

        <label htmlFor="estimatedCost">Estimated cost (USD)</label>
        <input id="estimatedCost" name="estimatedCost" type="number" inputMode="numeric" aria-invalid={!!fieldErrors.estimatedCost} aria-describedby="estimatedCost-error" />
        {fieldError("estimatedCost")}

        <fieldset>
          <legend>Urgency</legend>
          <label className="inline"><input type="radio" name="urgency" value="routine" defaultChecked /> Routine</label>
          <label className="inline"><input type="radio" name="urgency" value="urgent" /> Urgent</label>
        </fieldset>

        <label htmlFor="clinicalNote">Clinical note</label>
        <textarea id="clinicalNote" name="clinicalNote" rows={4} aria-invalid={!!fieldErrors.clinicalNote} aria-describedby="clinicalNote-error" />
        {fieldError("clinicalNote")}

        <button type="submit" disabled={busy}>{submitLabel}</button>
      </form>
    </section>
  );
}
