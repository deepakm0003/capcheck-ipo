import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useOtherDemoAccount, useUser } from "../auth";
import { fieldName } from "../fields";
import { useReading } from "../reading";
import type { Approval, Doc, FieldsOut } from "../types";

/** Where the IPO stands, shown on every tab, with the one action the signed-in person can take next. */
export function ApprovalFlow({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const other = useOtherDemoAccount(me);
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["approval", ipoId], queryFn: () => api.get<Approval>(`/api/ipos/${ipoId}/approval`) });
  const docs = useQuery({ queryKey: ["docs", ipoId], queryFn: () => api.get<Doc[]>(`/api/ipos/${ipoId}/documents`) });
  const fields = useQuery({ queryKey: ["fields", ipoId], queryFn: () => api.get<FieldsOut>(`/api/ipos/${ipoId}/fields`) });
  const reading = useReading(ipoId);
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState<"approve" | "return" | "open" | null>(null);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["approval", ipoId] });
    qc.invalidateQueries({ queryKey: ["dashboard"] });
    qc.invalidateQueries({ queryKey: ["note", ipoId] });
  };
  const submit = useMutation({
    mutationFn: (withOpen: boolean) =>
      api.post(`/api/ipos/${ipoId}/submissions`, withOpen ? { with_open_items: true, note: reason } : {}),
    onSuccess: () => { setReason(""); setConfirming(null); refresh(); },
  });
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
  const critical = data.open_items.filter((i) => i.critical);
  const criticalText = `${critical.length} critical value${critical.length === 1 ? "" : "s"}`;
  const criticalList = critical.length > 0 && (
    <ul className="open-critical">
      {critical.map((i) => <li key={`${i.field}|${i.period}`}>{fieldName(i.field)}{i.period ? `, ${i.period}` : ""}</li>)}
    </ul>
  );
  const cancel = () => { setConfirming(null); setReason(""); submit.reset(); decide.reset(); };
  const reasonGiven = reason.trim().length >= 10;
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
    if (s === "submitted") action = (
      <>
        <span className="flow-msg">Sent to a checker{critical.length > 0 && ` with ${criticalText} still open`}. Waiting for their decision.</span>
        {other?.role === "checker" && <button className="btn primary" onClick={other.open}>Open as the checker →</button>}
      </>
    );
    else if (s === "approved") action = <span className="flow-msg ok">Approved. Any change now needs a new approval.</span>;
    else if (reading) action = <span className="flow-msg">Reading the documents… this page updates by itself.</span>;
    else if (!hasDocs) action = (
      <>
        {(docs.data?.length ?? 0) > 0 && <span className="flow-msg">No values read yet.</span>}
        <Link className="btn primary" to={`/ipos/${ipoId}/documents`}>Upload the RHP</Link>
      </>
    );
    else if (confirming === "open") action = (
      <div className="confirm with-open">
        <strong>{criticalText} still open</strong>
        {criticalList}
        <p className="small muted">Settle {critical.length === 1 ? "it" : "them"} first, or send the IPO as it is with a reason.
          {critical.length === 1 ? " It stays" : " They stay"} marked as open, and the checker sees this.</p>
        <input value={reason} onChange={(e) => setReason(e.target.value)} autoFocus aria-label="Reason for submitting with open values"
          maxLength={2000} placeholder="Why you are sending it now (at least 10 characters)" />
        <div className="rowflex">
          <Link className="btn" to={`/ipos/${ipoId}/review`} onClick={cancel}>Review the values</Link>
          <button className="btn primary" disabled={submit.isPending || !reasonGiven} onClick={() => submit.mutate(true)}>
            Submit with open values</button>
          <button className="btn" onClick={cancel}>Cancel</button>
        </div>
      </div>
    );
    else action = (
      <>
        {open > 0 && <Link className="flow-msg link" to={`/ipos/${ipoId}/review`}>{open} value{open === 1 ? "" : "s"} still to review</Link>}
        <button className="btn primary" disabled={submit.isPending}
          onClick={() => critical.length > 0 ? setConfirming("open") : submit.mutate(false)}>
          {s === "returned" || s === "stale" ? "Submit again" : "Submit for approval"} →
        </button>
      </>
    );
  } else if (s === "submitted") {
    if (iPrepared) action = <span className="flow-msg">You prepared part of this, so another checker must decide.</span>;
    else if (confirming === "approve" && critical.length > 0) action = (
      <div className="confirm with-open">
        <strong>{criticalText} still open</strong>
        {criticalList}
        {data.submission!.note && <p className="small">{data.submission!.submitted_by} wrote: “{data.submission!.note}”</p>}
        <input value={reason} onChange={(e) => setReason(e.target.value)} autoFocus aria-label="Reason for approving with open values"
          maxLength={2000} placeholder="Why you approve with these open (at least 10 characters)" />
        <div className="rowflex">
          <button className="btn approve" disabled={decide.isPending || !reasonGiven} onClick={() => decide.mutate("approve")}>
            Approve with open values</button>
          <button className="btn" onClick={cancel}>Cancel</button>
        </div>
      </div>
    );
    else if (confirming === "approve" || confirming === "return") action = (
      <span className="confirm">
        {confirming === "approve"
          ? <span>Approve snapshot <code>{snap}</code>: {data.submission!.field_count} values and the analyst inputs, as submitted by {data.submission!.submitted_by}?</span>
          : <input value={reason} onChange={(e) => setReason(e.target.value)} autoFocus aria-label="Reason"
              placeholder="Why it goes back to the maker (at least 10 characters)" />}
        <button className={`btn ${confirming === "approve" ? "approve" : "primary"}`} disabled={decide.isPending}
          onClick={() => decide.mutate(confirming)}>{confirming === "approve" ? "Yes, approve" : "Return to maker"}</button>
        <button className="btn" onClick={cancel}>Cancel</button>
      </span>
    );
    else action = (
      <>
        <span className="flow-msg">Submitted by <strong>{data.submission!.submitted_by}</strong> for your decision{critical.length > 0 && <>, with <b>{criticalText} still open</b></>}</span>
        <button className="btn" onClick={() => setConfirming("return")}>Return</button>
        <button className="btn approve" onClick={() => setConfirming("approve")}>✓ Approve</button>
      </>
    );
  } else if (s === "approved") {
    action = <span className="flow-msg ok">Approved by {data.decision?.checker}{critical.length > 0 && `, with ${criticalText} still open`}</span>;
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
