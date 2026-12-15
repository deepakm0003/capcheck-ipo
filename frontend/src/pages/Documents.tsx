import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type DragEvent, type FormEvent, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { DOC_TYPES, EXTRACTABLE } from "../fields";
import type { Doc, Job } from "../types";
import "./documents.css";

// What CapCheck reads values from; the rest are kept as evidence.
const NEEDED: [string, string, string][] = [
  ["rhp", "Red herring prospectus (RHP)", "Financials, offer structure, shares, peers"],
  ["price_band_ad", "Price band advertisement", "Floor and cap price, lot size, discounts"],
  ["anchor_letter", "Anchor allocation letter", "One row per anchor investor, allocation date, price and total"],
  ["nse_post_anchor", "NSE issue snapshot (post anchor)", "Issue dates, band, lot, face value; category split in shares"],
];

const CONFIDENTIALITY: [string, string][] = [
  ["public", "Public: filed with SEBI or published"],
  ["internal", "Internal: bank-only, stays on the local model"],
  ["confidential", "Confidential: never leaves the bank's network"],
];

function JobStatus({ jobId, ipoId }: { jobId: string; ipoId: string }) {
  const qc = useQueryClient();
  const { data: job } = useQuery({
    queryKey: ["job", jobId],
    queryFn: async () => {
      const j = await api.get<Job>(`/api/jobs/${jobId}`);
      const ai = (j.summary?.ai_label_check as { status?: string } | undefined)?.status;
      if (j.status === "done" && ai !== "queued") {
        qc.invalidateQueries({ queryKey: ["fields", ipoId] });
        qc.invalidateQueries({ queryKey: ["approval", ipoId] });
      }
      return j;
    },
    refetchInterval: (q) => {
      const j = q.state.data;
      const ai = (j?.summary?.ai_label_check as { status?: string } | undefined)?.status;
      return !j || j.status === "queued" || j.status === "running" || ai === "queued" ? 1500 : false;
    },
  });
  if (!job) return <span className="chip">Starting…</span>;
  if (job.status === "failed") return <span className="chip bad" title={job.error ?? ""}>✕ Failed: {job.error}</span>;
  if (job.status !== "done") return <span className="chip warn">Reading the document…</span>;
  const s = job.summary as Record<string, unknown>;
  const ai = s.ai_label_check as { status: string; reason?: string; downgraded?: number };
  return (
    <span className="rowflex small" style={{ gap: 6, flexWrap: "wrap" }}>
      <span className="chip ok">✓ {String(s.GREEN)} verified</span>
      <span className="chip warn">! {String(s.AMBER)} to review</span>
      {Number(s.RED) > 0 && <span className="chip bad">✕ {String(s.RED)} unresolved</span>}
      <span className="muted num">{String(s.pages)} pages in {String(s.seconds)} s</span>
      <span className="chip" title={ai.reason ?? ""}>
        AI label check: {ai.status === "done" ? `${ai.downgraded} flagged` : ai.status}
      </span>
      <Link to={`/ipos/${ipoId}/review`} className="btn small">Review →</Link>
    </span>
  );
}

export function Documents({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const qc = useQueryClient();
  const docs = useQuery({ queryKey: ["docs", ipoId], queryFn: () => api.get<Doc[]>(`/api/ipos/${ipoId}/documents`) });
  const [jobs, setJobs] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<Doc | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [docType, setDocType] = useState("rhp");
  const [over, setOver] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  const upload = useMutation({
    mutationFn: (form: FormData) => api.upload<Doc>(`/api/ipos/${ipoId}/documents`, form),
    onSuccess: (doc) => {
      setNotice(doc);
      setFile(null);
      if (picker.current) picker.current.value = "";
      qc.invalidateQueries({ queryKey: ["docs", ipoId] });
      qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
  const extract = useMutation({
    mutationFn: (docId: string) => api.post<Job>(`/api/documents/${docId}/extract`),
    onSuccess: (job) => setJobs((j) => ({ ...j, [job.document_id]: job.id })),
  });

  function choose(f: File | undefined | null) {
    if (!f) return;
    setFile(f);
    upload.reset();
    // A guess from the file name; the person can change it before uploading.
    const n = f.name.toLowerCase();
    if (/post.?anchor|issue.?information|nse/.test(n)) setDocType("nse_post_anchor");
    else if (/anchor/.test(n)) setDocType("anchor_letter");
    else if (/price|band|\bad\b|advert/.test(n)) setDocType("price_band_ad");
    else if (/drhp/.test(n)) setDocType("drhp");
    else if (/rhp|prospectus/.test(n)) setDocType("rhp");
  }
  function drop(e: DragEvent) {
    e.preventDefault();
    setOver(false);
    choose(e.dataTransfer.files?.[0]);
  }
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!file) return;
    const form = new FormData(e.currentTarget);
    form.set("file", file);
    upload.mutate(form);
  }
  const have = new Set(docs.data?.map((d) => d.doc_type));

  return (
    <main className="page stack docs" style={{ gap: 20 }}>
      <div className="docs-top">
        {me.role === "maker" ? (
          <form className="card upload" onSubmit={submit}>
            <h3>Upload a document</h3>
            <label className={`drop${over ? " over" : ""}${file ? " has" : ""}`}
              onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
              <input ref={picker} type="file" accept="application/pdf,.pdf" className="drop-input"
                onChange={(e) => choose(e.target.files?.[0])} />
              <span className="drop-icon" aria-hidden>PDF</span>
              {file
                ? <span><strong>{file.name}</strong><br /><span className="small muted">{(file.size / 1048576).toFixed(1)} MB · click to choose another</span></span>
                : <span><strong>Drop the PDF here</strong> or click to choose it<br /><span className="small muted">RHP, price band ad, or a supporting document</span></span>}
            </label>
            <div className="upload-opts">
              <label>Type
                <select name="doc_type" value={docType} onChange={(e) => setDocType(e.target.value)}>
                  {DOC_TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label>Who may see it
                <select name="confidentiality" defaultValue="public">
                  {CONFIDENTIALITY.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
            </div>
            <div className="rowflex">
              <button className="btn primary" disabled={!file || upload.isPending}>
                {upload.isPending ? "Checking the file…" : "Upload and check"}</button>
              <span className="small muted">Checked, virus-scanned and stripped of scripts and links before anyone opens it.</span>
            </div>
            {upload.error && <p className="error" role="alert">{(upload.error as ApiError).message}</p>}
            {notice && (
              <p className="small saved">
                ✓ Saved <strong>{notice.file_name}</strong> ({notice.page_count} pages).{" "}
                {notice.active_content_removed.length > 0
                  ? `Removed: ${notice.active_content_removed.join(", ")}.` : "No active content found."}
                {EXTRACTABLE.has(notice.doc_type) && " Next: press Read values on it below."}
                {notice.warnings.map((w) => <span key={w} className="chip warn" style={{ marginLeft: 6 }}>! {w}</span>)}
              </p>
            )}
          </form>
        ) : (
          <div className="card upload">
            <h3>Documents</h3>
            <p className="small muted">The maker uploads the offer documents. As a checker you can open each one from the
              values that cite it on the Review tab.</p>
          </div>
        )}
        <div className="card needed">
          <h3>What CapCheck needs</h3>
          {NEEDED.map(([type, label, what]) => (
            <div key={type} className={`need${have.has(type) ? " ok" : ""}`}>
              <span className="need-dot">{have.has(type) ? "✓" : ""}</span>
              <span><strong>{label}</strong><br /><span className="small muted">{what}</span></span>
            </div>
          ))}
          <p className="small muted">The rating, exposure-book figures and acquisition price are entered on
            “Can AU invest?”, since the offer documents do not contain them.</p>
          {have.has("rhp") && <Link to={`/ipos/${ipoId}/review`} className="btn">Go to review →</Link>}
        </div>
      </div>

      <div className="card" style={{ padding: 0 }}>
        <h3 className="docs-title">Uploaded <span className="muted num">{docs.data?.length ?? ""}</span></h3>
        <table className="data">
          <thead>
            <tr><th>File</th><th>Type</th><th>Who may see it</th><th className="r">Pages</th><th>SHA-256</th><th /></tr>
          </thead>
          <tbody>
            {docs.data?.length === 0 && <tr><td colSpan={6} className="muted">No documents yet.</td></tr>}
            {docs.data?.map((d) => (
              <tr key={d.id}>
                <td><strong>{d.file_name}</strong>
                  {jobs[d.id] && <div style={{ marginTop: 6 }}><JobStatus jobId={jobs[d.id]} ipoId={ipoId} /></div>}
                </td>
                <td>{DOC_TYPES.find(([v]) => v === d.doc_type)?.[1] ?? d.doc_type}</td>
                <td><span className={d.confidentiality === "public" ? "chip" : "chip warn"}>{d.confidentiality}</span></td>
                <td className="r num">{d.page_count}</td>
                <td className="num small muted" title={d.sha256}>{d.sha256.slice(0, 12)}…</td>
                <td className="r">
                  {me.role === "maker" && EXTRACTABLE.has(d.doc_type) && (
                    <button className="btn small" disabled={extract.isPending && extract.variables === d.id}
                      onClick={() => extract.mutate(d.id)}>{jobs[d.id] ? "Read again" : "Read values"}</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {extract.error && <p className="error">{(extract.error as ApiError).message}</p>}
    </main>
  );
}
