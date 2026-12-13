import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api, ApiError, download } from "../api";
import { PdfViewer } from "../components/PdfViewer";
import { shortTime } from "../format";
import type { ICNote, NoteRef, NoteTable, Para, Part, RefKind } from "../types";
import "./note.css";

const KIND_WORD: Record<RefKind, string> = { FACT: "Fact", CALC: "Calculation", INPUT: "Analyst input" };

function Labels({ labels, tone }: { labels: RefKind[]; tone?: string }) {
  return (
    <span className={`labels ${tone ?? ""}`}>
      {tone === "flag" && <span className="flag-word">! Note </span>}
      {tone === "ok" && <span className="ok-word">✓ </span>}
      {labels.length ? labels.join(" · ") : "TEXT"}
    </span>
  );
}

function RefButton({ r, table, selected, onPick }: {
  r: NoteRef; table?: boolean; selected: boolean; onPick: (id: string) => void;
}) {
  return (
    <button className={`ref ${r.kind.toLowerCase()}${selected ? " selected" : ""} num`} onClick={() => onPick(r.id)}
      title={`${KIND_WORD[r.kind]}: ${r.label}. Click to see where it came from.`}>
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

function Block({ block, note, sel, onPick, signoff }: {
  block: Para | NoteTable; note: ICNote; sel: string | null; onPick: (id: string) => void; signoff?: boolean;
}) {
  if (block.kind === "para") {
    return (
      <div className={`para ${block.tone}`}>
        <Labels labels={block.labels} tone={block.tone} />
        <p><Parts parts={block.parts} note={note} sel={sel} onPick={onPick} /></p>
      </div>
    );
  }
  return (
    <div className={`note-table${signoff ? " signoff" : ""}`}>
      <table className="data">
        <thead><tr>{block.columns.map((c, i) => <th key={i} className={i > 0 ? "r" : ""}>{c}</th>)}</tr></thead>
        <tbody>
          {block.rows.map((row) => (
            <tr key={row.label}>
              <td>{row.label}</td>
              {row.cells.map((c, i) => (
                <td key={i} className={c?.ref ? "r" : "r muted small"}>
                  {c ? <Parts parts={[c]} note={note} table sel={sel} onPick={onPick} /> : ""}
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

function Inspector({ note, trail, setTrail }: { note: ICNote; trail: string[]; setTrail: (t: string[]) => void }) {
  const id = trail[trail.length - 1];
  const r = id ? note.refs[id] : null;
  const [page, setPage] = useState<number | null>(null);
  useEffect(() => setPage(r?.source?.page ?? null), [r?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!r) {
    return (
      <aside className="inspector empty">
        <h3>Every number has a source</h3>
        <p className="muted">Click any number in the note.</p>
        <ul className="legend">
          <li><span className="ref fact">Fact</span> read from a document: opens the page, with the figure boxed.</li>
          <li><span className="ref calc">Calculation</span> done in code: shows the formula and every input.</li>
          <li><span className="ref input">Analyst input</span> not in the documents: shows who entered it.</li>
        </ul>
        <p className="small muted">The wording of the note contains no figures of its own; a test checks this on
          every build.</p>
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
          <span className={`kind ${r.kind.toLowerCase()}`}>{KIND_WORD[r.kind]}</span>
          <h3>{r.label}</h3>
          <span className="insp-value num">{r.text}</span>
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
                      ? <button className={`ref ${note.refs[i.ref].kind.toLowerCase()} num`} onClick={() => go(i.ref!)}>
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
      </div>
      {r.kind === "FACT" && r.source && page !== null && (
        <PdfViewer documentId={r.source.document_id} fileName={r.source.file_name} page={page}
          bbox={page === r.source.page ? r.source.bbox : null} onPage={setPage} />
      )}
    </aside>
  );
}

export function Note({ ipoId }: { ipoId: string }) {
  const { data: note, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["note", ipoId], queryFn: () => api.get<ICNote>(`/api/ipos/${ipoId}/note`),
  });
  const [trail, setTrail] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [dlError, setDlError] = useState<string | null>(null);

  async function get(kind: "note.docx" | "working.xlsx") {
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

  return (
    <div className="note-screen">
      <div className="note-bar">
        <span className="small">
          <strong className="num">{note.stats.facts}</strong> facts from <strong className="num">{note.stats.pages_cited}</strong> cited
          pages · <strong className="num">{note.stats.calcs}</strong> calculations · <strong className="num">{note.stats.inputs}</strong> analyst inputs
        </span>
        <span className="spacer" />
        <button className="btn small" onClick={() => refetch()} disabled={isFetching}>
          {isFetching ? "Rebuilding…" : "Rebuild"}</button>
        <button className="btn small" disabled={!!busy} onClick={() => get("working.xlsx")}>
          {busy === "working.xlsx" ? "Preparing…" : "Excel working"}</button>
        <button className="btn small primary" disabled={!!busy} onClick={() => get("note.docx")}>
          {busy === "note.docx" ? "Preparing…" : "Download Word note"}</button>
        {dlError && <span className="error">{dlError}</span>}
      </div>
      <div className="note-grid">
        <div className="note-scroll">
          <article className="paper">
            <header className="paper-head">
              <div className="small muted">Investment committee note · IPO</div>
              <h1>{note.issuer}</h1>
              <div className="rowflex small" style={{ flexWrap: "wrap", gap: 8 }}>
                <span className={note.approval_state === "approved" ? "chip ok" : "chip warn"}>{note.approval_label}</span>
                <span className="muted">Generated {shortTime(note.generated_at)} for {note.generated_by}</span>
                <span className="muted num" title={note.snapshot_sha256}>snapshot {note.snapshot_sha256.slice(0, 12)}</span>
              </div>
            </header>
            {note.sections.map((s) => (
              <section key={s.id} className="note-section">
                <h2>{s.title}</h2>
                {s.blocks.map((b, i) => <Block key={i} block={b} note={note} sel={sel} onPick={pick}
                  signoff={s.id === "decision"} />)}
              </section>
            ))}
            {note.open_items.length > 0 && (
              <section className="note-section">
                <h2>Open items</h2>
                <ul className="open-items">{note.open_items.map((o) => <li key={o}>{o}</li>)}</ul>
              </section>
            )}
            <section className="note-section">
              <h2>Source documents</h2>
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
          </article>
        </div>
        <Inspector note={note} trail={trail} setTrail={setTrail} />
      </div>
    </div>
  );
}
