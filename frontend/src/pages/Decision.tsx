import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import type {
  AnalystInputs, PastOutcome, TrackRecord, AnchorAnalysis, AnchorCheck, BandPrinted, ComplianceTest, Holding, InputsOut, LimitResult, LimitsBook,
  PolicyResult, PriceBand, RuleStatus,
} from "../types";
import type { ValMetric, Valuation } from "../types";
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
  monitoring: ["chip dk-monitor", "◷ Monitoring item"],
};

const FIELDS: { key: keyof AnalystInputs; label: string; hint: string; type?: string; options?: string[] }[] = [
  { key: "rating", label: "Credit rating", hint: "e.g. CRISIL A", type: "text" },
  { key: "rating_outlook", label: "Rating outlook", hint: "Stable / Positive / Negative", type: "text" },
  { key: "free_float_pct", label: "Free float after the offer (%)", hint: "from the shareholding pattern" },
  { key: "bank_existing_shares", label: "Shares AU already holds", hint: "from the exposure book" },
  { key: "group_existing_exposure_crore", label: "Existing group / industry exposure (₹ cr)", hint: "from the exposure book" },
  { key: "acquisition_price", label: "Acquisition price (₹)", hint: "for the stop-loss trigger" },
  // the regulatory capital-market limits in the policy file: a percentage of Tier 1 capital
  { key: "tier1_capital_crore", label: "Tier 1 capital (₹ cr)", hint: "from the latest capital adequacy return" },
  { key: "cme_aggregate_exposure_crore", label: "Capital market exposure today (₹ cr)", hint: "aggregate, from the exposure book" },
  { key: "cme_direct_exposure_crore", label: "Direct investment exposure today (₹ cr)", hint: "from the exposure book" },
  // lines of the IC note the documents do not state
  { key: "sector_industry", label: "Sector / industry (for the note)", hint: "e.g. Defence electronics", type: "text" },
  { key: "expected_listing_premium", label: "Expected listing premium per share (₹)", hint: "your figure; never computed" },
  { key: "expected_pat_next_fy_crore", label: "Expected PAT next year (₹ cr)", hint: "for the bank's forward price to book" },
  { key: "tentative_listing_date", label: "Tentative listing date (analyst)", hint: "YYYY-MM-DD", type: "text" },
  { key: "rbi_defaulter_check", label: "RBI defaulter list check", hint: "a person checks and records it",
    type: "select", options: ["not on the list", "on the list"] },
  { key: "rbi_defaulter_checked_on", label: "RBI defaulter list checked on", hint: "YYYY-MM-DD", type: "text" },
  { key: "analyst_rationale", label: "Your recommendation and rationale (for the note)",
    hint: "In your own words. CapCheck and the AI never draft or change this.", type: "textarea" },
];

/** The API's 422 detail, keyed by analyst input; anything else under "_". */
function fieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  const detail = err instanceof ApiError ? err.detail : null;
  if (Array.isArray(detail)) {
    for (const d of detail as { loc?: unknown[]; msg?: string }[]) {
      const key = d.loc?.find((x) => typeof x === "string" && x !== "body") as string | undefined;
      out[key ?? "_"] = String(d.msg ?? "invalid").replace(/^Value error, /, "");
    }
  } else {
    out._ = err instanceof Error ? err.message : "the policy could not be evaluated";
  }
  return out;
}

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
  return Object.fromEntries(Object.entries(values).filter(([, v]) =>
    v !== "" && v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0)));
}

function fmt(v: string | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  return Number(v).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** ₹ amount in crore, or a dash when there is no figure. */
function cr(v: string | null | undefined): string {
  return v === null || v === undefined ? "—" : `₹${fmt(v)} cr`;
}

/** A percentage as the limits book states it: 20%, 1.5%. */
function pctText(v: string): string {
  return `${Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 })}%`;
}

const ORDER: Record<RuleStatus, number> = { fail: 0, conditional: 1, manual_review: 2, monitoring: 3, pass: 4 };
const ICON: Record<RuleStatus, string> = { pass: "✓", fail: "✕", conditional: "!", manual_review: "?", monitoring: "◷" };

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

/** A checker confirms that the packaged rules match the bank's policy; until then every
 *  conclusion is blocked. Recorded once per policy version, in the repository and the audit log. */
function ConfirmPolicy({ r, ipoId }: { r: PolicyResult; ipoId: string }) {
  const me = useUser();
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const confirmPolicy = useMutation({
    mutationFn: () => api.post<unknown>("/api/policy/confirm", { policy_version: r.policy_version, reason: reason || null }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["policy", ipoId] });
      qc.invalidateQueries({ queryKey: ["note", ipoId] });
      qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
  if (r.policy_confirmed_by) {
    return (
      <p className="small muted dk-confirmed">Policy {r.policy_version} confirmed by {r.policy_confirmed_by}
        {r.policy_confirmed_at && ` on ${new Date(r.policy_confirmed_at).toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" })}`}.</p>
    );
  }
  if (me.role !== "checker") {
    return (
      <p className="small muted draft-note">These rules are a draft until a checker confirms them, so CapCheck shows
        each result but gives no automated overall conclusion.</p>
    );
  }
  return (
    <form className="dk-confirm" onSubmit={(e) => { e.preventDefault(); confirmPolicy.mutate(); }}>
      <p className="small muted">These rules are a draft until a checker confirms that they match the bank's policy.
        Confirming records your name, the policy version and the time in the audit log.</p>
      <div className="rowflex">
        <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Note (optional)" aria-label="Note"
          maxLength={1000} style={{ width: 240, padding: "4px 8px" }} />
        <button className="btn small primary" disabled={confirmPolicy.isPending}>Confirm policy {r.policy_version}</button>
      </div>
      {confirmPolicy.error && <span className="error small">{(confirmPolicy.error as ApiError).message}</span>}
    </form>
  );
}

function Verdict({ r, ipoId, stale, error }: { r: PolicyResult; ipoId: string; stale: boolean; error: string | null }) {
  const count = (s: RuleStatus) => r.tests.filter((t) => t.status === s).length;
  const fail = count("fail");
  const open = count("conditional") + count("manual_review");
  const monitoring = count("monitoring");
  const headline = fail > 0 ? "Outside policy" : open > 0 ? "Within policy, subject to review" : "Within policy";
  const tone = fail > 0 ? "bad" : open > 0 ? "warn" : "ok";
  const sub = fail > 0
    ? `${fail} rule${fail === 1 ? "" : "s"} fail${fail === 1 ? "s" : ""} at these figures.`
    : open > 0
      ? `Every limit is met. ${open} rule${open === 1 ? " needs" : "s need"} a person's judgement before the committee.`
      : "Every rule passes at these figures.";
  return (
    <div className={`verdict ${tone}`}>
      <Ring tests={r.tests} />
      <div className="verdict-text">
        <div className="dk-label">Policy checks</div>
        <h2>{headline}</h2>
        <p>{sub}</p>
        {stale && (
          <p className="small dk-stale" role="status">
            <span className="chip warn">Out of date</span> {error
              ? `These results are for the last valid inputs. ${error}`
              : "These results are for the last valid inputs; the ones you are typing have not been evaluated yet."}
          </p>
        )}
        <div className="rowflex small" style={{ flexWrap: "wrap", gap: 6 }}>
          <span className="chip ok num">✓ {count("pass")} pass</span>
          {open > 0 && <span className="chip warn num">! {open} for a person</span>}
          {fail > 0 && <span className="chip bad num">✕ {fail} fail</span>}
          {monitoring > 0 && <span className="chip dk-monitor num" title="Tested against the market price after listing">◷ {monitoring} monitoring</span>}
          <span className="muted">policy {r.policy_version} · at the {r.price_point} price</span>
        </div>
        <ConfirmPolicy r={r} ipoId={ipoId} />
      </div>
    </div>
  );
}

function Capacity({ r, proposed, setProposed, editable, derived }: {
  r: PolicyResult; proposed: string; setProposed: (v: string) => void; editable: boolean; derived: boolean;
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
        <span>{derived ? "Expected allotment at the lowest subscription scenario (₹ cr)" : "Proposed allotment (₹ cr)"}
          {editable ? " · try a figure" : ""}</span>
        <div className="rowflex">
          <input type="range" min={0} max={top} step={0.5} value={p} disabled={!editable}
            onChange={(e) => setProposed(e.target.value)} aria-label="Proposed allotment slider" />
          <input className="num" style={{ width: 96 }} value={proposed} inputMode="decimal" disabled={!editable}
            onChange={(e) => setProposed(e.target.value.replace(/[^0-9.]/g, ""))} aria-label="Proposed allotment" />
        </div>
        {over
          ? <span className="cap-over">Above the most the limits allow: see the rules that fail below</span>
          : max !== null && <span className="cap-left">₹{crore(String(max - p))} cr of room left after this allotment</span>}
      </label>
    </div>
  );
}

const BAND_NAMES: Record<string, string> = {
  market_cap: "Market capitalisation", offer_size: "Offer size (net of employee discount)", pe: "P/E (diluted EPS)",
  full_book: "Full book", pb: "Price to book", ev_ebitda: "EV / EBITDA",
};

function bandValue(v: string | null, unit: string): string {
  if (v === null) return "—";
  if (unit === "INR crore") return `₹${fmt(v)} cr`;
  if (unit === "INR") return `₹${fmt(v)}`;
  if (unit === "x") return `${fmt(v, 1)}×`;
  return fmt(v);
}

function printedText(p: BandPrinted): string {
  const v = p.stated === null ? "—" : Number(p.stated).toLocaleString("en-IN");
  return `${v}${p.unit === "x" ? "×" : ` ${p.unit.replace("INR ", "₹ ")}`}`;
}

/** Every price-dependent figure at the floor and the cap. The bank decides at the cap; sources
 * often publish at the floor, and this replaces converting them by hand. */
function PriceBandCard({ ipoId, version }: { ipoId: string; version: number | undefined }) {
  const q = useQuery({
    queryKey: ["price-band", ipoId, version],
    queryFn: () => api.get<PriceBand>(`/api/ipos/${ipoId}/price-band`),
  });
  const b = q.data;
  if (!b) return null;
  const differs = b.policy.filter((p) => b.policy_differs.includes(p.rule_id));
  return (
    <section className="card pb-card">
      <div className="pb-head">
        <div>
          <div className="dk-label">Upper and lower price band</div>
          <h3>Every price-based figure at both ends of the band</h3>
          <p className="small muted">The decision uses the upper band. Figures a document prints at either end are
            recalculated there; the other end comes from the same formula, not from scaling the printed number.</p>
        </div>
        <div className="pb-prices">
          <div><span className="dk-label">Lower band</span><strong className="num">₹{fmt(b.floor_price)}</strong></div>
          <div className="pb-used"><span className="dk-label">Upper band · used</span><strong className="num">₹{fmt(b.cap_price)}</strong></div>
          {b.width_pct && <div><span className="dk-label">Band width</span><strong className="num">{fmt(b.width_pct, 2)}%</strong></div>}
        </div>
      </div>
      <table className="pb-table">
        <thead>
          <tr><th>Figure</th><th>Lower band</th><th>Upper band (used)</th><th>Change</th><th>Printed in the documents</th></tr>
        </thead>
        <tbody>
          {b.rows.map((r) => (
            <tr key={`${r.metric}-${r.period ?? ""}`}>
              <td><strong>{r.label ?? BAND_NAMES[r.metric] ?? r.metric.replace(/_/g, " ")}</strong>{r.period && <span className="muted small"> {r.period}</span>}
                <div className="small muted pb-formula">{r.formula_text ?? r.formula}</div></td>
              <td className="num">{bandValue(r.floor, r.unit)}</td>
              <td className="num pb-cap">{bandValue(r.cap, r.unit)}</td>
              <td className="num">{r.change_pct === null ? "—" : `+${fmt(r.change_pct, 2)}%`}</td>
              <td className="small">
                {r.printed.length === 0 ? <span className="muted">not printed: calculated at both ends</span>
                  : r.printed.map((p) => (
                    <div key={p.end} className={`pb-printed${p.ok === false ? " bad" : ""}`}>
                      <span className={`chip${p.ok ? " ok" : p.ok === false ? " bad" : ""}`}>
                        {p.ok ? "✓" : p.ok === false ? "✕" : "?"} {p.end === "floor" ? "lower" : "upper"}</span>{" "}
                      {printedText(p)}{p.file_name && <span className="muted"> · {p.file_name} p{p.page}</span>}
                      {p.ok === false && <div className="pb-note">{p.note}</div>}
                    </div>
                  ))}
                {r.printed_at === "floor" && <div className="pb-note">printed at the lower band only: upper band calculated</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className={`small pb-policy${differs.length ? " bad" : ""}`}>
        {differs.length === 0
          ? "Every policy check gives the same result at both ends of the band."
          : <>The result changes across the band for: {differs.map((d) => `${RULE_NAMES[d.rule_id] ?? d.description} (lower band: ${d.floor}, upper band: ${d.cap})`).join("; ")}.
            The decision uses the upper band.</>}
      </p>
      {b.gaps.length > 0 && <p className="small muted">{b.gaps.join(" · ")}</p>}
    </section>
  );
}

function KeyFacts({ r }: { r: PolicyResult }) {
  const f = r.facts as Record<string, unknown>;
  const pat = { ...(f.annual_pat_crore as Record<string, string> | undefined), ...(f.stub_pat_crore as Record<string, string> | undefined) };
  const years = Object.entries(pat);
  const big = Math.max(1, ...years.map(([, v]) => Math.abs(Number(v))));
  const txt = (v: unknown) => (v === null || v === undefined || v === "" ? "—" : String(v));
  return (
    <div className="kfacts">
      <div className="kf"><span className="dk-label">Price used</span>
        <strong className="num">₹{txt(f.price)}</strong><span className="small muted">{r.price_point} of the band</span></div>
      <div className="kf"><span className="dk-label">Market cap after the offer</span>
        <strong className="num">₹{crore(f.market_cap_crore as string)} cr</strong><span className="small muted">price × post-issue shares</span></div>
      <div className="kf"><span className="dk-label">Credit rating</span>
        <strong>{txt(f.rating)}</strong><span className="small muted">{txt(f.rating_outlook)} outlook</span></div>
      <div className="kf"><span className="dk-label">Free float</span>
        <strong className="num">{txt(f.free_float_pct)}%</strong><span className="small muted">after the offer</span></div>
      <div className="kf pat"><span className="dk-label">Profit after tax (₹ cr)</span>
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

/** A valuation figure as the card shows it: the engine's exact decimal, or why there is none. */
function valText(m: ValMetric | null | undefined, suffix = ""): string {
  if (!m) return "—";
  if (m.result === null) return m.exception?.startsWith("P/E not meaningful") ? "n/m (loss)" : "—";
  const digits = m.unit === "INR crore" ? 1 : 2;
  const n = Number(m.result);
  const text = Math.abs(n).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${n < 0 ? "−" : ""}${text}${suffix}`;
}

/** Peer P/E strip: one bar per peer with the median marked, and the issuer's own P/E at the cap for scale. */
function PeerStrip({ v }: { v: Valuation }) {
  const peers = v.peers.filter((p) => p.pe?.usable);
  const median = v.metrics.find((m) => m.metric === "peer_median_pe");
  const own = v.points.find((p) => p.point === "cap")?.metrics.find((m) => m.metric === "pe");
  const values = [...peers.map((p) => Number(p.pe!.value)), own?.result ? Number(own.result) : 0];
  const top = Math.max(1, ...values) * 1.08;
  const x = (n: number) => `${Math.min(100, (100 * n) / top)}%`;
  if (peers.length === 0) return <p className="small muted">No peer P/E is verified yet.</p>;
  return (
    <div className="vl-strip">
      {peers.map((p) => (
        <div key={p.index} className="vl-peer" title={`${p.name?.value ?? `Peer ${p.index}`}: P/E ${p.pe!.value}x, as the RHP prints it`}>
          <span className="vl-peer-name">{p.name?.value ?? `Peer ${p.index}`}<i>{p.basis?.value ?? ""}</i></span>
          <span className="vl-peer-bar"><i style={{ width: x(Number(p.pe!.value)) }} /></span>
          <span className="vl-peer-v num">{Number(p.pe!.value).toLocaleString("en-IN", { minimumFractionDigits: 2 })}x</span>
        </div>
      ))}
      {own?.result && (
        <div className="vl-peer vl-own" title={`The issuer at the cap price: P/E ${valText(own)}x on ${own.period} diluted EPS`}>
          <span className="vl-peer-name">This IPO at the cap<i>{own.period} EPS</i></span>
          <span className="vl-peer-bar"><i style={{ width: x(Number(own.result)) }} /></span>
          <span className="vl-peer-v num">{valText(own)}x</span>
        </div>
      )}
      {median?.result && (
        <span className="vl-median" style={{ left: `calc(178px + (100% - 250px) * ${Math.min(1, Number(median.result) / top)})` }}>
          <i>median {valText(median)}x</i>
        </span>
      )}
    </div>
  );
}

const VL_ROWS: [string, string][] = [
  ["pe", "P/E on {fy} diluted EPS"], ["pe_annualised", "P/E on annualised {stub} EPS"], ["pb", "Price to book"],
  ["pb_forward", "Price to forward book (bank's method)"], ["ev", "Enterprise value (₹ cr)"], ["ev_ebitda", "EV / EBITDA {fy}"], ["pe_vs_peer_median", "P/E vs the peer median"],
];

/** Compact valuation card: multiples at both ends of the band against the RHP's peer table. */
function ValuationCard({ ipoId }: { ipoId: string }) {
  const q = useQuery({ queryKey: ["valuation", ipoId], queryFn: () => api.get<Valuation>(`/api/ipos/${ipoId}/valuation`) });
  const v = q.data;
  if (!v || !v.available) return null;
  const at = (point: string, name: string) => v.points.find((p) => p.point === point)?.metrics.find((m) => m.metric === name);
  const label = (t: string) => t.replace("{fy}", v.latest_fy ?? "latest year").replace("{stub}", v.stub ?? "stub");
  const suffix = (name: string) => (name === "ev" ? "" : name === "pe_vs_peer_median" ? "%" : "x");
  const ok = v.checks.filter((c) => c.ok === true).length;
  const off = v.checks.filter((c) => c.ok === false);
  const ann = v.metrics.find((m) => m.metric === "eps_annualised");
  const cagr = ["revenue_cagr", "ebitda_cagr", "pat_cagr"].map((k) => v.metrics.find((m) => m.metric === k));
  const premium = at("cap", "pe_vs_peer_median");
  return (
    <section className="card vl-card">
      <div className="al-head">
        <div>
          <div className="dk-label">Valuation against peers</div>
          <h3>Multiples at the floor and the cap, against the RHP's own peer table</h3>
        </div>
        <div className="rowflex small" style={{ flexWrap: "wrap", gap: 6 }}>
          {v.checks.length > 0 && (off.length === 0
            ? <span className="chip ok">✓ {ok} printed figure{ok === 1 ? "" : "s"} match the recalculation</span>
            : <span className="chip bad" title={off.map((c) => c.name).join(", ")}>✕ {off.length} printed figure{off.length === 1 ? "" : "s"} differ</span>)}
          {premium?.result !== null && premium?.result !== undefined && (
            <span className={`chip ${Number(premium.result) > 0 ? "warn" : ""}`}>
              {Number(premium.result) > 0 ? "premium" : "discount"} to the peer median at the cap: {valText(premium, "%")}
            </span>
          )}
        </div>
      </div>
      <div className="vl-split">
        <table className="vl-table">
          <thead><tr><th /><th className="num">Floor</th><th className="num">Cap</th></tr></thead>
          <tbody>
            {VL_ROWS.filter(([name]) => name !== "pb_forward" || at("cap", name)).map(([name, text]) => (
              <tr key={name}>
                <td>{label(text)}</td>
                <td className="num">{valText(at("floor", name), suffix(name))}</td>
                <td className="num">{valText(at("cap", name), suffix(name))}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="vl-peers">
          <div className="dk-label">Peer P/E, as the RHP prints it</div>
          <PeerStrip v={v} />
        </div>
      </div>
      <div className="vl-foot small">
        {ann && (
          <span className={ann.result !== null && Number(ann.result) <= 0 ? "cap-over" : ""}>
            Annualised {v.stub} EPS: <strong className="num">{ann.result === null ? "—" : `₹${valText(ann)}`}</strong>
            <span className="muted"> = stub EPS × 12 ÷ {v.stub_months} months{ann.result !== null && Number(ann.result) <= 0 ? "; a loss, so no stub P/E" : ""}</span>
          </span>
        )}
        {v.cagr_span && cagr.some((m) => m?.result !== null) && (
          <span>CAGR {v.cagr_span}:{" "}
            {(["revenue", "EBITDA", "PAT"] as const).map((k, i) => (
              <span key={k} className="num"> {k} <strong>{valText(cagr[i], "%")}</strong></span>
            ))}
          </span>
        )}
        {v.gaps.filter((g) => g.startsWith("CAGR")).map((g) => <span key={g} className="muted">{g}.</span>)}
        <span className="muted">EV = market cap + borrowings − cash. Every figure is a formula over verified values; the IC note and the Excel working cite each page.</span>
      </div>
    </section>
  );
}

const DEFAULT_TIMES = ["25", "50", "75", "100"];

/** Application against the full book, and what it would be allotted at each QIB subscription. */
function Allotment({ r, values, set, editable }: {
  r: PolicyResult; values: AnalystInputs; editable: boolean;
  set: (k: keyof AnalystInputs) => (v: string | string[]) => void;
}) {
  const a = r.allotment;
  const times = values.oversubscription_times ?? [];
  const [timesText, setTimesText] = useState(times.join(", "));
  useEffect(() => { setTimesText((values.oversubscription_times ?? []).join(", ")); }, [values.oversubscription_times]);
  const fb = a?.full_book_crore ? Number(a.full_book_crore) : null;
  const app = values.application_crore ? Number(values.application_crore) : null;
  const pct = fb && app ? Math.min(100, (100 * app) / fb) : 0;
  return (
    <section className="card al-card">
      <div className="al-head">
        <div>
          <div className="dk-label">Application and expected allotment</div>
          <h3>What an application would be allotted</h3>
        </div>
        <div className="al-inputs">
          <label>Application (₹ cr)
            <input className="num" value={values.application_crore ?? ""} disabled={!editable} inputMode="decimal"
              placeholder="e.g. 250" onChange={(e) => set("application_crore")(e.target.value.replace(/[^0-9.]/g, ""))} />
          </label>
          <label>QIB subscription scenarios (times)
            <input className="num" value={timesText} disabled={!editable} placeholder={DEFAULT_TIMES.join(", ")}
              onChange={(e) => setTimesText(e.target.value)}
              onBlur={() => set("oversubscription_times")(timesText.split(/[ ,]+/).map((x) => x.trim()).filter(Boolean))} />
          </label>
        </div>
      </div>
      <div className="al-book">
        <div className="al-book-row">
          <span>Full book <span className="muted small">offer less the anchor portion and employee reservation</span></span>
          <strong className="num">{fb === null ? "needs the offer structure" : `₹${fmt(a!.full_book_crore)} cr`}</strong>
        </div>
        {fb !== null && app !== null && (
          <>
            <div className="al-bar" aria-hidden><i className={a?.within_full_book === false ? "over" : ""} style={{ width: `${pct}%` }} /></div>
            <p className={`small ${a?.within_full_book === false ? "cap-over" : "muted"}`}>
              {a?.within_full_book === false
                ? "The application is above the full book: it cannot be allotted in full."
                : `The application is ${fmt(String(pct), 1)}% of the full book.`}
            </p>
          </>
        )}
      </div>
      {a && a.scenarios.length > 0 ? (() => {
        const rows = [...a.scenarios.map((s) => ({ s, actual: false })),
          ...(a.actual ? [{ s: a.actual, actual: true }] : [])];
        const lowest = Math.min(...rows.map((x) => Number(x.s.times)));
        return (
        <table className="al-table">
          <thead>
            <tr><th>QIB book subscribed</th><th>Expected allotment</th><th>Shares (whole lots)</th>
              <th>Face value</th><th>% of the company</th><th>Holding vs {fmt(a.holding_limit_pct, 0)}% limit</th>
              <th>Statutory {fmt(a.statutory_limit_pct, 0)}% limit</th></tr>
          </thead>
          <tbody>
            {rows.map(({ s, actual }) => (
              <tr key={(actual ? "a" : "s") + s.times}
                className={[Number(s.times) === lowest && r.allotment_source !== "typed" ? "al-tested" : "",
                  actual ? "al-actual" : ""].join(" ").trim()}>
                <td className="num">{Number(s.times)}×{actual && (
                  <span className="al-actual-tag">actual, NSE {a.subscription?.as_of ?? ""}</span>)}</td>
                <td className="num">₹{fmt(s.value_crore)} cr</td>
                <td className="num">{fmt(s.shares, 0)}</td>
                <td className="num">₹{fmt(s.face_value_lakh)} lakh</td>
                <td className="num">{fmt(s.pct_of_post_issue, 3)}%</td>
                <td>{s.holding_ok === null ? <span className="chip">? needs existing holding</span>
                  : s.holding_ok ? <span className="chip ok">✓ below</span> : <span className="chip bad">✕ above</span>}</td>
                <td>{s.statutory_ok === null ? <span className="chip">? needs existing holding</span>
                  : s.statutory_ok ? <span className="chip ok">✓ within</span> : <span className="chip bad">✕ above</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        );
      })() : (
        <p className="small muted">Enter an application amount to see the expected allotment at each subscription level.</p>
      )}
      {a?.subscription && a.subscription.categories.length > 0 && (
        <div className="al-sub small">
          <div className="dk-label">Subscription so far (NSE bid details)</div>
          <div className="al-sub-row">
            {a.subscription.categories.map((c) => (
              <span key={c.category} className={`chip ${c.confirmed ? "" : "al-unconfirmed"}`}
                title={c.confirmed ? "checked: shares bid ÷ shares offered" : "awaiting review: no check confirmed it"}>
                {c.category} <strong className="num">{c.times ? `${fmt(c.times)}×` : "not read"}</strong>
                {!c.confirmed && " ?"}
              </span>
            ))}
          </div>
          <p className="muted">As of {a.subscription.as_of ?? "a time not stated"}
            {a.subscription.as_of_basis ? ` (${a.subscription.as_of_basis})` : ""}. It changes until the issue
            closes: upload a newer copy of the page to update.
            {a.subscription.qib_times === null && " The QIB figure is not confirmed yet, so there is no actual row."}</p>
        </div>
      )}
      {a && (
        <div className="al-extra">
          <div className="al-stat small">
            <div className="dk-label">Statutory holding limit</div>
            {a.statutory_limit_crore ? (
              <p><strong className="num">₹{fmt(a.statutory_limit_crore, 4)} cr</strong> at paid-up value:{" "}
                {a.statutory_limit_basis ?? "the lesser 30% base"} (company paid-up capital ₹{fmt(a.company_paid_up_crore, 4)} cr).
                <span className="muted"> {a.statutory_clause}</span></p>
            ) : <p className="muted">Needs the post-offer shares and face value.</p>}
          </div>
          <div className="al-cof small">
            <div className="dk-label">Cost of funds while the bid money is blocked</div>
            <div className="al-inputs">
              <label>Cost of funds (% a year)
                <input className="num" value={values.cost_of_funds_pct ?? ""} disabled={!editable} inputMode="decimal"
                  placeholder="e.g. 6.75" onChange={(e) => set("cost_of_funds_pct")(e.target.value.replace(/[^0-9.]/g, ""))} />
              </label>
              <label>Days blocked (close to refund)
                <input className="num" value={values.days_blocked ?? ""} disabled={!editable} inputMode="numeric"
                  placeholder="e.g. 3" onChange={(e) => set("days_blocked")(e.target.value.replace(/[^0-9]/g, ""))} />
              </label>
            </div>
            <p>{a.cost_of_funds_crore
              ? <>Cost: <strong className="num">₹{fmt(a.cost_of_funds_crore, 4)} cr</strong>
                <span className="muted"> = application × rate × days ÷ 365</span></>
              : <span className="muted">Enter the application, the rate and the days to work it out.</span>}</p>
          </div>
        </div>
      )}
      <div className="al-foot small">
        {a?.stop_loss_per_share && (
          <span>Stop-loss: <strong className="num">₹{fmt(a.stop_loss_per_share)}</strong> per share
            ({fmt(a.stop_loss_pct, 0)}% of the price); exit review below <strong className="num">₹{fmt(a.stop_loss_trigger_price)}</strong></span>
        )}
        <span className="muted">
          {r.allotment_source === "typed"
            ? "The policy checks use the allotment you typed."
            : r.allotment_source
              ? "The policy checks use the largest expected allotment (the lowest multiple, actual included, highlighted)."
              : "Subscription multiples are scenarios, not forecasts."}
        </span>
      </div>
    </section>
  );
}

const LIMIT_STATUS: Record<LimitResult["status"], [string, string]> = {
  pass: ["chip ok", "✓ Fits"], fail: ["chip bad", "✕ Too large"], manual_review: ["chip", "? Input needed"],
  not_applicable: ["chip", "Not applicable"],
};

/** The bank's regulatory and internal limits, from a limits book the analyst loads. */
function Limits({ r, book, setBook, editable }: {
  r: PolicyResult; book: LimitsBook | null | undefined; editable: boolean; setBook: (b: LimitsBook | null) => void;
}) {
  const [err, setErr] = useState<string | null>(null);
  async function load(file: File | undefined) {
    if (!file) return;
    setErr(null);
    try {
      const parsed = JSON.parse(await file.text()) as LimitsBook;
      if (!parsed || !Array.isArray(parsed.lines)) throw new Error("the file has no \"lines\" list");
      setBook(parsed);
    } catch (e) {
      setErr(`Could not read the limits book: ${(e as Error).message}`);
    }
  }
  return (
    <section className="card lim-card">
      <div className="al-head">
        <div>
          <div className="dk-label">Exposure limits</div>
          <h3>Room under each limit after this application</h3>
          <p className="small muted">{book
            ? `Limits book as of ${book.as_of ?? "date not stated"}${book.source ? ` · ${book.source}` : ""}`
            : "Load the bank's limits book (JSON): capital base, each limit's percentage and current exposure."}</p>
        </div>
        {editable && (
          <div className="rowflex">
            <label className="btn small">{book ? "Replace limits book" : "Load limits book"}
              <input type="file" accept="application/json,.json" hidden onChange={(e) => { load(e.target.files?.[0]); e.target.value = ""; }} />
            </label>
            {book && <button type="button" className="btn small ghost" onClick={() => setBook(null)}>Remove</button>}
          </div>
        )}
      </div>
      {err && <p className="error small">{err}</p>}
      {r.limits.length > 0 && (
        <table className="al-table">
          <thead>
            <tr><th>Limit</th><th>Basis</th><th>Limit</th><th>Current exposure</th><th>Available</th>
              <th>Room after</th><th>Result</th></tr>
          </thead>
          <tbody>
            {r.limits.map((l, i) => {
              const after = l.after_application_crore === null || l.status === "not_applicable"
                ? null : Number(l.after_application_crore);
              const [cls, word] = LIMIT_STATUS[l.status];
              return (
                <tr key={`${l.id}-${i}`} className={l.status === "not_applicable" ? "lim-na" : ""}>
                  <td><strong>{l.name}</strong><span className="lim-kind">{l.kind}</span></td>
                  <td className="small">{pctText(l.pct)} of {l.basis}</td>
                  <td className="num">{cr(l.limit_crore)}</td>
                  <td className="num">{cr(l.current_exposure_crore)}</td>
                  <td className="num">{cr(l.available_crore)}</td>
                  <td className={`num${after !== null && after < 0 ? " over-by" : ""}`}>
                    {after === null ? "—" : after < 0 ? `₹${fmt(String(-after))} cr short` : `₹${fmt(String(after))} cr`}</td>
                  <td><span className={cls} title={l.reason}>{word}</span></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {r.limits.length > 0 && <p className="small muted">Room after = limit − current exposure − this application. A formula on the bank's limits, not a bid suggestion.</p>}
      {book?.holdings && book.holdings.length > 0 && <Holdings holdings={book.holdings} />}
    </section>
  );
}

const HOLDING_GROUPS: [Holding["group"], string][] = [
  ["existing_equity", "Existing equity"], ["mainboard_ipo", "Main board IPOs"], ["sme_ipo", "SME IPOs"]];

/** The positions behind the current exposure, as the limits book lists them. */
function Holdings({ holdings }: { holdings: Holding[] }) {
  const sum = (hs: Holding[]) => hs.reduce((a, h) => a + Number(h.amount_crore), 0);
  return (
    <>
      <h4 className="lim-sub">Portfolio exposure</h4>
      <table className="al-table lim-holdings">
        <thead><tr><th>Position</th><th className="num">₹ crore</th></tr></thead>
        <tbody>
          {HOLDING_GROUPS.map(([g, title]) => {
            const hs = holdings.filter((h) => h.group === g);
            return [
              <tr key={g} className="lim-group"><td><strong>{title}</strong></td><td className="num"><strong>{fmt(String(sum(hs)))}</strong></td></tr>,
              ...hs.map((h, i) => <tr key={`${g}-${i}`}><td className="lim-pos">{h.name}</td><td className="num">{fmt(h.amount_crore)}</td></tr>),
            ];
          })}
          <tr className="lim-group"><td><strong>Total</strong></td><td className="num"><strong>{fmt(String(sum(holdings)))}</strong></td></tr>
        </tbody>
      </table>
      <p className="small muted">From the limits book. The IC note checks each sum against the limit the book names for it.</p>
    </>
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
          <span className="k">Clause</span>
          <span className={t.clause_section || t.clause_page ? "" : "muted"}
            title="Where the bank's policy extract says so: section and page, linked on a machine that holds the extract">
            {t.clause}
          </span>
          <span className="k">This IPO</span><span className="tnum"><strong>{t.actual ?? "not available"}</strong></span>
          {head !== null && <><span className="k">Headroom</span>
            {head < 0
              ? <span className="num over-by"><strong>₹{crore(String(-head))} cr over the limit</strong></span>
              : <span className="num"><strong>₹{crore(t.headroom_crore)} cr</strong> left</span>}</>}
        </div>
        {t.status !== "pass" && <p className="rule-why small">{t.reason}</p>}
      </div>
    </div>
  );
}

const CATEGORY_CLASS: Record<string, string> = {
  domestic_mutual_fund: "ab-mf", life_insurer: "ab-ins", unclassified: "ab-unc",
};

function CheckLine({ c }: { c: AnchorCheck }) {
  const [cls, mark] = c.ok === true ? ["ok", "✓"] : c.ok === false ? ["bad", "✕"] : ["na", "?"];
  const rel = c.relation === "=" ? "=" : c.relation === "<=" ? "≤" : "≥";
  return (
    <li className={`ab-check ${cls}`}>
      <span className={`chip ${cls === "ok" ? "ok" : cls === "bad" ? "bad" : ""}`}>{mark}</span>
      <span className="ab-check-name">{c.name}</span>
      <span className="num small muted">
        {c.stated !== null && c.computed !== null
          ? `${fmt(c.stated, c.unit === "percent" ? 2 : 0)} ${rel} ${fmt(c.computed, c.unit === "percent" ? 2 : 0)}`
          : c.note}
      </span>
    </li>
  );
}

/** The past record of this issue's anchor houses, always next to the result of the whole sample. */
function AnchorRecord({ ipoId }: { ipoId: string }) {
  const q = useQuery({ queryKey: ["anchor-record", ipoId], queryFn: () => api.get<TrackRecord>(`/api/ipos/${ipoId}/anchor/record`) });
  const r = q.data;
  if (!r?.available) return null;
  const pct = (v: string | null) => (v === null ? "—" : `${Number(v) > 0 ? "+" : ""}${fmt(v, 1)}%`);
  const seen = r.houses.filter((h) => h.outcome);
  const later = (o: PastOutcome, days: number) => o.later.find((h) => h.days === days && h.ipos > 0);
  const cells = (o: PastOutcome) => {
    const h = later(o, 90);
    return (
      <>
        <td className="num">{o.ipos}</td><td className="num">{pct(o.median_gain_pct)}</td>
        <td className="num">{pct(later(o, 30)?.median_change_pct ?? null)}</td><td className="num">{pct(h?.median_change_pct ?? null)}</td>
        <td className="num" title={h?.beat_low_pct && h.beat_high_pct
          ? `With so few IPOs the true share could be ${fmt(h.beat_low_pct, 0)}% to ${fmt(h.beat_high_pct, 0)}%` : undefined}>
          {h?.compared ? `${h.beat_index} of ${h.compared}` : "—"}</td>
      </>
    );
  };
  return (
    <div className="ab-record">
      <h4>How past IPOs did with these anchors</h4>
      <p className="small muted">{r.sample.ipos} past IPOs whose anchors are known, listed {r.first_listed?.slice(0, 4)} to{" "}
        {r.last_listed?.slice(0, 4)}{r.as_of ? ", all before this issue opened" : ""}. The large houses are in most IPOs, so compare
        each row with the last two.</p>
      <table className="ab-table">
        <thead><tr><th>Anchor house</th><th className="num">Share of this book</th><th className="num">Past IPOs</th>
          <th className="num">Median at opening</th><th className="num">After 30 days</th><th className="num">After 90 days</th>
          <th className="num">Beat the index in 90 days</th></tr></thead>
        <tbody>
          {seen.map((h) => (
            <tr key={h.house} title={h.named_in.join(", ")}>
              <td>{h.house}</td><td className="num">{fmt(h.book_pct, 1)}%</td>{cells(h.outcome!)}
            </tr>
          ))}
          <tr className="ab-all"><td>All past IPOs with known anchors</td><td className="num">—</td>{cells(r.sample)}</tr>
          <tr className="ab-all"><td>Every past IPO on file</td><td className="num">—</td>{cells(r.every_ipo)}</tr>
        </tbody>
      </table>
      <details className="ab-rules"><summary>What this record does not show</summary>
        <ul>{r.limits.map((l) => <li key={l}>{l}</li>)}</ul></details>
    </div>
  );
}

/** The anchor book from the allocation letter: rows, concentration, the letter's own split
 *  recomputed, and the issue split checked against the RHP. Categories are the letter's. */
function AnchorBook({ ipoId }: { ipoId: string }) {
  const q = useQuery({ queryKey: ["anchor", ipoId], queryFn: () => api.get<AnchorAnalysis>(`/api/ipos/${ipoId}/anchor`) });
  const a = q.data;
  if (!a) return null;
  if (!a.available) {
    return (
      <section className="card ab-card">
        <div className="dk-label">Anchor book</div>
        <p className="muted ab-empty">No anchor allocation letter has been read. Upload it on the Documents tab as
          “Anchor allocation letter” and press Read values; the NSE post-anchor snapshot adds the category split.</p>
      </section>
    );
  }
  const m = Object.fromEntries(a.metrics.filter((x) => x.period === null).map((x) => [x.metric, x]));
  const val = (k: string, digits = 2) => fmt(m[k]?.result ?? null, digits);
  const bookShares = m.anchor_book_shares?.result ? Number(m.anchor_book_shares.result) : 0;
  const date = a.allocation_date ? new Date(a.allocation_date.value).toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" }) : "—";
  const within = a.checks.find((c) => c.name.startsWith("anchor allocation within"));
  return (
    <section className="card ab-card">
      <div className="ab-head">
        <div>
          <div className="dk-label">Anchor book</div>
          <h3>What the anchor allocation letter records</h3>
          <p className="small muted">Letter dated {date}: {val("anchor_investor_count", 0)} anchor investors at
            ₹{a.price ? fmt(a.price.value) : "—"} per share. Each figure is read from the letter and recomputed from its rows.</p>
        </div>
        <div className="ab-stats">
          <div className="ab-stat"><span className="dk-label">Anchor book</span>
            <strong className="num">₹{val("anchor_book_crore")} cr</strong>
            <span className="small muted num">{fmt(String(bookShares), 0)} shares</span></div>
          <div className="ab-stat"><span className="dk-label">Five largest</span>
            <strong className="num">{val("anchor_top5_pct", 1)}%</strong><span className="small muted">of the book</span></div>
          <div className="ab-stat"><span className="dk-label">Ten largest</span>
            <strong className="num">{val("anchor_top10_pct", 1)}%</strong><span className="small muted">of the book</span></div>
          <div className={`ab-stat${within?.ok === false ? " bad" : ""}`}><span className="dk-label">RHP anchor portion</span>
            <strong className="num">{val("anchor_allowed_shares", 0)}</strong>
            <span className="small muted">{within?.ok === true ? "allocation within it" : within?.ok === false ? "allocation exceeds it" : "not checked"}</span></div>
        </div>
      </div>

      <div className="ab-split">
        <div className="ab-bar" aria-hidden>
          {a.category_split.map((c) => (
            <i key={c.category} className={CATEGORY_CLASS[c.category]}
              style={{ width: `${c.pct?.result ? Number(c.pct.result) : 0}%` }} title={c.name} />
          ))}
        </div>
        <ul className="ab-legend">
          {a.category_split.map((c) => (
            <li key={c.category}><i className={CATEGORY_CLASS[c.category]} />
              <span>{c.name}</span>
              <strong className="num">{c.pct?.result ? fmt(c.pct.result, 1) : "—"}%</strong>
              <span className="small muted num">{c.investors} rows{c.stated_pct ? `, letter says ${fmt(c.stated_pct.value)}%` : ""}</span>
            </li>
          ))}
        </ul>
      </div>

      <ul className="ab-checks">
        {a.checks.map((c) => <CheckLine key={c.name} c={c} />)}
      </ul>

      <table className="ab-table">
        <thead>
          <tr><th>#</th><th>Anchor investor</th><th>Category (letter)</th><th>Shares</th><th>Share of book</th><th>Printed</th><th>Amount</th></tr>
        </thead>
        <tbody>
          {a.investors.map((inv) => (
            <tr key={inv.serial} className={inv.usable ? "" : "ab-unverified"}>
              <td className="num">{inv.serial}</td>
              <td>
                {inv.name ? inv.name.value : <span className="muted">not read</span>}
                {inv.name && inv.name.confidence !== "GREEN" && (
                  <span className="chip warn ab-conf" title="Printed once in the letter: a person confirms it on the Review tab">unconfirmed</span>
                )}
              </td>
              <td><span className={`ab-cat ${CATEGORY_CLASS[inv.category?.value ?? "unclassified"]}`}>
                {(inv.category?.value ?? "unclassified").replaceAll("_", " ")}</span></td>
              <td className="num">{inv.shares ? fmt(inv.shares.value, 0) : "—"}</td>
              <td className="num">{inv.share_pct?.result ? `${fmt(inv.share_pct.result)}%` : "—"}</td>
              <td className="num muted">{inv.pct_stated ? `${fmt(inv.pct_stated.value)}%` : "—"}</td>
              <td className="num">{inv.amount ? `₹${fmt(String(Number(inv.amount.value) / 1e7))} cr` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <AnchorRecord ipoId={ipoId} />

      <details className="ab-rules">
        <summary>How investors are categorised</summary>
        <ul>
          {Object.entries(a.classification_rules).map(([k, v]) => (
            <li key={k}><span className={`ab-cat ${CATEGORY_CLASS[k]}`}>{k.replaceAll("_", " ")}</span> {v}</li>
          ))}
        </ul>
      </details>
      {a.gaps.length > 0 && <p className="small muted ab-gaps">{a.gaps.join(". ")}.</p>}
    </section>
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
    enabled: values !== null, placeholderData: (prev) => prev, retry: false,
  });
  // The last result that evaluated: shown, marked out of date, while an input is invalid or still being typed.
  const [lastGood, setLastGood] = useState<PolicyResult | null>(null);
  useEffect(() => { if (result.data && !result.isError) setLastGood(result.data); }, [result.data, result.isError]);
  const inputErrors = useMemo(() => (result.isError ? fieldErrors(result.error) : {}), [result.isError, result.error]);
  const typing = JSON.stringify(debounced) !== JSON.stringify(current);

  const [reason, setReason] = useState("");
  const save = useMutation({
    mutationFn: () => api.put<InputsOut>(`/api/ipos/${ipoId}/inputs`, { values: current, reason: reason || null }),
    onSuccess: (out) => {
      qc.setQueryData(["inputs", ipoId], out);
      qc.invalidateQueries({ queryKey: ["note", ipoId] });
      qc.invalidateQueries({ queryKey: ["approval", ipoId] });
      qc.invalidateQueries({ queryKey: ["valuation", ipoId] });
      setReason("");
    },
  });

  const set = (k: keyof AnalystInputs) => (v: string | string[]) => setValues((s) => ({ ...(s ?? {}), [k]: v }));
  const setBook = (b: LimitsBook | null) => setValues((s) => ({ ...(s ?? {}), limits_book: b }));
  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate();
  }

  const r = (result.isError ? lastGood : result.data) ?? lastGood;
  if (!values || !r) {
    return (
      <main className="page muted">
        {result.isError
          ? <span className="error" role="alert">The policy could not be evaluated: {inputErrors._ ?? (result.error as ApiError).message}</span>
          : "Checking the policy…"}
      </main>
    );
  }
  return (
    <main className="decision">
      <div className="decision-top">
        <Verdict r={r} ipoId={ipoId} stale={result.isError || typing || result.isFetching}
          error={result.isError ? (inputErrors._ ?? "Fix the input marked below.") : null} />
        <Capacity r={r} derived={!values.proposed_allotment_crore && !!r.allotment?.largest_expected_allotment_crore}
          proposed={values.proposed_allotment_crore
            || (r.allotment?.largest_expected_allotment_crore ? Number(r.allotment.largest_expected_allotment_crore).toFixed(2) : "")}
          setProposed={set("proposed_allotment_crore")}
          editable={editable} />
      </div>
      <KeyFacts r={r} />
      <PriceBandCard ipoId={ipoId} version={saved.data?.version} />
      <ValuationCard ipoId={ipoId} />
      <Allotment r={r} values={values} set={set} editable={editable} />
      <Limits r={r} book={values.limits_book} setBook={setBook} editable={editable} />
      <AnchorBook ipoId={ipoId} />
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
              {f.type === "select" ? (
                <select value={(values[f.key] as string) ?? ""} onChange={(e) => set(f.key)(e.target.value)}
                  disabled={!editable} title={f.hint}>
                  <option value="">{f.hint}</option>
                  {f.options?.map((o) => <option key={o} value={o}>{o}</option>)}
                </select>
              ) : f.type === "textarea" ? (
                <textarea value={(values[f.key] as string) ?? ""} onChange={(e) => set(f.key)(e.target.value)}
                  placeholder={f.hint} disabled={!editable} rows={6} maxLength={4000}
                  aria-invalid={inputErrors[f.key] ? true : undefined} />
              ) : (
                <input value={(values[f.key] as string) ?? ""} onChange={(e) => set(f.key)(e.target.value)}
                  placeholder={f.hint} disabled={!editable} inputMode={f.type === "text" ? "text" : "decimal"}
                  aria-invalid={inputErrors[f.key] ? true : undefined} />
              )}
              {inputErrors[f.key] && <span className="dk-input-error small" role="alert">{inputErrors[f.key]}</span>}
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
