import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { useReading } from "../reading";
import type { Approval, Doc, FieldsOut } from "../types";

/** Where the IPO stands, shown on every tab, with the one action the signed-in person can take next. */
export function ApprovalFlow({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["approval", ipoId], queryFn: () => api.get<Approval>(`/api/ipos/${ipoId}/approval`) });
  const docs = useQuery({ queryKey: ["docs", ipoId], queryFn: () => api.get<Doc[]>(`/api/ipos/${ipoId}/documents`) });
  const fields = useQuery({ queryKey: ["fields", ipoId], queryFn: () => api.get<FieldsOut>(`/api/ipos/${ipoId}/fields`) });
  const reading = useReading(ipoId);
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState<"approve" | "return" | null>(null);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["approval", ipoId] });
    qc.invalidateQueries({ queryKey: ["dashboard"] });
    qc.invalidateQueries({ queryKey: ["note", ipoId] });
  };
  const submit = useMutation({ mutationFn: () => api.post(`/api/ipos/${ipoId}/submissions`, {}), onSuccess: refresh });
  const decide = useMutation({
    mutationFn: (decision: "approve" | "return") =>
      api.post(`/api/submissions/${data!.submission!.id}/decision`, { decision, reason: reason || null }),
    onSuccess: () => { setReason(""); setConfirming(null); refresh(); },
  });
  if (!data) return <div className="flow" aria-busy />;

  // A document counts once values have been read from it: a file kept only as evidence (or one
  // still being read) leaves nothing to review, so nothing is ticked yet.
  const c = fields.data?.counts;
  const hasDocs = (docs.data?.length ?? 0) > 0 && (c ? c.GREEN + c.AMBER + c.RED : 0) > 0;
  const open = data.open_items.length;
  const s = data.state;
  const sent = s === "submitted" || s === "approved" || s === "returned";
  const steps: [string, "done" | "now" | "todo" | "bad"][] = [
    ["Documents", hasDocs ? "done" : "now"],
    ["Values reviewed", !hasDocs ? "todo" : open === 0 ? "done" : "now"],
    ["Submitted", sent ? "done" : hasDocs && open === 0 ? "now" : "todo"],
    [s === "returned" ? "Returned" : "Approved", s === "approved" ? "done" : s === "returned" ? "bad" : s === "submitted" ? "now" : "todo"],
  ];
  const err = (submit.error ?? decide.error) as ApiError | null;
  const iPrepared = data.submission?.preparers.includes(me.name);
  const snap = (data.submission?.snapshot_sha256 ?? data.current_sha256).slice(0, 12);

  let action: React.ReactNode = null;
  if (me.role === "maker") {
    if (s === "submitted") action = <span className="flow-msg">Sent to a checker. Waiting for their decision.</span>;
    else if (s === "approved") action = <span className="flow-msg ok">Approved. Any change now needs a new approval.</span>;
    else if (reading) action = <span className="flow-msg">Reading the documents… this page updates by itself.</span>;
    else if (!hasDocs) action = (
      <>
        {(docs.data?.length ?? 0) > 0 && <span className="flow-msg">No values read yet.</span>}
        <Link className="btn primary" to={`/ipos/${ipoId}/documents`}>Upload the RHP</Link>
      </>
    );
    else action = (
      <>
        {open > 0 && <Link className="flow-msg link" to={`/ipos/${ipoId}/review`}>{open} value{open === 1 ? "" : "s"} still to review</Link>}
        <button className="btn primary" disabled={submit.isPending} onClick={() => submit.mutate()}>
          {s === "returned" || s === "stale" ? "Submit again" : "Submit for approval"} →
        </button>
      </>
    );
  } else if (s === "submitted") {
    if (iPrepared) action = <span className="flow-msg">You prepared part of this, so another checker must decide.</span>;
    else if (confirming) action = (
      <span className="confirm">
        {confirming === "approve"
          ? <span>Approve snapshot <code>{snap}</code>: {data.submission!.field_count} values and the analyst inputs, as submitted by {data.submission!.submitted_by}?</span>
          : <input value={reason} onChange={(e) => setReason(e.target.value)} autoFocus aria-label="Reason"
              placeholder="Why it goes back to the maker (at least 10 characters)" />}
        <button className={`btn ${confirming === "approve" ? "approve" : "primary"}`} disabled={decide.isPending}
          onClick={() => decide.mutate(confirming)}>{confirming === "approve" ? "Yes, approve" : "Return to maker"}</button>
        <button className="btn" onClick={() => { setConfirming(null); decide.reset(); }}>Cancel</button>
      </span>
    );
    else action = (
      <>
        <span className="flow-msg">Submitted by <strong>{data.submission!.submitted_by}</strong> for your decision</span>
        <button className="btn" onClick={() => setConfirming("return")}>Return</button>
        <button className="btn approve" onClick={() => setConfirming("approve")}>✓ Approve</button>
      </>
    );
  } else if (s === "approved") {
    action = <span className="flow-msg ok">Approved by {data.decision?.checker}</span>;
  } else {
    action = <span className="flow-msg">Nothing to approve yet: the maker has not submitted this IPO.</span>;
  }

  return (
    <div className={`flow st-${s}`}>
      <ol className="flow-steps" aria-label="Progress">
        {steps.map(([label, st], i) => (
          <li key={label} className={st}>
            <span className="flow-dot">{st === "done" ? "✓" : st === "bad" ? "✕" : i + 1}</span>{label}
          </li>
        ))}
      </ol>
      <span className="flow-snap small muted" title={data.label}>snapshot <code>{snap}</code></span>
      <div className="flow-action">
        {data.decision?.reason && s === "returned" && <span className="flow-msg bad">Returned: “{data.decision.reason}”</span>}
        {action}
      </div>
      {err && <div className="flow-err error" role="alert">{err.message}</div>}
    </div>
  );
}
