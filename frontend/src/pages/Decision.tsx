import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import type { AnalystInputs, ComplianceTest, InputsOut, PolicyResult, RuleStatus } from "../types";
import "./decision.css";

const RULE_NAMES: Record<string, string> = {
  rating_floor: "Credit rating", min_market_cap: "Market capitalisation", profitability_3y: "Three-year profitability",
  min_free_float: "Free float", bank_holding_lt_1pct: "Bank holding", group_industry_cap: "Group / industry exposure",
  stop_loss_5pct: "Stop-loss",
};

const STATUS: Record<RuleStatus, [string, string]> = {
  pass: ["chip ok", "✓ Pass"],
  fail: ["chip bad", "✕ Fail"],
  conditional: ["chip warn", "! A person decides"],
  manual_review: ["chip", "? Input needed"],
};

const FIELDS: { key: keyof AnalystInputs; label: string; hint: string; type?: string }[] = [
  { key: "rating", label: "Credit rating", hint: "e.g. CRISIL A", type: "text" },
  { key: "rating_outlook", label: "Rating outlook", hint: "Stable / Positive / Negative", type: "text" },
  { key: "free_float_pct", label: "Free float after the offer (%)", hint: "from the shareholding pattern" },
  { key: "bank_existing_shares", label: "Shares AU already holds", hint: "from the exposure book" },
  { key: "group_existing_exposure_crore", label: "Existing group / industry exposure (₹ cr)", hint: "from the exposure book" },
  { key: "acquisition_price", label: "Acquisition price (₹)", hint: "for the stop-loss trigger" },
];

function crore(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function clean(values: AnalystInputs): AnalystInputs {
  return Object.fromEntries(Object.entries(values).filter(([, v]) => v !== "" && v !== null && v !== undefined));
}

function Verdict({ r }: { r: PolicyResult }) {
  const count = (s: RuleStatus) => r.tests.filter((t) => t.status === s).length;
  const fail = count("fail");
  const open = count("conditional") + count("manual_review");
  const headline = fail > 0 ? "Outside policy" : open > 0 ? "Within policy, subject to review" : "Within policy";
  const tone = fail > 0 ? "bad" : open > 0 ? "warn" : "ok";
  return (
    <div className={`verdict ${tone}`}>
      <div className="small muted">Can AU invest in this IPO?</div>
      <h2>{headline}</h2>
      <div className="rowflex small" style={{ flexWrap: "wrap", gap: 6 }}>
        <span className="chip ok num">✓ {count("pass")} pass</span>
        {open > 0 && <span className="chip warn num">! {open} for a person to decide</span>}
        {fail > 0 && <span className="chip bad num">✕ {fail} fail</span>}
        <span className="muted">of {r.tests.length} rules in policy {r.policy_version}</span>
      </div>
      {r.conclusion.startsWith("blocked") && (
        <p className="small muted">These rules are a draft until a checker confirms them, so CapCheck shows each
          result but gives no automated overall conclusion.</p>
      )}
    </div>
  );
}

function Capacity({ r, proposed, setProposed, editable }: {
  r: PolicyResult; proposed: string; setProposed: (v: string) => void; editable: boolean;
}) {
  const max = r.max_allotment_crore === null ? null : Number(r.max_allotment_crore);
  const top = Math.max(10, Math.ceil(((max ?? 50) * 1.5) / 5) * 5);
  return (
    <div className="capacity card">
      <div className="small muted">Most AU can be allotted within its limits</div>
      {max === null
        ? <p className="muted">Needs the exposure-book figures: {r.capacity_reason}</p>
        : (
          <>
            <div className="cap-figure num">₹{crore(r.max_allotment_crore)} cr</div>
            <div className="small muted">set by the {RULE_NAMES[r.capacity_rule ?? ""] ?? "limit"} rule ·
              smallest headroom across the limit rules</div>
          </>
        )}
      <label className="what-if">
        <span>Proposed allotment (₹ cr) {editable ? "· try a figure" : ""}</span>
        <div className="rowflex">
          <input type="range" min={0} max={top} step={0.5} value={Number(proposed || 0)}
            onChange={(e) => setProposed(e.target.value)} aria-label="Proposed allotment slider" />
          <input className="num" style={{ width: 110 }} value={proposed} inputMode="decimal"
            onChange={(e) => setProposed(e.target.value.replace(/[^0-9.]/g, ""))} aria-label="Proposed allotment" />
        </div>
        {max !== null && Number(proposed) > max && (
          <span className="error">Above the most the limits allow: see the rules that fail below</span>
        )}
      </label>
    </div>
  );
}

function RuleCard({ t }: { t: ComplianceTest }) {
  const [cls, word] = STATUS[t.status];
  const head = t.headroom_crore === null ? null : Number(t.headroom_crore);
  return (
    <div className={`rule card${t.binding ? " binding" : ""}`}>
      <div className="rowflex" style={{ alignItems: "baseline" }}>
        <h3>{RULE_NAMES[t.rule_id] ?? t.rule_id}</h3>
        {t.binding && <span className="chip">sets the limit</span>}
        <span className="spacer" />
        <span className={cls}>{word}</span>
      </div>
      <div className="rule-grid small">
        <span className="muted">Policy</span><span>{t.threshold}</span>
        <span className="muted">This IPO</span><span className="tnum">{t.actual ?? "not available"}</span>
        {head !== null && <><span className="muted">Headroom</span><span className="num"><strong>₹{crore(t.headroom_crore)} cr</strong></span></>}
      </div>
      {(t.status === "conditional" || t.status === "manual_review" || t.status === "fail") && (
        <p className="small muted">{t.reason}</p>
      )}
    </div>
  );
}

export function Decision({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const qc = useQueryClient();
  const editable = me.role === "maker";
  const saved = useQuery({ queryKey: ["inputs", ipoId], queryFn: () => api.get<InputsOut>(`/api/ipos/${ipoId}/inputs`) });
  const [values, setValues] = useState<AnalystInputs | null>(null);
  useEffect(() => { if (saved.data && values === null) setValues(saved.data.values); }, [saved.data, values]);

  const current = useMemo(() => clean(values ?? {}), [values]);
  const debounced = useDebounced(current, 450);
  const dirty = saved.data ? JSON.stringify(clean(saved.data.values)) !== JSON.stringify(current) : false;
  const result = useQuery({
    queryKey: ["policy", ipoId, debounced],
    queryFn: () => api.post<PolicyResult>(`/api/ipos/${ipoId}/policy/evaluate`, debounced),
    enabled: values !== null, placeholderData: (prev) => prev,
  });

  const [reason, setReason] = useState("");
  const save = useMutation({
    mutationFn: () => api.put<InputsOut>(`/api/ipos/${ipoId}/inputs`, { values: current, reason: reason || null }),
    onSuccess: (out) => {
      qc.setQueryData(["inputs", ipoId], out);
      qc.invalidateQueries({ queryKey: ["note", ipoId] });
      qc.invalidateQueries({ queryKey: ["approval", ipoId] });
      setReason("");
    },
  });

  const set = (k: keyof AnalystInputs) => (v: string) => setValues((s) => ({ ...(s ?? {}), [k]: v }));
  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate();
  }

  if (!values || !result.data) return <main className="page muted">Checking the policy…</main>;
  const r = result.data;
  return (
    <main className="decision">
      <div className="decision-top">
        <Verdict r={r} />
        <Capacity r={r} proposed={values.proposed_allotment_crore ?? ""} setProposed={set("proposed_allotment_crore")}
          editable={editable} />
      </div>
      {dirty && (
        <div className="what-if-bar small">
          <span className="chip warn">What-if</span> These results use figures that are not saved.
          {editable && (
            <form className="rowflex" onSubmit={submit} style={{ marginLeft: "auto" }}>
              <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason for the change"
                style={{ width: 240, padding: "4px 8px" }} aria-label="Reason" />
              <button className="btn small primary" disabled={save.isPending}>Save as version {(saved.data?.version ?? 0) + 1}</button>
              <button type="button" className="btn small" onClick={() => setValues(saved.data!.values)}>Undo</button>
            </form>
          )}
          {save.error && <span className="error">{(save.error as ApiError).message}</span>}
        </div>
      )}
      <div className="decision-body">
        <section className="rules">
          {r.tests.map((t) => <RuleCard key={t.rule_id} t={t} />)}
        </section>
        <aside className="card inputs-card">
          <h3>Analyst inputs</h3>
          <p className="small muted">Figures the offer documents do not contain. Everything the documents state
            (market cap, profits, shares, price) comes from verified values and cannot be typed here.</p>
          {FIELDS.map((f) => (
            <label key={f.key}>{f.label}
              <input value={(values[f.key] as string) ?? ""} onChange={(e) => set(f.key)(e.target.value)}
                placeholder={f.hint} disabled={!editable} inputMode={f.type === "text" ? "text" : "decimal"} />
            </label>
          ))}
          <p className="small muted">
            {saved.data?.version
              ? `Saved version ${saved.data.version} by ${saved.data.created_by}${saved.data.reason ? `: “${saved.data.reason}”` : ""}.`
              : "Not saved yet."}
          </p>
        </aside>
      </div>
    </main>
  );
}
