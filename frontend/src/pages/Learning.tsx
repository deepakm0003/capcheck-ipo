import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { fieldName } from "../fields";
import type { LearnedRule, LearnedStatus, RulesOut } from "../types";

const STATUS: Record<LearnedStatus, { label: string; tone: string }> = {
  proposed: { label: "waiting for a checker", tone: "warn" },
  approved: { label: "in use", tone: "ok" },
  rejected: { label: "rejected", tone: "" },
  withdrawn: { label: "withdrawn", tone: "" },
};

function Decide({ rule, version }: { rule: LearnedRule; version: number }) {
  const me = useUser();
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject" | "withdraw") =>
      api.post<RulesOut>(`/api/learning/rules/${rule.id}/decision`,
        { decision, reason: reason.trim() || null, expected_version: version }),
    onSuccess: (data) => { qc.setQueryData(["learning"], data); setReason(""); },
  });
  if (me.role !== "checker") return null;
  if (rule.proposed_by === me.name) return <span className="small muted">You proposed this</span>;
  if (rule.status !== "proposed" && rule.status !== "approved") return null;
  return (
    <div className="stack" style={{ gap: 6 }}>
      <input placeholder={rule.status === "approved" ? "Reason to withdraw" : "Reason (needed to reject)"}
        value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason" />
      <div className="rowflex">
        {rule.status === "proposed" && <>
          <button className="btn small primary" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>Approve</button>
          <button className="btn small" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>Reject</button>
        </>}
        {rule.status === "approved"
          && <button className="btn small" disabled={decide.isPending} onClick={() => decide.mutate("withdraw")}>Withdraw</button>}
      </div>
      {decide.error && <p className="error">{(decide.error as ApiError).message}</p>}
    </div>
  );
}

export function Learning() {
  const me = useUser();
  const { data, isLoading, error } = useQuery({ queryKey: ["learning"], queryFn: () => api.get<RulesOut>("/api/learning/rules") });
  const count = (s: LearnedStatus) => data?.rules.filter((r) => r.status === s).length ?? 0;

  return (
    <main className="page stack">
        <div>
          <h1>Learning from corrections</h1>
          <p className="muted" style={{ maxWidth: 760 }}>
            When an analyst corrects a value and shows the page that prints it, CapCheck reads the row name on that
            page and proposes it as another name for the field. A checker who did not propose it decides. Approved
            names are used from the next extraction, and every extracted value records the rule-set version it used.
            No model is trained on bank data: each rule is a row name a person can read, approve or withdraw.
          </p>
        </div>
        {isLoading && <p className="muted">Loading…</p>}
        {error && <p className="error">{(error as ApiError).message}</p>}
        {data && <>
          <div className="rowflex small" style={{ flexWrap: "wrap" }}>
            <span className="chip">Rule set version {data.version}</span>
            <span className="chip ok">✓ {count("approved")} in use</span>
            <span className="chip warn">! {count("proposed")} waiting for a checker</span>
            <span className="chip">{count("rejected") + count("withdrawn")} rejected or withdrawn</span>
          </div>
          {data.rules.length === 0
            ? <div className="card muted">Nothing learned yet. On the Review values screen, correct a value and tick
                “Teach CapCheck where this is printed”.</div>
            : (
              <div className="card" style={{ padding: 0, overflowX: "auto" }}>
                <table className="data">
                  <thead>
                    <tr><th>Field</th><th>Row name learned</th><th>Where it was found</th><th>Proposed by</th>
                      <th>Status</th><th>{me.role === "checker" ? "Decision" : "Decided by"}</th></tr>
                  </thead>
                  <tbody>
                    {data.rules.map((r) => (
                      <tr key={r.id}>
                        <td>{fieldName(r.field)}</td>
                        <td><strong>“{r.label}”</strong></td>
                        <td className="small">
                          {r.example.file_name}, p. {r.example.page}{r.example.period ? `, ${r.example.period}` : ""}
                          <div className="muted">prints <span className="num">{r.example.printed}</span>: “{r.example.quote.slice(0, 120)}”</div>
                        </td>
                        <td className="small">{r.proposed_by}<div className="muted">{new Date(r.proposed_at).toLocaleString("en-IN")}</div></td>
                        <td><span className={`chip ${STATUS[r.status].tone}`}>{STATUS[r.status].label}</span></td>
                        <td className="small">
                          {r.decided_by && <div>{r.decided_by}{r.reason ? `: ${r.reason}` : ""}</div>}
                          <Decide rule={r} version={data.version} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
        </>}
    </main>
  );
}
