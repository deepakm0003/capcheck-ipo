import { useQuery } from "@tanstack/react-query";
import { NavLink, Navigate, Route, Routes, useParams } from "react-router-dom";

import { api } from "../api";
import { ApprovalFlow } from "../components/ApprovalFlow";
import type { Approval, Ipo } from "../types";
import { Decision } from "./Decision";
import { Documents } from "./Documents";
import { Note } from "./Note";
import { Review } from "./Review";

const APPROVAL_CHIP: Record<Approval["state"], [string, string]> = {
  draft: ["chip", "Draft"],
  submitted: ["chip warn", "! Awaiting checker"],
  approved: ["chip ok", "✓ Approved"],
  returned: ["chip bad", "✕ Returned to maker"],
  stale: ["chip bad", "! Changed after approval"],
};

export function IpoWorkspace() {
  const { ipoId = "" } = useParams();
  const ipo = useQuery({ queryKey: ["ipo", ipoId], queryFn: () => api.get<Ipo>(`/api/ipos/${ipoId}`) });
  const approval = useQuery({ queryKey: ["approval", ipoId],
    queryFn: () => api.get<Approval>(`/api/ipos/${ipoId}/approval`) });
  if (ipo.isError) return <main className="page"><p className="error">{ipo.error.message}</p></main>;
  const chip = approval.data ? APPROVAL_CHIP[approval.data.state] : null;

  return (
    <div className="workspace">
      <div className="rowflex ws-head">
        <span className="ws-mark" aria-hidden>{(ipo.data?.issuer_name ?? "?").slice(0, 1)}</span>
        <h1>{ipo.data?.issuer_name ?? "…"}</h1>
        {chip && <span className={chip[0]} title={approval.data?.label}>{chip[1]}</span>}
      </div>
      <nav className="tabs">
        {[["documents", "1 · Documents"], ["review", "2 · Review values"], ["decision", "3 · Policy checks"], ["note", "4 · IC note"]].map(([path, label]) => (
          <NavLink key={path} to={`/ipos/${ipoId}/${path}`} className={({ isActive }) => `tab${isActive ? " active" : ""}`}>{label}</NavLink>
        ))}
      </nav>
      <ApprovalFlow ipoId={ipoId} />
      <Routes>
        <Route path="documents" element={<Documents ipoId={ipoId} />} />
        <Route path="review" element={<Review ipoId={ipoId} />} />
        <Route path="decision" element={<Decision ipoId={ipoId} />} />
        <Route path="note" element={<Note ipoId={ipoId} />} />
        <Route path="*" element={<Navigate to={`/ipos/${ipoId}/review`} replace />} />
      </Routes>
    </div>
  );
}
