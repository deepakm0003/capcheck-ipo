import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { needsReview, FieldStatus } from "../components/Status";
import { PdfViewer } from "../components/PdfViewer";
import { plainCheck } from "../checks";
import { fieldName } from "../fields";
import { indian, unitLabel } from "../format";
import type { Approval, Doc, Field, FieldsOut, LearnedRule } from "../types";
import "./review.css";

const RANK = { RED: 0, AMBER: 1, GREEN: 2 } as const;

function order(fields: Field[]): Field[] {
  return [...fields].sort((a, b) => {
    const ra = needsReview(a) ? RANK[a.confidence] : 3;
    const rb = needsReview(b) ? RANK[b.confidence] : 3;
    return ra - rb || fieldName(a.field).localeCompare(fieldName(b.field)) || (b.period ?? "").localeCompare(a.period ?? "");
  });
}

// --- approval bar --------------------------------------------------------------------------

function ApprovalBar({ ipoId, openCount }: { ipoId: string; openCount: number }) {
  const me = useUser();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["approval", ipoId], queryFn: () => api.get<Approval>(`/api/ipos/${ipoId}/approval`) });
  const [reason, setReason] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["approval", ipoId] });
  const submit = useMutation({ mutationFn: () => api.post(`/api/ipos/${ipoId}/submissions`, {}), onSuccess: refresh });
  const decide = useMutation({
    mutationFn: (decision: "approve" | "return") =>
      api.post(`/api/submissions/${data!.submission!.id}/decision`, { decision, reason: reason || null }),
    onSuccess: () => { setReason(""); refresh(); },
  });
  if (!data) return null;
  const err = (submit.error ?? decide.error) as ApiError | null;
  const iPrepared = data.submission?.preparers.includes(me.name);

  return (
    <div className="approval-bar">
      <span className="small"><strong>{data.label}</strong>
        {data.submission && <span className="muted num"> · snapshot {data.submission.snapshot_sha256.slice(0, 12)}</span>}
      </span>
      {data.decision?.reason && <span className="small muted">“{data.decision.reason}”</span>}
      <span className="spacer" />
      {me.role === "maker" && data.state !== "submitted" && (
        <>
          {openCount > 0 && <span className="small muted">{openCount} left to review</span>}
          <button className="btn small primary" disabled={submit.isPending} onClick={() => submit.mutate()}>
            Submit for approval
          </button>
        </>
      )}
      {me.role === "checker" && data.state === "submitted" && (iPrepared
        ? <span className="small muted">You prepared part of this; another checker must decide.</span>
        : (
          <>
            <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (needed to return)"
              style={{ width: 260, padding: "4px 8px" }} aria-label="Reason" />
            <button className="btn small" disabled={decide.isPending} onClick={() => decide.mutate("return")}>Return</button>
            <button className="btn small primary" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>Approve</button>
          </>
        ))}
      {err && <span className="error">{err.message}</span>}
    </div>
  );
}

// --- detail and actions ------------------------------------------------------------------

type View = { doc: string; name: string; n: number };
type Notice = { text: string; tone: "ok" | "bad" };

function Detail({ f, onDone, correcting, setCorrecting, viewing, onView, onNotice }: {
  f: Field; onDone: () => void; correcting: boolean; setCorrecting: (v: boolean) => void;
  viewing: View | null; onView: (v: View) => void; onNotice: (n: Notice | null) => void;
}) {
  const me = useUser();
  const qc = useQueryClient();
  const docs = useQuery({ queryKey: ["docs", f.ipo_id], queryFn: () => api.get<Doc[]>(`/api/ipos/${f.ipo_id}/documents`),
    enabled: correcting });
  const [teach, setTeach] = useState(false);
  useEffect(() => setTeach(!f.source), [f.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const review = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api.post<Field>(`/api/ipos/${f.ipo_id}/fields/${f.field}/review`, { period: f.period, expected_version: f.version, ...body }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["fields", f.ipo_id] });
      qc.invalidateQueries({ queryKey: ["approval", f.ipo_id] });
      setCorrecting(false);
      onDone();
    },
  });

  function correct(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const where = teach && viewing ? { document_id: viewing.doc, page: viewing.n, file: viewing.name } : null;
    onNotice(null);
    review.mutate({ action: "correct", value: String(form.get("value")).replaceAll(",", "").trim(),
      reason: String(form.get("reason")) }, {
      onSuccess: (saved) => {
        if (!where) return;
        api.post<LearnedRule>(`/api/ipos/${f.ipo_id}/fields/${f.field}/teach`,
          { period: f.period, document_id: where.document_id, page: where.page })
          .then((rule) => onNotice({ tone: "ok", text: `CapCheck found ${rule.example.printed} on page ${rule.example.page} `
            + `of ${where.file}, in the row “${rule.label}”. It is proposed as another name for ${fieldName(saved.field)}: `
            + "a checker approves it on the Learning page, and it applies from the next extraction." }))
          .catch((err: ApiError) => onNotice({ tone: "bad", text: `Correction saved. Nothing learned: ${err.message}` }));
      },
    });
  }

  const pick = (docId: string, n: number) => {
    const d = docs.data?.find((x) => x.id === docId);
    if (d && n >= 1 && n <= d.page_count) onView({ doc: d.id, name: d.file_name, n });
  };

  return (
    <div className="detail">
      <div className="rowflex" style={{ alignItems: "baseline", flexWrap: "wrap" }}>
        <h3>{fieldName(f.field)}{f.period ? `, ${f.period}` : ""}</h3>
        <span className="detail-value num">{indian(f.value)} <span className="muted small">{unitLabel(f.unit)}</span></span>
        <FieldStatus f={f} />
        <span className="spacer" />
        <span className="small muted">version {f.version}{f.criticality === "critical" ? " · critical" : ""}</span>
      </div>
      {f.source
        ? <p className="small"><span className="chip hl num">p. {f.source.page}</span> <span className="muted">“…{f.source.quote.trim()}…”</span></p>
        : <p className="small muted">No location in the document: the value is printed as [●] or was not found.</p>}
      <div className="checks small">
        {f.checks_failed.map((c) => <div key={c} className="bad-line">! {plainCheck(c)}</div>)}
        {f.checks_passed.map((c) => <div key={c} className="ok-line">✓ {plainCheck(c)}</div>)}
        {f.note && <div className="muted">{f.note}</div>}
        {f.reason && f.created_by !== "system" && <div className="muted">Reason: {f.reason}</div>}
      </div>
      {me.role === "maker" && !correcting && (
        <div className="rowflex">
          <button className="btn small primary" disabled={review.isPending || f.value === null}
            onClick={() => review.mutate({ action: "accept" })}>Accept <kbd>A</kbd></button>
          <button className="btn small" onClick={() => setCorrecting(true)}>Correct <kbd>E</kbd></button>
          <span className="small muted">Next <kbd>J</kbd> · previous <kbd>K</kbd></span>
        </div>
      )}
      {me.role === "maker" && correcting && (
        <form className="correct" onSubmit={correct}>
          <label>Value as the document states it ({unitLabel(f.unit) || "number"})
            <input name="value" defaultValue={f.value ?? ""} required inputMode="decimal" pattern="-?[0-9,]*\.?[0-9]*" autoFocus />
          </label>
          <label>Reason
            <input name="reason" required minLength={10} placeholder="Offer table on page 7 prints 35" />
          </label>
          <div className="rowflex">
            <button className="btn small primary" disabled={review.isPending}>Save correction</button>
            <button type="button" className="btn small" onClick={() => setCorrecting(false)}>Cancel</button>
          </div>
          <div className="teach-row small">
            <label className="rowflex" style={{ display: "flex", fontWeight: 400 }}>
              <input type="checkbox" checked={teach} onChange={(e) => setTeach(e.target.checked)} style={{ width: "auto" }} />
              Teach CapCheck where this is printed:
            </label>
            {teach && <>
              <select aria-label="Document" value={viewing?.doc ?? ""} onChange={(e) => pick(e.target.value, viewing?.n ?? 1)}>
                {!viewing && <option value="">choose a document</option>}
                {docs.data?.map((d) => <option key={d.id} value={d.id}>{d.file_name}</option>)}
              </select>
              <label className="rowflex" style={{ display: "flex", fontWeight: 400 }}>page
                <input aria-label="Page" type="number" min={1} value={viewing?.n ?? ""} style={{ width: 80 }}
                  disabled={!viewing} onChange={(e) => viewing && pick(viewing.doc, Number(e.target.value))} />
              </label>
              <span className="muted">The page on the right is the one CapCheck reads.</span>
            </>}
          </div>
        </form>
      )}
      {review.error && <p className="error">{(review.error as ApiError).message}</p>}
    </div>
  );
}

// --- page ------------------------------------------------------------------------------

export function Review({ ipoId }: { ipoId: string }) {
  const me = useUser();
  const { data, isLoading } = useQuery({ queryKey: ["fields", ipoId], queryFn: () => api.get<FieldsOut>(`/api/ipos/${ipoId}/fields`) });
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [page, setPage] = useState<{ doc: string; name: string; n: number } | null>(null);
  const [correcting, setCorrecting] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const all = useMemo(() => order(data?.fields ?? []), [data]);
  const open = all.filter(needsReview);
  const shown = all.filter((f) => (!onlyOpen || needsReview(f))
    && `${fieldName(f.field)} ${f.period ?? ""}`.toLowerCase().includes(query.toLowerCase()));
  const key = (f: Field) => `${f.field}|${f.period ?? ""}`;
  const current = shown.find((f) => key(f) === selected) ?? shown[0];

  useEffect(() => {
    if (current?.source) setPage({ doc: current.source.document_id, name: current.source.file_name, n: current.source.page });
  }, [current?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const move = (step: number) => {
    if (!current) return;
    const i = shown.indexOf(current);
    const next = shown[Math.min(Math.max(i + step, 0), shown.length - 1)];
    setSelected(key(next));
    setCorrecting(false);
    listRef.current?.querySelector(`[data-key="${CSS.escape(key(next))}"]`)?.scrollIntoView({ block: "nearest" });
  };
  const nextOpen = () => {
    const rest = open.filter((f) => f !== current);
    if (rest.length) setSelected(key(rest[0]));
  };

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select") || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "j") move(1);
      else if (e.key === "k") move(-1);
      else if (e.key === "e" && me.role === "maker") { e.preventDefault(); setCorrecting(true); }
      else if (e.key === "a" && me.role === "maker") document.querySelector<HTMLButtonElement>(".detail .btn.primary")?.click();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (isLoading) return <main className="page muted">Loading…</main>;
  if (!all.length) {
    return (
      <main className="page card stack">
        <h3>Nothing to review yet</h3>
        <p className="muted">Upload the RHP and read its values first.</p>
        <Link to={`/ipos/${ipoId}/documents`} className="btn" style={{ width: "fit-content" }}>Go to documents</Link>
      </main>
    );
  }

  return (
    <div className="review">
      <ApprovalBar ipoId={ipoId} openCount={open.length} />
      <div className="review-grid">
        <aside className="queue">
          <div className="queue-head">
            <div className="rowflex small" style={{ gap: 6, flexWrap: "wrap" }}>
              <span className="chip warn">! {open.length} to review</span>
              <span className="chip ok">✓ {all.length - open.length} settled</span>
            </div>
            <input placeholder="Find a field" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Find a field" />
            <label className="rowflex small" style={{ display: "flex", fontWeight: 400 }}>
              <input type="checkbox" checked={onlyOpen} onChange={(e) => setOnlyOpen(e.target.checked)} style={{ width: "auto" }} />
              Show only what needs review
            </label>
          </div>
          <div className="queue-list" ref={listRef} role="listbox" aria-label="Fields">
            {shown.map((f) => (
              <button key={f.id} data-key={key(f)} role="option" aria-selected={f === current}
                className={`row${f === current ? " current" : ""}${needsReview(f) ? " open" : ""}`}
                onClick={() => { setSelected(key(f)); setCorrecting(false); }}>
                <span className="row-name">{fieldName(f.field)}{f.period && <span className="muted">, {f.period}</span>}</span>
                <span className="num">{indian(f.value)}</span>
                <span className="row-status">{needsReview(f)
                  ? (f.confidence === "RED" ? <span className="chip bad">✕</span> : <span className="chip warn">!</span>)
                  : <span className="chip ok">✓</span>}</span>
              </button>
            ))}
          </div>
        </aside>
        <section className="work">
          {notice && (
            <div className={`notice ${notice.tone}`} role="status">
              <span>{notice.text}</span>
              {notice.tone === "ok" && <Link to="/learning" className="small">Learning page</Link>}
              <button className="btn small" onClick={() => setNotice(null)} aria-label="Dismiss">✕</button>
            </div>
          )}
          {current && <Detail f={current} onDone={nextOpen} correcting={correcting} setCorrecting={setCorrecting}
            viewing={page} onView={setPage} onNotice={setNotice} />}
          {page
            ? <PdfViewer documentId={page.doc} fileName={page.name} page={page.n}
                bbox={current?.source && current.source.page === page.n && current.source.document_id === page.doc
                  ? current.source.bbox : null}
                onPage={(n) => setPage({ ...page, n })} />
            : <p className="muted" style={{ padding: 20 }}>Select a value to see its page.</p>}
        </section>
      </div>
    </div>
  );
}
