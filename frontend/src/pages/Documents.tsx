import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type DragEvent, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError, download } from "../api";
import { useUser } from "../auth";
import { DOC_TYPES, EXTRACTABLE } from "../fields";
import type { AiMode, Classification, Doc, InputsOut, Job, LimitsBook, Results, RunOut } from "../types";
import "./documents.css";

// One step: drop every file and paste every link, CapCheck tells the documents apart, reads them
// in order, and the results appear below with what a person still has to confirm.

const CONFIDENTIALITY: [string, string][] = [
  ["public", "Public: filed with SEBI or published"],
  ["internal", "Internal: bank-only, stays on the local model"],
  ["confidential", "Confidential: never leaves the bank's network"],
];

const typeLabel = (t: string) => DOC_TYPES.find(([v]) => v === t)?.[1] ?? t;

type Item = {
  key: string; name: string;
  state: "checking" | "choose" | "uploading" | "done" | "manual" | "error";
  file?: File; url?: string; docType?: string; reason?: string; message?: string; doc?: Doc;
};

const STATUS_CHIP: Record<string, [string, string]> = {
  pass: ["chip ok", "✓ Pass"], fail: ["chip bad", "✕ Fail"], conditional: ["chip warn", "! Conditional"],
  manual_review: ["chip warn", "! Needs a person"], not_applicable: ["chip", "Not applicable"],
};

function headline(conclusion: string) {
  if (conclusion.startsWith("blocked:")) return `Policy check on hold: ${conclusion.slice(8).trim()}`;
  if (conclusion === "all checks passed") return "Policy: all checks passed";
  return `Policy: ${conclusion}`;
}

function when(iso: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function JobChip({ job }: { job: Job | undefined }) {
  if (!job) return <span className="small muted">not read yet</span>;
  if (job.status === "failed") return <span className="chip bad" title={job.error ?? ""}>✕ Could not read</span>;
  if (job.status !== "done") return <span className="chip warn">Reading…</span>;
  const s = (job.summary ?? {}) as Record<string, unknown>;
  const ocrPages = Array.isArray(s.pages_read_by_ocr) ? s.pages_read_by_ocr.length : 0;
  const unread = Array.isArray(s.pages_needing_ocr) ? s.pages_needing_ocr.length : 0;
  const sectionWarnings = Array.isArray(s.section_warnings) ? (s.section_warnings as string[]) : [];
  return (
    <span className="rowflex small" style={{ gap: 6, flexWrap: "wrap" }}>
      <span className="chip ok">✓ {String(s.GREEN ?? 0)} verified</span>
      {Number(s.AMBER) > 0 && <span className="chip warn">! {String(s.AMBER)} to review</span>}
      {Number(s.RED) > 0 && <span className="chip bad">✕ {String(s.RED)} unresolved</span>}
      {ocrPages > 0 && (
        <span className="chip" title={`Scanned pages read on this machine by ${String(s.ocr_engine ?? "local OCR")}; a value read this way waits for a text-layer document to agree`}>
          OCR {ocrPages} {ocrPages === 1 ? "page" : "pages"}
        </span>
      )}
      {unread > 0 && (
        <span className="chip warn" title="Scanned pages with no text layer were not read: OCR is off or Tesseract is not installed (CONTEXT.md section 5)">
          ! {unread} scanned {unread === 1 ? "page" : "pages"} unread
        </span>
      )}
      {sectionWarnings.map((w) => (
        <span key={w} className="chip bad" title={w}>✕ Contents page not read: chapter values missing</span>
      ))}
    </span>
  );
}

/** What happens to an uploaded file, as this server is set up: the virus scan only when ClamAV is configured. */
export function UploadSafety() {
  const { data } = useQuery({ queryKey: ["ai-mode"], queryFn: () => api.get<AiMode>("/api/ai-mode") });
  if (!data) return null;
  return data.virus_scan
    ? <>Every file is virus-scanned (ClamAV) and stripped of scripts, actions and links before anyone opens it.</>
    : <>Every file is stripped of scripts, actions and links before anyone opens it. Virus scanning is off on this
      server (no ClamAV configured), and each upload records that.</>;
}

/** How big a file may be and how long a person will wait, said before they press the button. */
export function UploadTime() {
  const { data } = useQuery({ queryKey: ["ai-mode"], queryFn: () => api.get<AiMode>("/api/ai-mode") });
  return (
    <p className="small up-time" role="note">
      <strong>This takes a few minutes.</strong> A full prospectus of about 550 pages usually needs 2 to 3 minutes: up to
      a minute for the virus scan, then 1 to 2 minutes to read. Longer files and scanned pages take more.
      {data && <> PDFs up to {data.max_upload_mb} MB and {data.max_pdf_pages.toLocaleString("en-IN")} pages.</>}
    </p>
  );
}

/** Drop zone and link box. Each PDF is typed from its own text before it is stored; an unsure
 * guess waits for the person. A limits book (JSON) goes into the analyst inputs. */
function Intake({ ipoId }: { ipoId: string }) {
  const qc = useQueryClient();
  const [items, setItems] = useState<Item[]>([]);
  const [over, setOver] = useState(false);
  const [links, setLinks] = useState("");
  const [conf, setConf] = useState("public");
  const picker = useRef<HTMLInputElement>(null);
  const set = (key: string, patch: Partial<Item>) => setItems((xs) => xs.map((x) => (x.key === key ? { ...x, ...patch } : x)));
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["results", ipoId] });
    qc.invalidateQueries({ queryKey: ["docs", ipoId] });
    qc.invalidateQueries({ queryKey: ["dashboard"] });
  };

  async function store(key: string, file: File, docType: string, url?: string) {
    set(key, { state: "uploading", docType });
    const form = new FormData();
    form.set("file", file);
    form.set("doc_type", docType);
    form.set("confidentiality", conf);
    if (url) form.set("source_url", url);
    try {
      const doc = await api.upload<Doc>(`/api/ipos/${ipoId}/documents`, form);
      set(key, { state: "done", doc, docType: doc.doc_type });
      refresh();
    } catch (e) {
      const err = e as ApiError;
      set(key, { state: "error", message: err.status === 409 ? "already uploaded" : err.message });
    }
  }

  async function addPdf(key: string, file: File, url?: string) {
    set(key, { state: "checking", file, url });
    const form = new FormData();
    form.set("file", file);
    try {
      const c = await api.upload<Classification>(`/api/ipos/${ipoId}/documents/classify`, form);
      if (c.sure) await store(key, file, c.doc_type, url);
      else set(key, { state: "choose", docType: c.doc_type, reason: c.reason });
    } catch (e) {
      set(key, { state: "error", message: (e as ApiError).message });
    }
  }

  async function addBook(key: string, file: File) {
    try {
      const book = JSON.parse(await file.text()) as LimitsBook;
      if (!book || !Array.isArray(book.lines)) throw new Error("the file has no \"lines\" list");
      const current = await api.get<InputsOut>(`/api/ipos/${ipoId}/inputs`);
      await api.put(`/api/ipos/${ipoId}/inputs`, { values: { ...current.values, limits_book: book },
        reason: "Limits book loaded with the documents" });
      set(key, { state: "done", message: `Limits book loaded${book.as_of ? ` (as of ${book.as_of})` : ""}` });
      qc.invalidateQueries({ queryKey: ["inputs", ipoId] });
      refresh();
    } catch (e) {
      set(key, { state: "error", message: `Could not read the limits book: ${(e as Error).message}` });
    }
  }

  function addFiles(files: FileList | null | undefined) {
    if (!files?.length) return;
    const added: Item[] = [...files].map((f, i) => ({ key: `${Date.now()}-${i}-${f.name}`, name: f.name, state: "checking", file: f }));
    setItems((xs) => [...added, ...xs]);
    for (const it of added) {
      const f = it.file!;
      if (/\.json$/i.test(f.name) || f.type === "application/json") addBook(it.key, f);
      else addPdf(it.key, f);
    }
  }

  async function fetchLinks() {
    const urls = links.split(/\s+/).map((u) => u.trim()).filter(Boolean);
    setLinks("");
    const added: Item[] = urls.map((u, i) => ({ key: `${Date.now()}-l${i}`, name: u, url: u, state: "uploading" }));
    setItems((xs) => [...added, ...xs]);
    for (const it of added) {
      try {
        const doc = await api.post<Doc>(`/api/ipos/${ipoId}/documents/from-link`, { url: it.url, confidentiality: conf });
        set(it.key, { state: "done", doc, docType: doc.doc_type, name: doc.file_name });
        refresh();
      } catch (e) {
        const err = e as ApiError;
        const manual = !!(err.detail && typeof err.detail === "object" && (err.detail as { manual?: boolean }).manual);
        set(it.key, { state: manual ? "manual" : "error", message: err.status === 409 ? "already uploaded" : err.message });
      }
    }
  }

  function drop(e: DragEvent) {
    e.preventDefault();
    setOver(false);
    addFiles(e.dataTransfer.files);
  }

  return (
    <section className="card upload">
      <h3>Upload everything</h3>
      <label className={`drop${over ? " over" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
        <input ref={picker} type="file" multiple accept="application/pdf,.pdf,application/json,.json" className="drop-input"
          onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
        <span className="drop-icon" aria-hidden>PDF</span>
        <span><strong>Drop all the files here</strong> or click to choose them<br />
          <span className="small muted">RHP, price band ad, anchor letter, NSE sheets, and the limits book (JSON).
            CapCheck works out which is which.</span></span>
      </label>
      <div className="up-links">
        <label className="small">Links to PDFs (SEBI, BSE, the company), one per line
          <textarea rows={2} value={links} onChange={(e) => setLinks(e.target.value)}
            placeholder="https://www.sebi.gov.in/…/red-herring-prospectus.pdf" />
        </label>
        <button type="button" className="btn" disabled={!links.trim()} onClick={fetchLinks}>Download</button>
      </div>
      <label className="small up-conf">Who may see these files
        <select value={conf} onChange={(e) => setConf(e.target.value)}>
          {CONFIDENTIALITY.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </label>
      {items.length > 0 && (
        <ul className="up-items">
          {items.map((it) => (
            <li key={it.key} className={`up-item ${it.state}`}>
              <span className="up-name" title={it.name}>{it.name}</span>
              {it.state === "checking" && <span className="chip">Checking what it is…</span>}
              {it.state === "uploading" && <span className="chip">{it.url && !it.file ? "Downloading…" : "Uploading and scanning…"}</span>}
              {it.state === "done" && (
                <span className="small up-ok">✓ {it.doc ? typeLabel(it.doc.doc_type) : it.message}
                  {it.doc?.page_count ? <span className="muted"> · {it.doc.page_count} pages</span> : null}</span>
              )}
              {it.state === "error" && <span className="small error">✕ {it.message}</span>}
              {it.state === "choose" && it.file && (
                <span className="up-choose small">
                  <span className="muted">Not sure what this is ({it.reason}).</span>
                  <select value={it.docType} onChange={(e) => set(it.key, { docType: e.target.value })} aria-label="Document type">
                    {DOC_TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                  <button type="button" className="btn small primary" onClick={() => store(it.key, it.file!, it.docType!, it.url)}>Upload</button>
                </span>
              )}
              {it.state === "manual" && (
                <span className="up-choose small">
                  <span className="muted">{it.message}</span>
                  <a className="btn small" href={it.url} target="_blank" rel="noopener noreferrer">Open the link</a>
                  <label className="btn small primary">Upload the saved file
                    <input type="file" accept="application/pdf,.pdf" hidden
                      onChange={(e) => { const f = e.target.files?.[0]; if (f) addPdf(it.key, f, it.url); }} />
                  </label>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      <UploadTime />
      <p className="small muted"><UploadSafety /> Values are read by rules in code; the AI only checks table labels on
        public documents and never supplies a number.</p>
    </section>
  );
}

/** The results of one IPO, polled while its documents are being read. */
export function useResults(ipoId: string) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["results", ipoId],
    queryFn: async () => {
      const r = await api.get<Results>(`/api/ipos/${ipoId}/results`);
      if (r.running === 0) {
        qc.invalidateQueries({ queryKey: ["fields", ipoId] });
        qc.invalidateQueries({ queryKey: ["approval", ipoId] });
      }
      return r;
    },
    refetchInterval: (q) => ((q.state.data?.running ?? 0) > 0 ? 1500 : false),
  });
}

/** The answer and the to-do list, refreshed while documents are being read. */
export function ResultsPanel({ ipoId, r }: { ipoId: string; r: Results }) {
  const [err, setErr] = useState<string | null>(null);
  const missingRequired = r.needed.filter((n) => n.required && !n.have);
  const read = r.jobs.filter((j) => j.status === "done").length;
  const todo: { text: string; to?: string }[] = [];
  if (missingRequired.length) todo.push({ text: `Upload: ${missingRequired.map((n) => n.label).join(", ")}` });
  if (r.open_items) {
    todo.push({ text: `${r.open_items} value${r.open_items === 1 ? "" : "s"} to confirm against the page`
      + (r.open_critical ? ` (${r.open_critical} critical)` : ""), to: "review" });
  }
  if (r.conflicts) {
    todo.push({ text: `${r.conflicts} place${r.conflicts === 1 ? "" : "s"} where sources disagree`
      + (r.conflicts_suggested ? `, ${r.conflicts_suggested} with a suggested source` : ""), to: "review" });
  }
  if (r.inputs_missing.length) todo.push({ text: `Enter: ${r.inputs_missing.join(", ")}`, to: "decision" });

  async function get(kind: string) {
    setErr(null);
    try { await download(`/api/ipos/${ipoId}/exports/${kind}`); } catch (e) { setErr((e as Error).message); }
  }

  return (
    <section className="card up-results">
      <div className="up-res-head">
        <div>
          <div className="dk-label">Results</div>
          <h3>{r.running > 0 ? `Reading the documents… ${read} of ${r.jobs.length} done` : r.conclusion
            ? headline(r.conclusion) : "Upload the documents and press Read everything"}</h3>
          <p className="small muted">{r.running > 0
            ? "A full prospectus usually takes 1 to 2 minutes to read. This page updates by itself, and the reading goes on if you leave it."
            : r.approval}</p>
        </div>
        <div className="rowflex">
          <button type="button" className="btn small" disabled={!r.conclusion} onClick={() => get("working.xlsx")}>Excel working</button>
          <button type="button" className="btn small" disabled={!r.conclusion} onClick={() => get("note.docx")}>IC note (Word)</button>
        </div>
      </div>
      {err && <p className="error small">{err}</p>}
      {r.tests.length > 0 && (
        <div className="up-tests">
          {r.tests.map((t) => {
            const [cls, label] = STATUS_CHIP[t.status] ?? ["chip", t.status];
            return (
              <div key={t.rule_id} className={`up-test${t.binding ? " binding" : ""}`} title={t.reason}>
                <span className="small">{t.description}</span>
                <span className={cls}>{label}</span>
              </div>
            );
          })}
        </div>
      )}
      <div className="up-todo">
        <strong className="small">{todo.length ? "Still to do" : r.conclusion ? "Nothing left for the maker" : ""}</strong>
        {todo.length > 0 ? (
          <ol>
            {todo.map((t) => (
              <li key={t.text}>{t.to ? <Link to={`/ipos/${ipoId}/${t.to}`}>{t.text} →</Link> : t.text}</li>
            ))}
          </ol>
        ) : r.conclusion ? <p className="small muted">Every value is verified or confirmed. Submit for approval above;
          a checker who took no part signs it off.</p> : null}
      </div>
      <div className="up-counts small muted">
        <span className="chip ok">✓ {r.counts.GREEN} verified by the checks</span>
        <span className="chip warn">! {r.counts.AMBER} found in one place</span>
        <span className="chip bad">✕ {r.counts.RED} not found or disagreeing</span>
      </div>
    </section>
  );
}

export function Documents({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const qc = useQueryClient();
  const results = useResults(ipoId);
  const run = useMutation({
    mutationFn: (again: boolean) => api.post<RunOut>(`/api/ipos/${ipoId}/run`, { again }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["results", ipoId] });
      qc.invalidateQueries({ queryKey: ["jobs", ipoId] });
    },
  });
  const r = results.data;
  const jobs = new Map((r?.jobs ?? []).map((j) => [j.document_id, j]));
  const unread = (r?.documents ?? []).filter((d) => EXTRACTABLE.has(d.doc_type) && !jobs.has(d.id)).length;

  return (
    <main className="page stack docs" style={{ gap: 20 }}>
      <div className="docs-top">
        {me.role === "maker" ? <Intake ipoId={ipoId} /> : (
          <div className="card upload">
            <h3>Documents</h3>
            <p className="small muted">The maker uploads the documents. As a checker you can open each one from the
              values that cite it on the Review tab.</p>
          </div>
        )}
        <div className="card needed">
          <h3>What CapCheck needs</h3>
          {(r?.needed ?? []).map((n) => (
            <div key={n.doc_type} className={`need${n.have ? " ok" : ""}`}>
              <span className="need-dot">{n.have ? "✓" : ""}</span>
              <span><strong>{n.label}</strong>{!n.required && <span className="muted small"> · if available</span>}
                <br /><span className="small muted">{n.how}</span></span>
            </div>
          ))}
          <p className="small muted">NSE has no API and blocks automated downloads: open its issue page in your browser,
            save the files, and drop them here.</p>
        </div>
      </div>

      {me.role === "maker" && (
        <div className="up-run">
          <button type="button" className="btn primary big" disabled={run.isPending || (r?.running ?? 0) > 0 || !r?.documents.length}
            onClick={() => run.mutate(false)}>
            {(r?.running ?? 0) > 0 ? "Reading…" : unread ? `Read everything (${unread} new)` : "Read everything"}</button>
          <span className="small muted">Reads each document in order (RHP first, the exchange's sheets last), checks every
            value against the other documents, then runs the calculations, policy checks, allotment and limits.</span>
          {r && !unread && r.jobs.length > 0 && (r.running ?? 0) === 0 && (
            <button type="button" className="btn small ghost" disabled={run.isPending} onClick={() => run.mutate(true)}>Read all again</button>
          )}
        </div>
      )}
      {run.error && <p className="error">{(run.error as ApiError).message}</p>}

      {r && <ResultsPanel ipoId={ipoId} r={r} />}

      <div className="card" style={{ padding: 0 }}>
        <h3 className="docs-title">Documents <span className="muted num">{r?.documents.length ?? ""}</span></h3>
        <table className="data">
          <thead>
            <tr><th>File</th><th>Type</th><th>Who may see it</th><th className="r">Pages</th><th>Read</th></tr>
          </thead>
          <tbody>
            {r?.documents.length === 0 && <tr><td colSpan={5} className="muted">No documents yet.</td></tr>}
            {r?.documents.map((d) => (
              <tr key={d.id}>
                <td><strong>{d.file_name}</strong>
                  {d.source_url && (
                    <div className="small muted up-src">from <a href={d.source_url} target="_blank" rel="noopener noreferrer">
                      {new URL(d.source_url).hostname}</a>{d.retrieved_at && `, ${when(d.retrieved_at)}`}</div>
                  )}
                  <div className="num small muted" title={d.sha256}>SHA-256 {d.sha256.slice(0, 12)}…</div>
                </td>
                <td>{typeLabel(d.doc_type)}</td>
                <td><span className={d.confidentiality === "public" ? "chip" : "chip warn"}>{d.confidentiality}</span></td>
                <td className="r num">{d.page_count}</td>
                <td>{EXTRACTABLE.has(d.doc_type) ? <JobChip job={jobs.get(d.id)} />
                  : <span className="small muted">kept as evidence</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
