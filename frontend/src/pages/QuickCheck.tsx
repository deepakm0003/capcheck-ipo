import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type DragEvent, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { DOC_TYPES } from "../fields";
import type { Classification, Doc, InputsOut, Ipo, LimitsBook, RunOut } from "../types";
import { ResultsPanel, UploadSafety, UploadTime, useResults } from "./Documents";
import "./documents.css";
import "./quick.css";

// Quick check: drop the documents, press one button, read the results. CapCheck works out what
// each file is and which company it is before anything is stored; the IPO is created, named
// from the offer document's cover, only when the maker asks for the results.

type Item = {
  key: string; name: string; kind: "pdf" | "book" | "link";
  state: "checking" | "ready" | "error";
  file?: File; url?: string; docType?: string; sure?: boolean; reason?: string; issuer?: string | null;
  book?: LimitsBook; message?: string;
};

const CONFIDENTIALITY: [string, string][] = [
  ["public", "Public: filed with SEBI or published"],
  ["internal", "Internal: bank-only, stays on the local model"],
  ["confidential", "Confidential: never leaves the bank's network"],
];

function Steps({ at }: { at: 1 | 2 | 3 }) {
  const steps = ["Add the files and links", "Get results", "Read the results"];
  return (
    <ol className="qc-steps">
      {steps.map((s, i) => (
        <li key={s} className={i + 1 < at ? "done" : i + 1 === at ? "now" : ""}>
          <span className="qc-dot">{i + 1 < at ? "✓" : i + 1}</span>{s}
        </li>
      ))}
    </ol>
  );
}

function Collect() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [items, setItems] = useState<Item[]>([]);
  const [over, setOver] = useState(false);
  const [links, setLinks] = useState("");
  const [conf, setConf] = useState("public");
  const [name, setName] = useState("");
  const [nameTouched, setNameTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string[]>([]);
  const [now, setNow] = useState(""); // what is happening at this moment, since a scan can take a minute
  const [failure, setFailure] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const set = (key: string, patch: Partial<Item>) => setItems((xs) => xs.map((x) => (x.key === key ? { ...x, ...patch } : x)));

  async function classifyPdf(it: Item) {
    const form = new FormData();
    form.set("file", it.file!);
    try {
      const c = await api.upload<Classification>("/api/documents/classify", form);
      set(it.key, { state: "ready", docType: c.doc_type, sure: c.sure, reason: c.reason, issuer: c.issuer });
      if (c.issuer && !nameTouched) setName((n) => n || c.issuer!);
    } catch (e) {
      set(it.key, { state: "error", message: (e as ApiError).message });
    }
  }

  async function readBook(it: Item) {
    try {
      const book = JSON.parse(await it.file!.text()) as LimitsBook;
      if (!book || !Array.isArray(book.lines)) throw new Error("the file has no \"lines\" list");
      set(it.key, { state: "ready", book, message: `Limits book${book.as_of ? `, as of ${book.as_of}` : ""}` });
    } catch (e) {
      set(it.key, { state: "error", message: `Could not read the limits book: ${(e as Error).message}` });
    }
  }

  function addFiles(files: FileList | null | undefined) {
    if (!files?.length) return;
    const added: Item[] = [...files].map((f, i) => ({
      key: `${Date.now()}-${i}-${f.name}`, name: f.name, file: f, state: "checking",
      kind: /\.json$/i.test(f.name) || f.type === "application/json" ? "book" : "pdf",
    }));
    setItems((xs) => [...xs, ...added]);
    for (const it of added) (it.kind === "book" ? readBook : classifyPdf)(it);
  }

  function addLinks() {
    const urls = links.split(/\s+/).map((u) => u.trim()).filter(Boolean);
    setLinks("");
    setItems((xs) => [...xs, ...urls.map((u, i) => ({
      key: `${Date.now()}-l${i}`, name: u, url: u, kind: "link" as const, state: "ready" as const,
      message: "Downloaded when you press Get results",
    }))]);
  }

  function drop(e: DragEvent) {
    e.preventDefault();
    setOver(false);
    addFiles(e.dataTransfer.files);
  }

  const companies = [...new Set(items.map((i) => i.issuer).filter((x): x is string => !!x))];
  const sources = items.filter((i) => i.kind !== "book" && i.state === "ready");
  const checking = items.some((i) => i.state === "checking");
  // With only links, nothing has been downloaded yet, so the name can come from the RHP's cover
  // once it is: the box may then stay empty.
  const linksOnly = sources.length > 0 && sources.every((i) => i.kind === "link");
  const ready = !busy && !checking && sources.length > 0 && (name.trim().length >= 2 || (linksOnly && !name.trim()));

  async function go() {
    setBusy(true);
    setFailure(null);
    const notes: string[] = [];
    const log = (line: string) => setProgress((p) => [...p, line]);
    setProgress([]);
    try {
      const fromCover = !name.trim();
      let ipo = await api.post<Ipo>("/api/ipos", { issuer_name: fromCover ? "Company from linked documents" : name.trim() });
      log(`Started the IPO "${ipo.issuer_name}"`);
      for (const it of items.filter((i) => i.state === "ready")) {
        setNow(it.kind === "book" ? `Loading ${it.name}…` : it.kind === "link"
          ? "Downloading and virus-scanning the linked file… keep this page open, it can take a minute"
          : `Uploading and virus-scanning ${it.name}… keep this page open, a large file can take a minute`);
        try {
          if (it.kind === "pdf") {
            const form = new FormData();
            form.set("file", it.file!);
            form.set("doc_type", it.docType ?? "other");
            form.set("confidentiality", conf);
            const doc = await api.upload<Doc>(`/api/ipos/${ipo.id}/documents`, form);
            log(`Uploaded and scanned ${doc.file_name}`);
          } else if (it.kind === "book") {
            const current = await api.get<InputsOut>(`/api/ipos/${ipo.id}/inputs`);
            await api.put(`/api/ipos/${ipo.id}/inputs`, { values: { ...current.values, limits_book: it.book },
              reason: "Limits book loaded with the quick check" });
            log("Loaded the limits book");
          } else {
            const doc = await api.post<Doc>(`/api/ipos/${ipo.id}/documents/from-link`, { url: it.url, confidentiality: conf });
            log(`Downloaded ${doc.file_name}`);
            const issuer = doc.classified?.issuer;
            if (fromCover && issuer && issuer.length >= 2 && ipo.issuer_name !== issuer) {
              ipo = await api.patch<Ipo>(`/api/ipos/${ipo.id}`, { issuer_name: issuer });
              log(`Named the IPO "${issuer}" from the cover of ${doc.file_name}`);
            }
          }
        } catch (e) {
          const err = e as ApiError;
          const manual = !!(err.detail && typeof err.detail === "object" && (err.detail as { manual?: boolean }).manual);
          notes.push(manual ? `${it.name}: ${err.message} Save it in your browser and add it on the Documents tab.`
            : `${it.name}: ${err.status === 409 ? "already uploaded" : err.message}`);
        }
      }
      setNow("Starting to read…");
      await api.post<RunOut>(`/api/ipos/${ipo.id}/run`, { again: false });
      qc.invalidateQueries({ queryKey: ["dashboard"] });
      navigate(`/quick/${ipo.id}`, { state: { notes } });
    } catch (e) {
      setFailure((e as ApiError).message);
      setBusy(false);
    }
  }

  return (
    <>
      <Steps at={busy ? 2 : 1} />
      <section className="card upload qc-collect">
        <label className={`drop${over ? " over" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
          <input ref={picker} type="file" multiple accept="application/pdf,.pdf,application/json,.json" className="drop-input"
            disabled={busy} onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
          <span className="drop-icon" aria-hidden>PDF</span>
          <span><strong>Drop all the files here</strong> or click to choose them<br />
            <span className="small muted">RHP, price band ad, anchor letter, NSE sheets, and the limits book (JSON).
              CapCheck works out which is which, and which company it is.</span></span>
        </label>
        <div className="up-links">
          <label className="small">Links to PDFs (SEBI, BSE, the company), one per line
            <textarea rows={2} value={links} disabled={busy} onChange={(e) => setLinks(e.target.value)}
              placeholder="https://www.sebi.gov.in/…/red-herring-prospectus.pdf" />
          </label>
          <button type="button" className="btn" disabled={busy || !links.trim()} onClick={addLinks}>Add</button>
        </div>

        {items.length > 0 && (
          <ul className="up-items">
            {items.map((it) => (
              <li key={it.key} className="up-item qc-item">
                <span className="up-name" title={it.name}>{it.name}</span>
                <span className="qc-what small">
                  {it.state === "checking" && <span className="chip">Checking what it is…</span>}
                  {it.state === "error" && <span className="error">✕ {it.message}</span>}
                  {it.state === "ready" && it.kind === "pdf" && (
                    <>
                      {!it.sure && <span className="chip warn" title={it.reason}>! Check the type</span>}
                      <select value={it.docType} disabled={busy} aria-label={`Type of ${it.name}`}
                        onChange={(e) => set(it.key, { docType: e.target.value, sure: true })}>
                        {DOC_TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                      </select>
                    </>
                  )}
                  {it.state === "ready" && it.kind !== "pdf" && <span className="muted">{it.message}</span>}
                  <button type="button" className="btn small ghost" disabled={busy} aria-label={`Remove ${it.name}`}
                    onClick={() => setItems((xs) => xs.filter((x) => x.key !== it.key))}>✕</button>
                </span>
              </li>
            ))}
          </ul>
        )}

        <div className="qc-row">
          <label className="small qc-name">Company
            <input value={name} maxLength={300} disabled={busy} placeholder={linksOnly ? "Leave empty to read it from the linked RHP" : "Read from the RHP cover"}
              onChange={(e) => { setName(e.target.value); setNameTouched(true); }} />
          </label>
          <label className="small up-conf">Who may see these files
            <select value={conf} disabled={busy} onChange={(e) => setConf(e.target.value)}>
              {CONFIDENTIALITY.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
        </div>
        {companies.length > 1 && (
          <p className="small error">These files name different companies: {companies.join(", ")}. Remove the ones that
            do not belong to this IPO.</p>
        )}

        <div className="up-run">
          <button type="button" className="btn primary big" disabled={!ready} onClick={go}>
            {busy ? "Working…" : "Get results"}</button>
          <span className="small muted">Uploads and scans every file, reads them in order, checks each value against
            the other documents, then runs the calculations, policy checks, allotment and limits.</span>
        </div>
        <UploadTime />
        {progress.length > 0 && <ul className="qc-progress small">{progress.map((p) => <li key={p}>✓ {p}</li>)}</ul>}
        {busy && now && <p className="small" role="status">{now}</p>}
        {failure && <p className="error">{failure}</p>}
        <p className="small muted">Nothing is stored until you press Get results. <UploadSafety /> Values are read by rules in code; the AI
          never supplies a number, and internal or confidential files never go to a remote model.</p>
      </section>
    </>
  );
}

function QuickResults({ ipoId }: { ipoId: string }) {
  const location = useLocation();
  const notes = ((location.state as { notes?: string[] } | null)?.notes) ?? [];
  const ipo = useQuery({ queryKey: ["ipo", ipoId], queryFn: () => api.get<Ipo>(`/api/ipos/${ipoId}`) });
  const results = useResults(ipoId);
  const r = results.data;
  const done = !!r && r.running === 0;
  return (
    <>
      <Steps at={done ? 3 : 2} />
      {notes.length > 0 && (
        <div className="card qc-notes">
          <strong className="small">Not added</strong>
          <ul className="small">{notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </div>
      )}
      {results.error && <p className="error">{(results.error as Error).message}</p>}
      {r && <ResultsPanel ipoId={ipoId} r={r} />}
      <div className="qc-next">
        <Link className="btn primary" to={`/ipos/${ipoId}/review`}>Open the full review →</Link>
        <Link className="btn" to={`/ipos/${ipoId}/decision`}>Policy checks</Link>
        <Link className="btn" to={`/ipos/${ipoId}/note`}>IC note</Link>
        <span className="spacer" />
        <Link className="btn ghost" to="/quick">Start another quick check</Link>
      </div>
      {ipo.data && <p className="small muted">Saved as the IPO <strong>{ipo.data.issuer_name}</strong>. It is on the IPOs
        page with every step of the detailed review.</p>}
    </>
  );
}

export function QuickCheck() {
  const me = useUser();
  const { ipoId } = useParams();
  return (
    <main className="page stack qc" style={{ gap: 18 }}>
      <div>
        <div className="dk-label">Quick check</div>
        <h1 className="qc-title">Upload the documents, get the results</h1>
        <p className="muted">One step: CapCheck tells the files apart, names the company, reads everything and runs every
          check. A person still confirms what the checks could not settle, and a checker approves.</p>
      </div>
      {ipoId ? <QuickResults key={ipoId} ipoId={ipoId} /> : me.role === "maker" ? <Collect /> : (
        <div className="card">
          <p className="muted">The maker runs a quick check. As a {me.role}, open an IPO from the <Link to="/ipos">IPOs
            page</Link> to see its results.</p>
        </div>
      )}
    </main>
  );
}
