import type { ICNote } from "../types";

type Bar = { name: string; text: string; value: number; ref: string | null };
type Pick = (id: string) => void;

/** The rows of the note's own tables, so a chart never shows a figure the note does not state. */
function table(note: ICNote, section: string, first?: string) {
  const blocks = note.sections.find((s) => s.id === section)?.blocks ?? [];
  for (const b of blocks) if (b.kind === "table" && (first === undefined || b.columns[0] === first)) return b;
  return null;
}

function bar(note: ICNote, name: string, cell: { text?: string | null; ref?: string | null } | null | undefined): Bar | null {
  const text = cell ? (cell.ref ? note.refs[cell.ref].display : cell.text ?? "") : "";
  const value = Number(text.replace(/,/g, "").replace("−", "-"));
  return text && Number.isFinite(value) ? { name, text, value, ref: cell?.ref ?? null } : null;
}

const PANELS = [["Revenue from operations", "Revenue"], ["Profit after tax", "Profit after tax"],
  ["Cash from operations", "Cash from operations"]] as const;

/** Revenue, profit and cash by full year, each on its own scale because they differ in size. */
export function PerformanceChart({ note, onPick }: { note: ICNote; onPick: Pick }) {
  const t = table(note, "financials");
  if (!t) return null;
  const panels = PANELS.flatMap(([start, title]) => {
    const row = t.rows.find((r) => r.label.startsWith(start));
    const bars = (row?.cells ?? []).flatMap((c, i) => {
      const period = t.columns[i + 1] ?? "";
      const b = period.startsWith("FY") ? bar(note, period, c) : null; // a part year would look like a fall
      return b ? [b] : [];
    });
    return bars.length >= 2 ? [{ title, bars }] : [];
  });
  if (!panels.length) return null;
  return (
    <div className="nc-row">
      {panels.map(({ title, bars }) => {
        const high = Math.max(0, ...bars.map((b) => b.value));
        const low = Math.min(0, ...bars.map((b) => b.value));
        const span = high - low || 1;
        const zero = (high / span) * 100;
        return (
          <figure key={title} className="nc-panel">
            <figcaption>{title}, ₹ crore</figcaption>
            <div className="nc-plot">
              <div className="nc-zero" style={{ top: `${zero}%` }} />
              {bars.map((b) => {
                const size = (Math.abs(b.value) / span) * 100;
                const up = b.value >= 0;
                return (
                  <button key={b.name} type="button" className="nc-col" onClick={() => b.ref && onPick(b.ref)}
                    title={`${title}, ${b.name}: ₹${b.text} crore. Click for the source.`}>
                    <span className={`nc-bar${up ? "" : " down"}`} style={{ top: `${up ? zero - size : zero}%`, height: `${size}%` }}>
                      <span className="nc-value">{b.text}</span>
                    </span>
                  </button>
                );
              })}
            </div>
            <div className="nc-names">{bars.map((b) => <span key={b.name}>{b.name}</span>)}</div>
          </figure>
        );
      })}
    </div>
  );
}

/** P/E of this issue beside its listed peers, with the peer median as a line. */
export function PeerChart({ note, onPick }: { note: ICNote; onPick: Pick }) {
  const t = table(note, "valuation", "Listed peers");
  const at = t ? t.columns.indexOf("P/E (x)") - 1 : -1;
  if (!t || at < 0) return null;
  const all = t.rows.flatMap((r) => { const b = bar(note, r.label, r.cells[at]); return b && b.value > 0 ? [b] : []; });
  const median = all.find((b) => b.name === "Peer median");
  const bars = all.filter((b) => b !== median).slice(0, 7);
  if (bars.length < 3 || !bars[0].name.endsWith("(this issue)")) return null;
  const top = Math.max(...bars.map((b) => b.value));
  return (
    <figure className="nc-peers">
      <figcaption>Price to earnings (x), at the cap price{median && <span> · line: peer median {median.text}</span>}</figcaption>
      {bars.map((b, i) => (
        <button key={b.name} type="button" className="nc-peer" onClick={() => b.ref && onPick(b.ref)}
          title={`${b.name}: ${b.text}x. Click for the source.`}>
          <span className="nc-name">{b.name.replace(" Limited", "")}</span>
          <span className="nc-track">
            <span className={`nc-fill${i === 0 ? " own" : ""}`} style={{ width: `${(b.value / top) * 100}%` }} />
            {median && <span className="nc-median" style={{ left: `${(median.value / top) * 100}%` }} />}
          </span>
          <span className="nc-value">{b.text}</span>
        </button>
      ))}
    </figure>
  );
}
