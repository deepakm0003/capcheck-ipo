import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import { needsReview, FieldStatus } from "../components/Status";
import { PdfViewer } from "../components/PdfViewer";
import { plainCheck } from "../checks";
import { fieldName } from "../fields";
import { display, indian, unitLabel } from "../format";
import { useReading } from "../reading";
import type { Doc, Field, FieldsOut, LearnedRule } from "../types";
import "./review.css";

const RANK = { RED: 0, AMBER: 1, GREEN: 2 } as const;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Latest period first: "Sep-2026" before "FY26" (March 2026) before "FY25". */
function periodKey(p: string | null): number {
  if (!p) return 0;
  const fy = /^FY(\d{2})$/.exec(p);
  if (fy) return (2000 + Number(fy[1])) * 12 + 2;
  const m = /^([A-Z][a-z]{2})-(\d{4})$/.exec(p);
  return m ? Number(m[2]) * 12 + MONTHS.indexOf(m[1]) : 0;
}

const rank = (f: Field) => (needsReview(f) ? RANK[f.confidence] : 3);

type Group = { field: string; items: Field[]; open: number };

/** One group per field, those with open items first; inside a group, latest period first. */
function groupFields(fields: Field[]): Group[] {
  const by = new Map<string, Field[]>();
  for (const f of fields) by.set(f.field, [...(by.get(f.field) ?? []), f]);
  return [...by.entries()]
    .map(([field, items]) => ({ field, items: items.sort((a, b) => periodKey(b.period) - periodKey(a.period)),
      open: items.filter(needsReview).length }))
    .sort((a, b) => Math.min(...a.items.map(rank)) - Math.min(...b.items.map(rank))
      || fieldName(a.field).localeCompare(fieldName(b.field)));
}

type Filter = "all" | "open" | "auto" | "person";
const FILTERS: [Filter, string, (f: Field) => boolean][] = [
  ["all", "All", () => true],
  ["open", "To review", needsReview],
  ["auto", "Verified", (f) => f.created_by === "system" && f.confidence === "GREEN"],
  ["person", "Confirmed", (f) => f.created_by !== "system"],
];

/** The quote with the value's printed form picked out, when it can be found in it. */
function Quote({ quote, value, unit }: { quote: string; value: string | null; unit?: string | null }) {
  const text = quote.trim();
  if (value && (unit === "date" || unit === "text")) {
    const i = text.indexOf(value);
    if (i >= 0) return <>…{text.slice(0, i)}<mark>{value}</mark>{text.slice(i + value.length)}…</>;
    return <>…{text}…</>;
  }
  if (value) {
    const abs = value.replace(/^-/, "");
    const [int, frac] = abs.split(".");
    const western = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (frac !== undefined ? `.${frac}` : "");
    const forms = [indian(abs).replace(/[()]/g, ""), western, abs].filter((s) => s.length > 0);
    for (const form of forms) {
      const i = text.indexOf(form);
      if (i >= 0) return <>…{text.slice(0, i)}<mark>{form}</mark>{text.slice(i + form.length)}…</>;
    }
  }
  return <>…{text}…</>;
}

function StatusDot({ f }: { f: Field }) {
  if (f.created_by !== "system") return <span className="sdot person" title={`Confirmed by ${f.created_by}`}>✓</span>;
  if (f.confidence === "GREEN") return <span className="sdot ok" title="Verified by the checks">✓</span>;
  if (f.confidence === "AMBER") return <span className="sdot warn" title="Needs review">!</span>;
  return <span className="sdot bad" title="Not found or conflicting">✕</span>;
}

// --- detail and actions ------------------------------------------------------------------

/** A blank value: what it means and the ways to settle it. CapCheck never guesses a figure, so a person decides. */
function BlankGuide({ f }: { f: Field }) {
  const kind = f.note?.startsWith("printed as [●]") ? "later" : f.note?.startsWith("printed as NA") ? "na" : "missed";
  const documents = `/ipos/${f.ipo_id}/documents`;
  return (
    <div className="d-blank small">
      <strong>{{ later: "The document leaves this blank, printed as [●]", na: "The document prints NA here",
        missed: "Blank: CapCheck did not find this value" }[kind]}</strong>
      <p>{{ later: "It was not fixed when the document was filed, which is normal for anything that depends on the price.",
        na: "The company did not state it, so there is no figure to read.",
        missed: "It never guesses a figure, so a person settles it in one of these ways." }[kind]}</p>
      <ol>
        {kind === "later" && <li><Link to={documents}>Add the later document</Link>, such as the price band advertisement, and
          press Read everything. CapCheck fills the value in and checks it.</li>}
        {kind === "missed" && <li><b>Look for it.</b> Type a word from its name in “Find in document”, above the page.</li>}
        <li><b>{{ later: "Or enter it yourself.", na: "Printed somewhere else?", missed: "Found it?" }[kind]}</b> Press “Enter the
          value”, type it as printed, and give the document and page as the reason.</li>
        {kind === "missed" && <li><b>Set only after pricing?</b> <Link to={documents}>Add the price band
          advertisement</Link> and press Read everything.</li>}
        {kind === "missed" && kindOf(f.unit) === "number" && <li><b>The document says there is none?</b> Enter 0 and give
          the page that says so.</li>}
        <li><b>Cannot settle it?</b> Leave it blank; nothing is invented. {f.criticality === "critical"
          ? "This is a critical field: submitting with it open needs a written reason, which the checker sees."
          : "This field does not stop the note from being submitted."}</li>
      </ol>
    </div>
  );
}

type View = { doc: string; name: string; n: number };
type Notice = { text: string; tone: "ok" | "bad" };

/** Each source's reading of a conflicting field, best ranked first. CapCheck marks a
 * suggestion (the stock exchange outranks the offer documents, which outrank market data
 * sites); a maker chooses one, with a reason, and the others stay on record. */
function Readings({ f, canChoose, busy, onView, onChoose }: {
  f: Field; canChoose: boolean; busy: boolean; onView: (v: View) => void;
  onChoose: (reading: number, reason: string) => void;
}) {
  const [choice, setChoice] = useState<number | null>(null);
  useEffect(() => setChoice(null), [f.id]);
  const open = f.status === "conflict";
  return (
    <div className="rd-box">
      <div className="rd-head small">
        <strong>{open ? "Sources disagree" : "Sources that disagreed"}</strong>
        <span className="muted">Ranked: stock exchange, then offer documents, then market data sites</span>
      </div>
      <ol className="rd-list">
        {f.readings.map((r, i) => {
          const chosen = !open && f.source?.document_id === r.source.document_id && f.source?.page === r.source.page;
          return (
            <li key={`${r.source.document_id}-${r.source.page}`} className={r.suggested && open ? "rd-suggested" : ""}>
              <span className="rd-value num">{display(r.value, r.unit)} <span className="muted">{unitLabel(r.unit)}</span></span>
              <span className="rd-where small">
                <button type="button" className="rd-link" title="Show this page"
                  onClick={() => onView({ doc: r.source.document_id, name: r.source.file_name, n: r.source.page })}>
                  {r.source.file_name}, page {r.source.page}
                </button>
                <span className="rd-auth">{r.authority}</span>
                {r.suggested && open && <span className="rd-tag">Suggested</span>}
                {chosen && <span className="rd-tag rd-chosen">Chosen</span>}
              </span>
              {open && canChoose && choice !== i && (
                <button type="button" className="btn small" disabled={busy} onClick={() => setChoice(i)}>Use this value</button>
              )}
            </li>
          );
        })}
      </ol>
      {open && canChoose && choice !== null && (
        <form className="rd-form" onSubmit={(e) => {
          e.preventDefault();
          onChoose(choice, String(new FormData(e.currentTarget).get("reason")).trim());
        }}>
          <label className="small">Why this source (kept with the value)
            <input name="reason" required minLength={10} autoFocus key={choice}
              defaultValue={f.readings[choice].suggested
                ? `${f.readings[choice].authority[0].toUpperCase()}${f.readings[choice].authority.slice(1)} data takes precedence over the other sources`
                : ""}
              placeholder="The final figure is the one on this page" />
          </label>
          <div className="rowflex">
            <button className="btn small primary" disabled={busy}>Use {display(f.readings[choice].value, f.readings[choice].unit)}</button>
            <button type="button" className="btn small" onClick={() => setChoice(null)}>Cancel</button>
          </div>
        </form>
      )}
    </div>
  );
}

/** What kind of value a field holds, from its unit: the Correct form and the API check it. */
function kindOf(unit: string | null): "text" | "date" | "number" {
  return unit === "text" ? "text" : unit === "date" ? "date" : "number";
}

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
    const raw = String(form.get("value")).trim();
    review.mutate({ action: "correct", value: kindOf(f.unit) === "number" ? raw.replaceAll(",", "") : raw,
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
    <div className="detail" key={f.id}>
      <div className="d-head">
        <div className="d-title">
          <span className="d-kicker">
            {f.period ? <span className="period">{f.period}</span> : <span className="period">single value</span>}
            {f.criticality === "critical" ? "Critical field" : "Supporting field"} · version {f.version}
          </span>
          <h2>{fieldName(f.field)}</h2>
          <FieldStatus f={f} />
        </div>
        <div className={`d-value${f.value === null ? " blank" : ""}`}>
          <span className="num">{display(f.value, f.unit)}</span>
          {f.value !== null && <span className="d-unit">{unitLabel(f.unit)}</span>}
        </div>
      </div>
      <div className="d-body">
        {f.source
          ? (
            <div className="d-source">
              <div className="d-source-head small">
                <span className="page-chip num">Page {f.source.page}</span>
                <span className="muted" title={f.source.file_name}>{f.source.file_name}</span>
                {f.extractors.includes("ocr") && (
                  <span className="chip warn" title="This page is a scan, read by OCR on this machine. The value stays amber until a document with a text layer prints the same figure, or a person confirms it.">
                    Read by OCR
                  </span>
                )}
              </div>
              <blockquote><Quote quote={f.source.quote} value={f.value} unit={f.unit} /></blockquote>
            </div>
          )
          : f.value === null ? null
            : <div className="d-source empty small">No location in the document for this value.</div>}
        {f.value === null && f.status !== "conflict" && <BlankGuide f={f} />}
        {f.readings?.length > 0 && (
          <Readings f={f} canChoose={me.role === "maker"} busy={review.isPending} onView={onView}
            onChoose={(reading, reason) => review.mutate({ action: "resolve", reading, reason })} />
        )}
        {(f.value !== null || f.status === "conflict" || f.created_by !== "system") && <ul className="d-checks small">
          {f.checks_failed.map((c, i) => <li key={`f${i}`} className="bad"><span className="ci">!</span>{plainCheck(c)}</li>)}
          {f.checks_passed.map((c, i) => <li key={`p${i}`} className="ok"><span className="ci">✓</span>{plainCheck(c)}</li>)}
          {f.note && <li className="info"><span className="ci">i</span>{f.note}</li>}
          {f.reason && f.created_by !== "system" && <li className="info"><span className="ci">i</span>Reason: {f.reason}</li>}
        </ul>}
      </div>
      {me.role === "maker" && !correcting && (
        <div className="rowflex d-actions">
          {f.created_by === me.name && f.status !== "corrected"
            ? <span className="small done-note">✓ You confirmed this value</span>
            : f.value !== null && <button className="btn primary accept" disabled={review.isPending}
                onClick={() => review.mutate({ action: "accept" })}>Accept as printed <kbd>A</kbd></button>}
          <button className={`btn${f.value === null ? " primary" : ""}`} onClick={() => setCorrecting(true)}>
            {f.value === null ? "Enter the value" : "Correct"} <kbd>E</kbd></button>
          <span className="spacer" />
          <span className="small muted">Next <kbd>J</kbd> · previous <kbd>K</kbd></span>
        </div>
      )}
      {me.role === "maker" && correcting && (
        <form className="correct" onSubmit={correct}>
          <label>Value as the document states it ({kindOf(f.unit) === "text" ? "text" : kindOf(f.unit) === "date"
            ? "date, YYYY-MM-DD" : unitLabel(f.unit) || "number"})
            {kindOf(f.unit) === "number"
              ? <input name="value" defaultValue={f.value ?? ""} required inputMode="decimal" pattern="-?[0-9,]*\.?[0-9]*" autoFocus />
              : kindOf(f.unit) === "date"
                ? <input name="value" type="date" defaultValue={f.value ?? ""} required autoFocus />
                : <input name="value" type="text" defaultValue={f.value ?? ""} required maxLength={500} autoFocus />}
          </label>
          <label>Reason
            <input name="reason" required minLength={10} placeholder="Offer table on page 7 prints 35" />
          </label>
          <div className="rowflex">
            <button className="btn small primary" disabled={review.isPending}>{f.value === null ? "Save the value" : "Save correction"}</button>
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
  const reading = useReading(ipoId);
  const { data, isLoading } = useQuery({ queryKey: ["fields", ipoId], queryFn: () => api.get<FieldsOut>(`/api/ipos/${ipoId}/fields`) });
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [page, setPage] = useState<{ doc: string; name: string; n: number } | null>(null);
  const [correcting, setCorrecting] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const all = useMemo(() => groupFields(data?.fields ?? []).flatMap((g) => g.items), [data]);
  const open = all.filter(needsReview);  // in screen order, so "accept" moves on to the next one below
  const test = FILTERS.find(([k]) => k === filter)![2];
  const groups = groupFields(all.filter((f) => test(f)
    && `${fieldName(f.field)} ${f.period ?? ""}`.toLowerCase().includes(query.toLowerCase())));
  const shown = groups.flatMap((g) => g.items);  // the order on screen, which J and K follow
  const auto = all.filter((f) => f.created_by === "system" && f.confidence === "GREEN").length;
  const person = all.filter((f) => f.created_by !== "system").length;
  const pct = (n: number) => `${all.length ? (100 * n) / all.length : 0}%`;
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
    const at = current ? all.indexOf(current) : -1;
    // The next value still to review; when none is left, simply the next value in the list.
    const next = open.find((f) => all.indexOf(f) > at) ?? open.find((f) => f !== current) ?? shown[shown.indexOf(current!) + 1];
    if (next) setSelected(key(next));
  };

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select") || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.repeat) return;  // a held key would act again and again
      if (e.key === "j") move(1);
      else if (e.key === "k") move(-1);
      else if (e.key === "e" && me.role === "maker") { e.preventDefault(); setCorrecting(true); }
      else if (e.key === "a" && me.role === "maker") document.querySelector<HTMLButtonElement>(".detail .btn.accept:not(:disabled)")?.click();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (isLoading) return <main className="page muted">Loading…</main>;
  if (!all.length && reading) {
    return (
      <main className="page card stack" aria-busy>
        <h3>Reading the documents…</h3>
        <p className="muted">A long prospectus takes a few minutes. The values appear here when it is done.</p>
      </main>
    );
  }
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
      <div className="review-grid">
        <aside className="queue">
          <div className="queue-head">
            <div className="q-summary">
              <div className="q-big"><span className="num">{all.length - open.length}</span>
                <span className="muted"> of {all.length} values settled</span></div>
              <div className="q-bar" role="img"
                aria-label={`${auto} verified by the checks, ${person} by a person, ${open.length} to review`}>
                <span className="b-auto" style={{ width: pct(auto) }} />
                <span className="b-person" style={{ width: pct(person) }} />
                <span className="b-open" style={{ width: pct(open.length) }} />
              </div>
              <div className="q-legend small">
                <span><i className="b-auto" />{auto} by the checks</span>
                <span><i className="b-person" />{person} by a person</span>
                <span><i className="b-open" />{open.length} to review</span>
              </div>
            </div>
            <div className="search">
              <input placeholder="Find a value" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Find a value" />
            </div>
            <div className="seg" role="tablist" aria-label="Show">
              {FILTERS.map(([k, label, fn]) => (
                <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? "on" : ""}
                  onClick={() => setFilter(k)}><span>{label}</span><span className="num">{all.filter(fn).length}</span></button>
              ))}
            </div>
          </div>
          <div className="queue-list" ref={listRef} role="listbox" aria-label="Values">
            {groups.length === 0 && <p className="small muted" style={{ padding: 16 }}>
              {filter === "open" && !query ? "Nothing left to review: every value is settled." : "Nothing matches."}</p>}
            {groups.map((g) => (
              <div key={g.field} className="group">
                <div className="group-head">
                  <span>{fieldName(g.field)}</span>
                  {g.open > 0 && <span className="chip warn">{g.open} to review</span>}
                </div>
                {g.items.map((f) => (
                  <button key={f.id} data-key={key(f)} role="option" aria-selected={f === current}
                    className={`row${f === current ? " current" : ""}${needsReview(f) ? " open" : ""}`}
                    onClick={() => { setSelected(key(f)); setCorrecting(false); }}>
                    <span className="row-period">{f.period ?? "Value"}</span>
                    <span className={`num row-value${f.value === null ? " blank" : ""}`}>{display(f.value, f.unit)}</span>
                    <StatusDot f={f} />
                  </button>
                ))}
              </div>
            ))}
          </div>
        </aside>
        <section className="work">
          <div className="work-side">
          {notice && (
            <div className={`notice ${notice.tone}`} role="status">
              <span>{notice.text}</span>
              {notice.tone === "ok" && <Link to="/learning" className="small">Learning page</Link>}
              <button className="btn small" onClick={() => setNotice(null)} aria-label="Dismiss">✕</button>
            </div>
          )}
          {current && <Detail f={current} onDone={nextOpen} correcting={correcting} setCorrecting={setCorrecting}
            viewing={page} onView={setPage} onNotice={setNotice} />}
          </div>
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
