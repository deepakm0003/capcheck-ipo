import { PeerChart, PerformanceChart } from "../components/NoteCharts";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api, ApiError, download } from "../api";
import { PdfViewer } from "../components/PdfViewer";
import { shortTime } from "../format";
import type { ICNote, NoteRef, NoteTable, Para, Part, RefKind } from "../types";
import "./note.css";

const KIND_WORD: Record<RefKind, string> = { FACT: "Fact", CALC: "Calculation", INPUT: "Analyst input", "AI TEXT": "AI text" };
const KIND_CLASS: Record<RefKind, string> = { FACT: "fact", CALC: "calc", INPUT: "input", "AI TEXT": "ai" };

function Labels({ labels, tone }: { labels: RefKind[]; tone?: string }) {
  return (
    <span className={`labels ${tone ?? ""}`}>
      {tone === "flag" && <span className="lab flag">! Point</span>}
      {tone === "ok" && <span className="lab okp">✓ Met</span>}
      {labels.length ? labels.map((l) => <span key={l} className={`lab ${KIND_CLASS[l]}`}>{l}</span>)
        : !tone || tone === "plain" ? <span className="lab text">TEXT</span> : null}
    </span>
  );
}

function RefButton({ r, table, selected, onPick }: {
  r: NoteRef; table?: boolean; selected: boolean; onPick: (id: string) => void;
}) {
  const words = r.unit === "text" || r.unit === "date" || r.kind === "AI TEXT";
  return (
    <button className={`ref ${KIND_CLASS[r.kind]}${selected ? " selected" : ""} ${words ? "icn-words" : "num"}`}
      onClick={() => onPick(r.id)} title={`${KIND_WORD[r.kind]}: ${r.label}. Click to see where it came from.`}>
      {table ? r.display : r.text}
    </button>
  );
}

function Parts({ parts, note, table, sel, onPick }: {
  parts: Part[]; note: ICNote; table?: boolean; sel: string | null; onPick: (id: string) => void;
}) {
  return (
    <>
      {parts.map((p, i) => p.ref
        ? <RefButton key={i} r={note.refs[p.ref]} table={table} selected={sel === p.ref} onPick={onPick} />
        : <span key={i}>{p.text}</span>)}
    </>
  );
}

/** Tables of two label-and-value pairs side by side, shown without a heading row (capcheck/note/figures.py). */
const PAIRS = new Set(["Key figure", "Director"]);

function Block({ block, note, sel, onPick, signoff }: {
  block: Para | NoteTable; note: ICNote; sel: string | null; onPick: (id: string) => void; signoff?: boolean;
}) {
  if (block.kind === "para") {
    return (
      <>
        {block.heading && <h3 className="icn-heading">{block.heading}</h3>}
        <div className={`para ${block.tone}`}>
          <Labels labels={block.labels} tone={block.tone} />
          <p><Parts parts={block.parts} note={note} sel={sel} onPick={onPick} /></p>
        </div>
      </>
    );
  }
  const pairs = PAIRS.has(block.columns[0]);
  const bare = pairs || block.columns[0] === "Policy check"; // no heading names the unit, so the figure carries it
  return (
    <div className={`note-table${signoff ? " signoff" : ""}${block.columns.length > 5 ? " wide" : ""}${
      block.columns.every((c) => c === "") ? " icn-plain" : pairs ? " icn-pairs" : ""}`}>
      <table className="data">
        <thead><tr>{block.columns.map((c, i) => <th key={i} className={i > 0 ? "r" : ""}>{c}</th>)}</tr></thead>
        <tbody>
          {block.rows.map((row) => (
            <tr key={row.label}>
              <td>{row.label}</td>
              {row.cells.map((c, i) => (
                <td key={i} className={c?.ref
                  ? (note.refs[c.ref].unit === "text" || note.refs[c.ref].unit === "date" ? "icn-left" : "r")
                  : "icn-left small"}>
                  {c ? <Parts parts={[c]} note={note} table={!bare} sel={sel} onPick={onPick} /> : ""}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {block.caption && <p className="small muted caption">{block.caption}</p>}
    </div>
  );
}

/** The short note: plain sentences and tables. A number opens its source when clicked; nothing else shows. */
function CleanPara({ block, note, sel, onPick }: { block: Para; note: ICNote; sel: string | null; onPick: (id: string) => void }) {
  return (
    <p className={`cn-para${block.bullet ? " bullet" : ""}`}>
      {block.heading && <strong className={block.tone}>{block.heading}{block.parts.length > 0 && ". "}</strong>}
      <Parts parts={block.parts} note={note} sel={sel} onPick={onPick} />
    </p>
  );
}

function CleanSections({ note, sel, onPick }: { note: ICNote; sel: string | null; onPick: (id: string) => void }) {
  const by = Object.fromEntries(note.sections.map((s) => [s.id, s]));
  const side = (id: string, title: string) => (
    <div className={`cn-side ${id}`}>
      <h3>{title}</h3>
      {(by[id]?.blocks ?? []).map((b, i) => b.kind === "para" && <CleanPara key={i} block={b} note={note} sel={sel} onPick={onPick} />)}
      {!by[id] && <p className="muted">None found.</p>}
    </div>
  );
  return (
    <>
      {mainSections(note).map((s, n) => (
        <section key={s.id} id={`sec-${s.id}`} className={`note-section sec-${s.id}`}>
          <h2>{n + 1}. {s.title}</h2>
          {s.id === "financials" && <PerformanceChart note={note} onPick={onPick} />}
          {s.blocks.map((b, i) => b.kind === "para"
            ? <CleanPara key={i} block={b} note={note} sel={sel} onPick={onPick} />
            : <Block key={i} block={b} note={note} sel={sel} onPick={onPick} signoff={s.id === "decision"} />)}
          {s.id === "valuation" && <PeerChart note={note} onPick={onPick} />}
          {s.id === "summary" && <>
            <div className="cn-sides">{side("strengths", "Strengths")}{side("flags", "Red flags")}</div>
            {by.neutral && <h3 className="icn-heading">Also worth noting</h3>}
            {(by.neutral?.blocks ?? []).map((b, i) => b.kind === "para"
              && <CleanPara key={i} block={b} note={note} sel={sel} onPick={onPick} />)}
          </>}
        </section>
      ))}
    </>
  );
}

const mainSections = (note: ICNote) => note.sections.filter((s) => !["strengths", "flags", "neutral"].includes(s.id));

function Inspector({ note, trail, setTrail }: { note: ICNote; trail: string[]; setTrail: (t: string[]) => void }) {
  const id = trail[trail.length - 1];
  const r = id ? note.refs[id] : null;
  const [page, setPage] = useState<number | null>(null);
  useEffect(() => setPage(r?.source?.page ?? null), [r?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!r) {
    return (
      <aside className="inspector empty">
        <div className="insp-intro">
          <span className="insp-icon" aria-hidden>←</span>
          <h3>Every number has a source</h3>
          <p className="muted">Click any number in the note to see where it came from.</p>
        </div>
        <ul className="legend">
          <li><span className="lg-n num">{note.stats.facts}</span><span className="ref fact">Facts</span>
            <span>read from a document. Opens the page with the figure boxed.</span></li>
          <li><span className="lg-n num">{note.stats.calcs}</span><span className="ref calc">Calculations</span>
            <span>done in code with exact decimals. Shows the formula and every input.</span></li>
          <li><span className="lg-n num">{note.stats.inputs}</span><span className="ref input">Analyst inputs</span>
            <span>not in the documents. Shows who entered them and when.</span></li>
          <li><span className="lg-n num">{note.stats.ai_texts}</span><span className="ref ai">AI text</span>
            <span>prose a model wrote over cited RHP passages, with no figures. Shows the passages and pages it
              summarises; marked for review until a person confirms it.</span></li>
        </ul>
        <p className="small muted insp-foot">The wording of the note contains no figures of its own; a test checks this
          on every build. Facts come from {note.stats.pages_cited} cited pages.</p>
      </aside>
    );
  }
  const go = (ref: string) => setTrail([...trail, ref]);
  return (
    <aside className="inspector">
      <div className="insp-head">
        <div className="crumbs small">
          {trail.map((t, i) => (
            <button key={i} className={`crumb${i === trail.length - 1 ? " here" : ""}`}
              onClick={() => setTrail(trail.slice(0, i + 1))}>{note.refs[t].label}</button>
          ))}
          <button className="crumb close" onClick={() => setTrail([])} aria-label="Close">✕</button>
        </div>
        <div className="rowflex" style={{ alignItems: "baseline", flexWrap: "wrap" }}>
          <span className={`kind ${KIND_CLASS[r.kind]}`}>{KIND_WORD[r.kind]}</span>
          <h3>{r.label}</h3>
          <span className={`insp-value ${r.unit === "text" || r.kind === "AI TEXT" ? "icn-words" : "num"}`}>{r.text}</span>
        </div>
        {r.kind === "FACT" && r.source && (
          <p className="small">
            <span className="chip hl num">{r.source.file_name} · p. {r.source.page}</span>{" "}
            <span className="muted">“…{r.source.quote.trim()}…”</span>
            <br />
            <span className="muted">
              {r.confirmed_by ? `Confirmed by ${r.confirmed_by}` : "Verified by the automatic checks"} · version {r.version}
            </span>
          </p>
        )}
        {r.kind === "CALC" && (
          <div className="calc-box small">
            <div><span className="muted">Formula</span> <span className="formula">{r.formula}</span></div>
            {r.exception && <div className="error">Not calculated: {r.exception}</div>}
            {r.inputs.length > 0 && (
              <ul className="inputs">
                {r.inputs.map((i, k) => (
                  <li key={k}>
                    {i.ref
                      ? <button className={`ref ${KIND_CLASS[note.refs[i.ref].kind]} num`} onClick={() => go(i.ref!)}>
                          {i.text}</button>
                      : <span className="num">{i.text}</span>}
                    <span className="muted"> {i.name}</span>
                  </li>
                ))}
              </ul>
            )}
            <div className="muted">Calculated by the CapCheck engine with exact decimals; no AI involved.</div>
          </div>
        )}
        {r.kind === "INPUT" && (
          <p className="small muted">Entered by {r.entered_by} (inputs version {r.version}). {r.formula}.</p>
        )}
        {r.kind === "AI TEXT" && (
          <div className="calc-box small icn-ai">
            <div><span className="muted">{r.formula}</span></div>
            <div className="muted">
              {r.confirmed_by ? `Confirmed by ${r.confirmed_by}` : "Awaiting a person's review"} · version {r.version}.
              A guard refused any reply carrying a figure or a word of advice.
            </div>
            {r.inputs.length > 0 && (
              <ul className="inputs">
                {r.inputs.map((i, k) => (
                  <li key={k}>
                    <span className="muted">{i.name}</span>{" "}
                    {i.ref
                      ? <button className="ref fact icn-words" onClick={() => go(i.ref!)}>{i.text}</button>
                      : <span>{i.text}</span>}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
      {(r.kind === "FACT" || r.kind === "AI TEXT") && r.source && page !== null && (
        <PdfViewer documentId={r.source.document_id} fileName={r.source.file_name} page={page}
          bbox={page === r.source.page ? r.source.bbox : null} onPage={setPage} />
      )}
    </aside>
  );
}

export function Note({ ipoId }: { ipoId: string }) {
  const [view, setView] = useState<"committee" | "evidence">("committee");
  const short = view === "committee";
  const { data: note, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["note", ipoId, view], queryFn: () => api.get<ICNote>(`/api/ipos/${ipoId}/note${short ? "/committee" : ""}`),
  });
  const [trail, setTrail] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [dlError, setDlError] = useState<string | null>(null);

  async function get(kind: "committee-note.docx" | "note.docx" | "working.xlsx") {
    setBusy(kind);
    setDlError(null);
    try {
      await download(`/api/ipos/${ipoId}/exports/${kind}`);
    } catch (e) {
      setDlError(e instanceof ApiError ? e.message : "Download failed");
    } finally {
      setBusy(null);
    }
  }

  if (isLoading) return <main className="page muted">Building the note…</main>;
  if (error || !note) return <main className="page error">{(error as Error)?.message}</main>;
  const sel = trail[trail.length - 1] ?? null;
  const pick = (id: string) => setTrail([id]);
  const jump = (id: string) => document.getElementById(`sec-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" });

  return (
    <div className="note-screen">
      <div className="note-bar">
        <div className="seg view-seg" role="tablist" aria-label="Which document">
          <button role="tab" aria-selected={short} className={short ? "on" : ""}
            onClick={() => { setTrail([]); setView("committee"); }}>Committee note</button>
          <button role="tab" aria-selected={!short} className={short ? "" : "on"}
            onClick={() => { setTrail([]); setView("evidence"); }}
            title="Every source, check, input and approval behind the note">Evidence file</button>
        </div>
        <nav className="toc" aria-label="Sections">
          {mainSections(note).map((s, i) => (
            <button key={s.id} className="toc-item" onClick={() => jump(s.id)}><span className="num">{i + 1}</span>{s.title}</button>
          ))}
        </nav>
        <button className="btn small ghost" onClick={() => refetch()} disabled={isFetching} title="Build the note again from the current values">
          ↻ {isFetching ? "Rebuilding…" : "Rebuild"}</button>
        <button className="btn small dl" disabled={!!busy} onClick={() => get("working.xlsx")}>
          <span className="ftag xlsx">XLSX</span>{busy === "working.xlsx" ? "Preparing…" : "Excel working"}</button>
        <button className="btn small primary dl" disabled={!!busy} onClick={() => get(short ? "committee-note.docx" : "note.docx")}>
          <span className="ftag docx">DOCX</span>{busy?.endsWith("docx") ? "Preparing…" : short ? "Committee note" : "Evidence file"}</button>
        {dlError && <span className="error">{dlError}</span>}
      </div>
      <div className={`note-grid${short && !sel ? " alone" : ""}`}>
        <div className="note-scroll">
          {short ? <article className="paper clean">
            <header className="paper-head">
              <p className="cn-kicker">Investment committee note{note.approval_state === "approved" ? "" : " · Draft"}</p>
              <h1>{note.issuer}</h1>
              <p className="muted">Initial public offer</p>
            </header>
            <CleanSections note={note} sel={sel} onPick={pick} />
          </article> : <article className="paper">
            <div className="letterhead">
              <span className="lh-mark">Cap<b>Check</b></span>
              <span>Evidence file · IPO</span>
            </div>
            <header className="paper-head">
              <h1>{note.issuer}</h1>
              <dl className="meta small">
                <div><dt>Status</dt><dd><span className={note.approval_state === "approved" ? "chip ok" : "chip warn"}>
                  {note.approval_state === "approved" ? "✓ " : "! "}{note.approval_label}</span></dd></div>
                <div><dt>Generated</dt><dd>{shortTime(note.generated_at)}, for {note.generated_by}</dd></div>
                <div><dt>Snapshot</dt><dd className="num" title={note.snapshot_sha256}>{note.snapshot_sha256.slice(0, 12)}</dd></div>
                <div><dt>Policy</dt><dd>{note.policy_version}</dd></div>
              </dl>
            </header>
            {note.sections.map((s, i) => (
              <section key={s.id} id={`sec-${s.id}`} className={`note-section sec-${s.id}`}>
                <h2><span className="sec-n num">{i + 1}</span>{s.title}</h2>
                {s.blocks.map((b, i) => <Block key={i} block={b} note={note} sel={sel} onPick={pick}
                  signoff={s.id === "decision"} />)}
              </section>
            ))}
            {note.open_items.length > 0 && (
              <section className="note-section">
                <h2><span className="sec-n">!</span>Open items</h2>
                <ul className="open-items">{note.open_items.map((o) => <li key={o}>{o}</li>)}</ul>
              </section>
            )}
            <section className="note-section">
              <h2><span className="sec-n">§</span>Source documents</h2>
              <table className="data small">
                <tbody>
                  {note.documents.map((d) => (
                    <tr key={d.id}><td>{d.file_name}</td><td className="r num">{d.page_count} pages</td>
                      <td className="num muted" title={d.sha256}>{d.sha256.slice(0, 12)}…</td></tr>
                  ))}
                </tbody>
              </table>
            </section>
            <p className="small muted disclaimer">Decision support for the investment committee; not investment advice.
              Policy {note.policy_version}.</p>
          </article>}
        </div>
        {(!short || sel) && <Inspector note={note} trail={trail} setTrail={setTrail} />}
      </div>
    </div>
  );
}
