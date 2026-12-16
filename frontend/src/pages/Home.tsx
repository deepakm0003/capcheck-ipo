import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { CountUp, useReveal } from "../motion";
import type { DashActivity, DashIpo, Dashboard, Ipo, Me } from "../types";
import "./home.css";

const DOC_LABEL: Record<string, string> = {
  rhp: "RHP", drhp: "DRHP", price_band_ad: "Price band ad", abridged_prospectus: "Abridged prospectus",
  anchor_letter: "Anchor letter", investment_policy: "Investment policy",
};

const APPROVAL: Record<DashIpo["approval_state"], [string, string]> = {
  draft: ["chip", "Draft"],
  submitted: ["chip warn", "! Awaiting checker"],
  approved: ["chip ok", "✓ Approved"],
  returned: ["chip bad", "✕ Returned to maker"],
  stale: ["chip bad", "! Changed after approval"],
};

const ACTION: Record<string, string> = {
  ipo_created: "started", document_uploaded: "uploaded", extraction_completed: "finished reading",
  extraction_failed: "could not read", field_reviewed: "reviewed a value on", inputs_saved: "saved analyst inputs for",
  policy_evaluated: "ran the policy checks for", submitted_for_approval: "submitted for approval",
  submission_approved: "approved", submission_returned: "returned to the maker", working_exported: "exported the working for",
  note_exported: "exported the IC note for", rule_proposed: "proposed a learned row name", rule_approved: "approved a learned row name",
  rule_rejected: "rejected a learned row name", rule_withdrawn: "withdrew a learned row name",
};

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function ago(ts: string) {
  const s = Math.max(0, (Date.now() - new Date(ts).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

/** The one step this IPO is waiting on, and where to do it. */
function nextStep(ipo: DashIpo, me: Me): { label: string; to: string } {
  const base = `/ipos/${ipo.id}`;
  if (ipo.documents.length === 0) return { label: "Upload documents", to: `${base}/documents` };
  if (ipo.approval_state === "submitted")
    return me.role === "checker" ? { label: "Approve or return", to: `${base}/decision` } : { label: "View", to: `${base}/note` };
  if (ipo.approval_state === "approved") return { label: "Open IC note", to: `${base}/note` };
  if (ipo.open_items > 0) return { label: `Review ${ipo.open_items} value${ipo.open_items === 1 ? "" : "s"}`, to: `${base}/review` };
  return { label: "Can AU invest?", to: `${base}/decision` };
}

function Steps({ ipo }: { ipo: DashIpo }) {
  const done = [
    ipo.documents.length > 0,
    ipo.documents.length > 0 && ipo.open_items === 0,
    ["submitted", "approved"].includes(ipo.approval_state),
    ipo.approval_state === "approved",
  ];
  const current = done.indexOf(false);
  return (
    <ol className="steps" aria-label="Progress">
      {["Documents", "Review", "Submitted", "Approved"].map((s, k) => (
        <li key={s} className={done[k] ? "done" : k === current ? "now" : ""}>
          <span className="dot">{done[k] ? "✓" : k + 1}</span>{s}
        </li>
      ))}
    </ol>
  );
}

function IpoCard({ ipo, me, delay }: { ipo: DashIpo; me: Me; delay: number }) {
  const total = ipo.counts.GREEN + ipo.counts.AMBER + ipo.counts.RED;
  const pct = (n: number) => (total ? (100 * n) / total : 0);
  const step = nextStep(ipo, me);
  const [chipClass, chipText] = APPROVAL[ipo.approval_state];
  return (
    <article className="ipo-card card" data-reveal style={{ "--d": `${delay}ms` } as React.CSSProperties}>
      <div className="rowflex" style={{ alignItems: "start" }}>
        <div className="stack" style={{ gap: 4 }}>
          <Link to={`/ipos/${ipo.id}/review`} className="ipo-name">{ipo.issuer_name}</Link>
          <span className="small muted">
            {ipo.board === "sme" ? "SME" : "Mainboard"} · started by {ipo.created_by}
            {ipo.last_activity && <> · last activity {ago(ipo.last_activity)}</>}
          </span>
        </div>
        <span className="spacer" />
        <span className={chipClass} title={ipo.approval_label}>{chipText}</span>
      </div>

      <div className="doc-chips">
        {ipo.documents.length === 0 && <span className="small muted">No documents uploaded yet</span>}
        {ipo.documents.map((d) => (
          <span key={d.file_name} className="doc-chip" title={d.file_name}>
            <span className="doc-ico" aria-hidden />{DOC_LABEL[d.doc_type] ?? d.doc_type}
            <span className="muted num">· {d.page_count.toLocaleString("en-IN")} pages</span>
          </span>
        ))}
      </div>

      {total > 0 && (
        <div className="stack" style={{ gap: 6 }}>
          <div className="bar" role="img"
            aria-label={`${ipo.counts.GREEN} verified by the checks, ${ipo.counts.AMBER} for review, ${ipo.counts.RED} not found`}>
            <span className="g" style={{ width: `${pct(ipo.counts.GREEN)}%` }} />
            <span className="a" style={{ width: `${pct(ipo.counts.AMBER)}%` }} />
            <span className="r" style={{ width: `${pct(ipo.counts.RED)}%` }} />
          </div>
          <div className="bar-legend small">
            <span title="Agreed across pages and with the accounts' own totals"><i className="g" />{ipo.counts.GREEN} verified</span>
            <span title="One check could not settle it; a person looks"><i className="a" />{ipo.counts.AMBER} for review</span>
            <span title="Not printed, or two places disagree"><i className="r" />{ipo.counts.RED} not found</span>
            <span className="spacer" />
            <span className="muted">{ipo.reviewed} reviewed by a person</span>
          </div>
        </div>
      )}

      <div className="rowflex card-foot">
        <Steps ipo={ipo} />
        <span className="spacer" />
        <Link to={step.to} className="btn primary small go-btn">{step.label} <span aria-hidden>→</span></Link>
      </div>
    </article>
  );
}

type Grouped = DashActivity & { n: number };

/** Runs of the same person doing the same thing to the same IPO read as one line. */
function group(items: DashActivity[]): Grouped[] {
  const out: Grouped[] = [];
  for (const a of items) {
    const prev = out[out.length - 1];
    if (prev && prev.actor === a.actor && prev.action === a.action && prev.ipo_id === a.ipo_id
        && a.action !== "document_uploaded" && a.action !== "extraction_completed") prev.n += 1;
    else out.push({ ...a, n: 1 });
  }
  return out;
}

function ActivityItem({ a }: { a: Grouped }) {
  let verb = ACTION[a.action] ?? a.action.replace(/_/g, " ");
  if (a.action === "field_reviewed" && a.n > 1) verb = `reviewed ${a.n} values on`;
  const target = a.action === "document_uploaded" || a.action === "extraction_completed"
    ? a.detail ?? a.issuer_name : a.issuer_name;
  return (
    <li className="act">
      <span className={`act-dot ${a.action.includes("approved") ? "ok" : a.action.includes("returned") || a.action.includes("failed") ? "bad" : ""}`} />
      <div>
        <div className="small"><strong>{a.actor}</strong> {verb} {target && <span className="act-target">{target}</span>}</div>
        <div className="small muted">{a.role} · {ago(a.ts)}</div>
      </div>
    </li>
  );
}

function NeedsYou({ data, me }: { data: Dashboard; me: Me }) {
  if (me.role === "checker") {
    const waiting = data.ipos.filter((i) => i.approval_state === "submitted");
    if (waiting.length === 0) return <div className="needs calm">Nothing is waiting for your approval.</div>;
    return (
      <div className="needs">
        <span><strong>{waiting[0].issuer_name}</strong>{waiting.length > 1 && ` and ${waiting.length - 1} more`} waiting for your approval.</span>
        <Link to={`/ipos/${waiting[0].id}/decision`} className="btn small primary">Open <span aria-hidden>→</span></Link>
      </div>
    );
  }
  const returned = data.ipos.find((i) => i.approval_state === "returned");
  if (returned) return (
    <div className="needs bad">
      <span><strong>{returned.issuer_name}</strong> was returned by the checker.</span>
      <Link to={`/ipos/${returned.id}/review`} className="btn small primary">See why <span aria-hidden>→</span></Link>
    </div>
  );
  const open = data.ipos.filter((i) => i.open_items > 0 && !["submitted", "approved"].includes(i.approval_state));
  if (open.length === 0) return <div className="needs calm">Nothing needs your review right now.</div>;
  const n = open.reduce((s, i) => s + i.open_items, 0);
  return (
    <div className="needs">
      <span><strong>{n} value{n === 1 ? "" : "s"}</strong> the checks could not settle are waiting for your review
        {open.length === 1 ? <> on <strong>{open[0].issuer_name}</strong></> : ` across ${open.length} IPOs`}.</span>
      <Link to={`/ipos/${open[0].id}/review`} className="btn small primary">Review now <span aria-hidden>→</span></Link>
    </div>
  );
}

function StartIpo() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: (issuer_name: string) => api.post<Ipo>("/api/ipos", { issuer_name }),
    onSuccess: (ipo) => {
      qc.invalidateQueries({ queryKey: ["dashboard"] });
      navigate(`/ipos/${ipo.id}/documents`);
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    if (name.trim().length >= 2) create.mutate(name.trim());
  }
  if (!open) return <button className="btn" onClick={() => setOpen(true)}>+ Start an IPO step by step</button>;
  return (
    <form className="start-form" onSubmit={submit}>
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Issuer name, as on the RHP cover"
        maxLength={300} autoFocus aria-label="Issuer name" />
      <button className="btn primary" disabled={create.isPending || name.trim().length < 2}>Start</button>
      <button type="button" className="btn" onClick={() => setOpen(false)}>Cancel</button>
      {create.error && <p className="error">{(create.error as ApiError).message}</p>}
    </form>
  );
}

function Skeleton() {
  return (
    <main className="page home" aria-busy>
      <div className="sk" style={{ width: 280, height: 30 }} />
      <div className="tiles">{[0, 1, 2, 3].map((k) => <div key={k} className="sk" style={{ height: 104 }} />)}</div>
      <div className="sk" style={{ height: 210 }} />
    </main>
  );
}

export function Home() {
  const me = useUser();
  const root = useReveal<HTMLElement>();
  const { data, isLoading, error } = useQuery({
    queryKey: ["dashboard"], queryFn: () => api.get<Dashboard>("/api/dashboard"), refetchInterval: 20_000,
  });
  if (isLoading) return <Skeleton />;
  if (error || !data) return <main className="page"><p className="error">{(error as Error)?.message ?? "Could not load"}</p></main>;
  const t = data.totals;
  const settled = t.values ? Math.round((100 * t.green) / t.values) : 0;

  return (
    <main className="page home" ref={root}>
      <div className="home-hero">
      <div className="home-head" data-reveal>
        <div className="stack" style={{ gap: 4 }}>
          <h1>{greeting()}, {me.name}</h1>
          <p className="muted">{me.role === "maker"
            ? "You prepare IPOs: upload the offer documents, review what the checks could not settle, and submit for approval."
            : me.role === "checker"
              ? "You approve IPOs: open one a maker has submitted, see what was reviewed, and approve or return it."
              : "You can see every IPO and the full audit log."}</p>
        </div>
        <span className="spacer" />
        {me.role === "maker" && (
          <div className="rowflex home-start">
            <Link to="/quick" className="btn primary">Quick check: upload and get results</Link>
            <StartIpo />
          </div>
        )}
      </div>

      <div data-reveal style={{ "--d": "60ms" } as React.CSSProperties}><NeedsYou data={data} me={me} /></div>
      </div>

      <div className="tiles">
        {[
          { label: "Pages read", value: t.pages, sub: `${t.documents} document${t.documents === 1 ? "" : "s"} across ${t.ipos} IPO${t.ipos === 1 ? "" : "s"}` },
          { label: "Values extracted", value: t.values, sub: "each tied to a page and line" },
          { label: "Verified by the checks", value: settled, suffix: "%", sub: `${t.green.toLocaleString("en-IN")} values needed no person`, meter: settled },
          { label: "Waiting for a person", value: t.open_items, sub: `${t.reviewed} already reviewed · ${t.approved} IPO${t.approved === 1 ? "" : "s"} approved` },
        ].map((tile, k) => (
          <div key={tile.label} className="tile card" data-reveal style={{ "--d": `${100 + k * 70}ms` } as React.CSSProperties}>
            <span className="small muted">{tile.label}</span>
            <span className="tile-n"><CountUp value={tile.value} suffix={tile.suffix} /></span>
            {tile.meter !== undefined && <span className="meter"><span style={{ width: `${tile.meter}%` }} /></span>}
            <span className="small muted">{tile.sub}</span>
          </div>
        ))}
      </div>

      <div className="home-grid">
        <section className="stack" style={{ gap: 14 }}>
          <h2 className="h-sec" data-reveal>IPOs</h2>
          {data.ipos.length === 0 && (
            <div className="card empty" data-reveal>
              <h3>No IPOs yet</h3>
              <p className="muted">{me.role === "maker"
                ? "Start one, upload its RHP and price band advertisement, and CapCheck will read them and tie every figure to its page."
                : "A maker starts an IPO and uploads its documents; it appears here for you to check."}</p>
              <ol className="empty-steps">
                <li><span className="dot">1</span>Upload the RHP</li>
                <li><span className="dot">2</span>Review what the checks could not settle</li>
                <li><span className="dot">3</span>Submit for a checker to approve</li>
              </ol>
            </div>
          )}
          {data.ipos.map((ipo, k) => <IpoCard key={ipo.id} ipo={ipo} me={me} delay={k * 90} />)}
        </section>

        <aside className="stack" style={{ gap: 16 }}>
          <div className="card stack" data-reveal style={{ "--d": "120ms" } as React.CSSProperties}>
            <div className="rowflex"><h3>Recent activity</h3><span className="spacer" /><span className="live"><i />live</span></div>
            {data.activity.length === 0 ? <p className="small muted">Nothing yet.</p> : (
              <ul className="acts">{group(data.activity).slice(0, 7).map((a, k) => <ActivityItem key={`${a.ts}-${k}`} a={a} />)}</ul>
            )}
          </div>
          <div className="card stack trust" data-reveal style={{ "--d": "200ms" } as React.CSSProperties}>
            <h3>Controls</h3>
            <div className="trust-row">
              <span className={`chip ${data.audit_ok ? "ok" : "bad"}`}>{data.audit_ok ? "✓ Intact" : "✕ Broken"}</span>
              <span className="small">Audit log: <span className="num">{data.audit_checked.toLocaleString("en-IN")}</span> events,
                hash chain verified just now</span>
            </div>
            <div className="trust-row">
              <span className="chip">{data.rules_approved} in use</span>
              <span className="small">Learned row names{data.rules_proposed > 0 && <> · <strong>{data.rules_proposed}</strong> waiting for a checker</>}.{" "}
                <Link to="/learning">Learning</Link></span>
            </div>
            <div className="trust-row">
              <span className="chip">Maker ≠ checker</span>
              <span className="small">The person who prepared an IPO cannot approve it.</span>
            </div>
          </div>
        </aside>
      </div>
    </main>
  );
}
