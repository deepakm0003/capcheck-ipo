import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { DOC_TYPES, EXTRACTABLE } from "../fields";
import type { Doc, Job } from "../types";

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

  const upload = useMutation({
    mutationFn: (form: FormData) => api.upload<Doc>(`/api/ipos/${ipoId}/documents`, form),
    onSuccess: (doc) => {
      setNotice(doc);
      qc.invalidateQueries({ queryKey: ["docs", ipoId] });
    },
  });
  const extract = useMutation({
    mutationFn: (docId: string) => api.post<Job>(`/api/documents/${docId}/extract`),
    onSuccess: (job) => setJobs((j) => ({ ...j, [job.document_id]: job.id })),
  });

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    upload.mutate(new FormData(e.currentTarget));
    e.currentTarget.reset();
  }

  return (
    <main className="page stack" style={{ gap: 24 }}>
      {me.role === "maker" && (
        <form className="card stack" onSubmit={submit}>
          <h3>Upload a document</h3>
          <div style={{ display: "grid", gridTemplateColumns: "2fr 1.4fr 1.6fr", gap: 12 }}>
            <label>PDF file<input type="file" name="file" accept="application/pdf,.pdf" required /></label>
            <label>Type
              <select name="doc_type" defaultValue="rhp">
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
            <button className="btn primary" disabled={upload.isPending}>{upload.isPending ? "Checking the file…" : "Upload"}</button>
            <span className="small muted">Each file is checked, virus-scanned and stripped of scripts and links before anyone opens it.</span>
          </div>
          {upload.error && <p className="error" role="alert">{(upload.error as ApiError).message}</p>}
          {notice && (
            <p className="small">
              Saved <strong>{notice.file_name}</strong> ({notice.page_count} pages).{" "}
              {notice.active_content_removed.length > 0
                ? `Removed: ${notice.active_content_removed.join(", ")}.` : "No active content found."}
              {notice.warnings.map((w) => <span key={w} className="chip warn" style={{ marginLeft: 6 }}>! {w}</span>)}
            </p>
          )}
        </form>
      )}

      <div className="card" style={{ padding: 0 }}>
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
