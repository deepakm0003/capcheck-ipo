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

const ORDER: Record<RuleStatus, number> = { fail: 0, conditional: 1, manual_review: 2, pass: 3 };
const ICON: Record<RuleStatus, string> = { pass: "✓", fail: "✕", conditional: "!", manual_review: "?" };

/** Ring of the rule results: one arc per rule, coloured by its status. */
function Ring({ tests }: { tests: ComplianceTest[] }) {
  const n = tests.length || 1;
  const sorted = [...tests].sort((a, b) => ORDER[b.status] - ORDER[a.status]);
  const R = 42, C = 2 * Math.PI * R, gap = 3;
  const pass = tests.filter((x) => x.status === "pass").length;
  return (
    <svg className="ring" viewBox="0 0 100 100" role="img" aria-label={`${pass} of ${tests.length} rules pass`}>
      <circle cx="50" cy="50" r={R} className="ring-bg" />
      {sorted.map((x, i) => (
        <circle key={x.rule_id} cx="50" cy="50" r={R} className={`ring-seg ${x.status}`}
          strokeDasharray={`${C / n - gap} ${C}`} strokeDashoffset={-(C / n) * i}
          style={{ animationDelay: `${i * 70}ms` }} />
      ))}
      <text x="50" y="49" className="ring-n">{pass}/{tests.length}</text>
      <text x="50" y="64" className="ring-l">pass</text>
    </svg>
  );
}

function Verdict({ r }: { r: PolicyResult }) {
  const count = (s: RuleStatus) => r.tests.filter((t) => t.status === s).length;
  const fail = count("fail");
  const open = count("conditional") + count("manual_review");
  const headline = fail > 0 ? "Outside policy" : open > 0 ? "Within policy, subject to review" : "Within policy";
  const tone = fail > 0 ? "bad" : open > 0 ? "warn" : "ok";
  const sub = fail > 0
    ? `${fail} rule${fail === 1 ? "" : "s"} fail${fail === 1 ? "s" : ""}: AU cannot invest at these figures.`
    : open > 0
      ? `Every limit is met. ${open} rule${open === 1 ? " needs" : "s need"} a person's judgement before the committee.`
      : "Every rule passes at these figures.";
  return (
    <div className={`verdict ${tone}`}>
      <Ring tests={r.tests} />
      <div className="verdict-text">
        <div className="dk-label">Can AU invest in this IPO?</div>
        <h2>{headline}</h2>
        <p>{sub}</p>
        <div className="rowflex small" style={{ flexWrap: "wrap", gap: 6 }}>
          <span className="chip ok num">✓ {count("pass")} pass</span>
          {open > 0 && <span className="chip warn num">! {open} for a person</span>}
          {fail > 0 && <span className="chip bad num">✕ {fail} fail</span>}
          <span className="muted">policy {r.policy_version} · at the {r.price_point} price</span>
        </div>
        {r.conclusion.startsWith("blocked") && (
          <p className="small muted draft-note">These rules are a draft until a checker confirms them, so CapCheck shows
            each result but gives no automated overall conclusion.</p>
        )}
      </div>
    </div>
  );
}

function Capacity({ r, proposed, setProposed, editable }: {
  r: PolicyResult; proposed: string; setProposed: (v: string) => void; editable: boolean;
}) {
  const max = r.max_allotment_crore === null ? null : Number(r.max_allotment_crore);
  const top = Math.max(10, Math.ceil(((max ?? 50) * 1.5) / 5) * 5);
  const p = Number(proposed || 0);
  const over = max !== null && p > max;
  const pct = (v: number) => `${Math.min(100, (100 * v) / top)}%`;
  return (
    <div className="capacity">
      <div className="dk-label">Most AU can be allotted within its limits</div>
      {max === null
        ? <p className="cap-missing">Needs the exposure-book figures: {r.capacity_reason}</p>
        : (
          <>
            <div className="cap-figure num">₹{crore(r.max_allotment_crore)}<span> cr</span></div>
            <div className="small cap-why">set by the {RULE_NAMES[r.capacity_rule ?? ""] ?? "limit"} rule, the smallest headroom</div>
          </>
        )}
      <div className="gauge" aria-hidden>
        {max !== null && <span className="gauge-room" style={{ width: pct(max) }} />}
        <span className={`gauge-fill${over ? " over" : ""}`} style={{ width: pct(p) }} />
        {max !== null && <span className="gauge-max" style={{ left: pct(max) }}><i>limit</i></span>}
      </div>
      <label className="what-if">
        <span>Proposed allotment (₹ cr){editable ? " · try a figure" : ""}</span>
        <div className="rowflex">
          <input type="range" min={0} max={top} step={0.5} value={p}
            onChange={(e) => setProposed(e.target.value)} aria-label="Proposed allotment slider" />
          <input className="num" style={{ width: 96 }} value={proposed} inputMode="decimal"
            onChange={(e) => setProposed(e.target.value.replace(/[^0-9.]/g, ""))} aria-label="Proposed allotment" />
        </div>
        {over
          ? <span className="cap-over">Above the most the limits allow: see the rules that fail below</span>
          : max !== null && <span className="cap-left">₹{crore(String(max - p))} cr of room left after this allotment</span>}
      </label>
    </div>
  );
}

function KeyFacts({ r }: { r: PolicyResult }) {
  const f = r.facts as Record<string, unknown>;
  const pat = { ...(f.annual_pat_crore as Record<string, string> | undefined), ...(f.stub_pat_crore as Record<string, string> | undefined) };
  const years = Object.entries(pat);
  const big = Math.max(1, ...years.map(([, v]) => Math.abs(Number(v))));
  const txt = (v: unknown) => (v === null || v === undefined || v === "" ? "—" : String(v));
  return (
    <div className="facts">
      <div className="fact"><span className="dk-label">Price used</span>
        <strong className="num">₹{txt(f.price)}</strong><span className="small muted">{r.price_point} of the band</span></div>
      <div className="fact"><span className="dk-label">Market cap after the offer</span>
        <strong className="num">₹{crore(f.market_cap_crore as string)} cr</strong><span className="small muted">price × post-issue shares</span></div>
      <div className="fact"><span className="dk-label">Credit rating</span>
        <strong>{txt(f.rating)}</strong><span className="small muted">{txt(f.rating_outlook)} outlook</span></div>
      <div className="fact"><span className="dk-label">Free float</span>
        <strong className="num">{txt(f.free_float_pct)}%</strong><span className="small muted">after the offer</span></div>
      <div className="fact pat"><span className="dk-label">Profit after tax (₹ cr)</span>
        <div className="pbars">
          {years.map(([y, v]) => {
            const n = Number(v);
            return (
              <div key={y} className={`pbar${n < 0 ? " neg" : ""}`} title={`${y}: ${crore(v)}`}>
                <span className="pbar-v num">{crore(v)}</span>
                <span className="pbar-col"><i style={{ height: `${Math.max(6, (100 * Math.abs(n)) / big)}%` }} /></span>
                <span className="pbar-y">{y}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function RuleCard({ t }: { t: ComplianceTest }) {
  const [cls, word] = STATUS[t.status];
  const head = t.headroom_crore === null ? null : Number(t.headroom_crore);
  return (
    <div className={`rule ${t.status}${t.binding ? " binding" : ""}`}>
      <span className="rule-icon" aria-hidden>{ICON[t.status]}</span>
      <div className="rule-main">
        <div className="rule-head">
          <h3>{RULE_NAMES[t.rule_id] ?? t.rule_id}</h3>
          {t.binding && <span className="chip limit">sets the limit</span>}
          <span className={cls}>{word}</span>
        </div>
        <p className="small muted">{t.description}</p>
        <div className="rule-grid small">
          <span className="k">Policy</span><span>{t.threshold}</span>
          <span className="k">This IPO</span><span className="tnum"><strong>{t.actual ?? "not available"}</strong></span>
          {head !== null && <><span className="k">Headroom</span>
            {head < 0
              ? <span className="num over-by"><strong>₹{crore(String(-head))} cr over the limit</strong></span>
              : <span className="num"><strong>₹{crore(t.headroom_crore)} cr</strong> left</span>}</>}
        </div>
        {(t.status === "conditional" || t.status === "manual_review" || t.status === "fail") && (
          <p className="rule-why small">{t.reason}</p>
        )}
      </div>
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
      <KeyFacts r={r} />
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
          <h3 className="rules-title">The bank's investment rules <span className="muted">· needing a person first</span></h3>
          {[...r.tests].sort((a, b) => ORDER[a.status] - ORDER[b.status]).map((t) => <RuleCard key={t.rule_id} t={t} />)}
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
