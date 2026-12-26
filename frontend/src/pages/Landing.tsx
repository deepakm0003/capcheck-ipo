import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { CountUp, reducedMotion, useReveal } from "../motion";
import "./landing.css";

// Tonbo Imaging RHP, restated consolidated P&L for FY26 (INR million; EPS in INR), physical page 334-335.
// Values from the hand-built answer key (backend/eval/answer_keys/tonbo_rhp.yaml).
const ROWS = [
  { label: "Revenue from operations", v: "3,626.48", why: "matches p.85" },
  { label: "Other income", v: "72.91", why: "adds to total" },
  { label: "Total income", v: "3,699.39", why: "sum checks" },
  { label: "Total expenses", v: "2,999.80", why: "totals check" },
  { label: "Profit before tax", v: "699.59", why: "2 pages agree" },
  { label: "Profit after tax", v: "508.80", why: "2 pages agree" },
];

// RHPs scored against a hand-built answer key (public documents filed with SEBI).
const RUN_ON = ["Tonbo Imaging", "Gujarat Victory Forgings", "Encube Ethicals", "Svatantra Microfin",
  "Jindal Supreme", "Molbio Diagnostics", "Carlsberg India", "Krishna Buildspace",
  "Atomberg Technologies", "Sagar Defence"];

const d = (ms: number) => ({ "--d": `${ms}ms` }) as React.CSSProperties;

/** The hero: a page of the RHP being read row by row, each value landing in the working with its proof. */
function Trace() {
  const still = reducedMotion();
  const [step, setStep] = useState(still ? ROWS.length + 2 : 0);
  useEffect(() => {
    if (still) return;
    const t = window.setTimeout(() => setStep((s) => (s >= ROWS.length + 3 ? 0 : s + 1)), step === 0 ? 700 : 1300);
    return () => window.clearTimeout(t);
  }, [step, still]);
  const found = Math.min(step, ROWS.length);
  const active = step >= 1 && step <= ROWS.length ? step - 1 : -1;

  return (
    <div className="trace rise" style={d(250)} aria-label="Example: CapCheck reading the Tonbo Imaging RHP">
      <div className="trace-bar">
        <span className="dots" aria-hidden><i /><i /><i /></span>
        <span className="small"><strong>Tonbo Imaging</strong> <span className="muted">· RHP · 554 pages</span></span>
        <span className="spacer" />
        <span className={`chip ${found === ROWS.length ? "ok" : "warn"}`}>
          {found === ROWS.length ? "✓ verified" : <><span className="spin" aria-hidden /> reading</>}
        </span>
      </div>
      <div className="trace-body">
        <div className="trace-doc">
          <div className="small dim num">page 334 of 554</div>
          <div className="rhp-page on-paper">
            <div className="pg-title">Restated Consolidated Statement of Profit and Loss</div>
            <div className="pg-cap">(₹ in million) · year ended March 31, 2026</div>
            {ROWS.map((r, k) => (
              <div key={r.label} className={`pg-row${k === active ? " scan-on" : ""}${k < found ? " got" : ""}`}>
                <span>{r.label}</span><span className="num">{r.v}</span>
              </div>
            ))}
            <div className="pg-lines"><i style={{ width: "92%" }} /><i style={{ width: "78%" }} /><i style={{ width: "85%" }} /></div>
          </div>
        </div>
        <div className="trace-out">
          <div className="small dim">IPO working</div>
          <ul className="got-list">
            {ROWS.slice(0, found).map((r) => (
              <li key={r.label}>
                <span className="ok-dot" aria-hidden>✓</span>
                <span className="got-text">
                  <span>{r.label}</span>
                  <span className="got-sub"><span className="dim small">p.334 · {r.why}</span><span className="num got-v">{r.v}</span></span>
                </span>
              </li>
            ))}
            {found < ROWS.length && <li className="ghost"><span /><span /></li>}
          </ul>
          <div className={`after${step > ROWS.length ? " show" : ""}`}>
            <span className="pill"><b className="num">9</b> policy checks run</span>
            <span className="pill"><b>IC note</b> drafted</span>
          </div>
        </div>
      </div>
    </div>
  );
}

export function Landing() {
  const root = useReveal<HTMLDivElement>();
  return (
    <div ref={root} className="landing">
      <div className="aurora" aria-hidden><i /><i /><i /></div>
      <nav className="land-nav">
        <Link to="/" className="brand">Cap<span>Check</span></Link>
        <span className="spacer" />
        <a href="#how" className="small nav-link">How it works</a>
        <a href="#outputs" className="small nav-link">What you get</a>
        <a href="#trust" className="small nav-link">Security</a>
        <Link to="/signin" className="btn small primary">Open the demo</Link>
      </nav>

      <header className="hero">
        <div className="hero-text">
          <span className="eyebrow rise" style={d(0)}>
            <span className="pulse" aria-hidden /> IPO note and investment working, prepared from the RHP
          </span>
          <h1 className="rise" style={d(70)}>Every IPO number, <span className="grad">proven.</span></h1>
          <p className="lead rise" style={d(150)}>
            CapCheck reads the offer document, pulls out every figure with the page and line it came from,
            recalculates it, runs the bank's investment rules and drafts the committee note. A person approves only
            what the checks could not settle.
          </p>
          <div className="ctas rise" style={d(230)}>
            <Link to="/signin" className="btn primary big lift">Open the live demo <span aria-hidden>→</span></Link>
            <a href="#how" className="btn big lift">See how it works</a>
          </div>
        </div>
        <Trace />
      </header>

      <section className="metrics">
        {[
          { n: <CountUp value={554} />, l: "pages of the Tonbo RHP read" },
          { n: <>~<CountUp value={30} /> s</>, l: "to read all five Tonbo documents" },
          { n: <CountUp value={0} />, l: "wrong values marked verified, on 103 IPOs" },
          { n: <CountUp value={9} />, l: "investment policy checks, with headroom" },
        ].map((m, k) => (
          <div key={k} className="metric" data-reveal style={d(k * 90)}>
            <span className="metric-n">{m.n}</span><span className="small muted">{m.l}</span>
          </div>
        ))}
      </section>

      <div className="marquee" aria-label={`RHPs CapCheck has been run on: ${RUN_ON.join(", ")}`}>
        <span className="marquee-label small">Run on RHPs filed with SEBI</span>
        <div className="marquee-window" aria-hidden>
          <div className="marquee-track">
            {[...RUN_ON, ...RUN_ON].map((n, k) => <span key={k} className="marquee-item">{n}</span>)}
          </div>
        </div>
      </div>

      <section className="section">
        <div className="vs">
          <div className="vs-card before" data-reveal>
            <span className="tag">Today</span>
            <h3>An analyst reads 500 pages by hand</h3>
            <ul>
              <li>Finds each figure, types it into Excel</li>
              <li>Rebuilds the formulas for every IPO</li>
              <li>Checks the bank's rules one by one</li>
              <li>Writes the committee note from scratch</li>
              <li>A typo is found late, or not at all</li>
            </ul>
          </div>
          <div className="vs-arrow" data-reveal style={d(120)} aria-hidden>→</div>
          <div className="vs-card after-card" data-reveal style={d(200)}>
            <span className="tag hl">With CapCheck</span>
            <h3>The analyst reviews what needs a person</h3>
            <ul>
              <li>Every figure read, with its page and line</li>
              <li>Checked against other pages and the totals</li>
              <li>Working built with live, exact formulas</li>
              <li>Policy checks run, with headroom shown</li>
              <li>Draft note where every number opens its proof</li>
            </ul>
          </div>
        </div>
      </section>

      <section className="section" id="how">
        <h2 data-reveal>AI reads, code calculates, a person decides</h2>
        <p className="muted" data-reveal>Each step leaves evidence a reviewer can open.</p>
        <div className="steps4">
          <div className="steps-line" data-reveal aria-hidden><span /></div>
          {[
            ["Upload", "The RHP and price band ad. Active content is stripped; the original is never shown."],
            ["Read and cite", "Rules read the tables and keep the page, position and quote of every value."],
            ["Check and calculate", "A value is verified only if it agrees across pages and with the totals. Ratios are exact decimals."],
            ["Approve", "A maker reviews what is left. A different person approves the exact snapshot."],
          ].map(([h, p], k) => (
            <div key={h} className="step4" data-reveal style={d(k * 130)}>
              <span className="step-dot">{k + 1}</span>
              <h3>{h}</h3>
              <p className="muted small">{p}</p>
            </div>
          ))}
        </div>
        <p className="small muted ai-note" data-reveal>An AI model only double-checks row labels. It never writes a
          number, and it can be switched off; the rules and calculations still work.</p>
      </section>

      <section className="section" id="outputs">
        <h2 data-reveal>What lands on the analyst's desk</h2>
        <div className="grid3">
          <div className="out card lift" data-reveal style={d(0)}>
            <div className="mock sheet-mock" aria-hidden>
              {Array.from({ length: 18 }).map((_, k) => <i key={k} className={k % 6 === 5 ? "f" : ""} />)}
            </div>
            <h3>IPO working in Excel</h3>
            <p className="muted small">Live formulas, not pasted numbers. Each input cell names its page.</p>
          </div>
          <div className="out card lift" data-reveal style={d(120)}>
            <div className="mock checks-mock" aria-hidden>
              {["Market cap", "3-year profit", "Free float", "Holding limit"].map((c, k) => (
                <div key={c} style={d(400 + k * 150)}><span className="ok-dot">✓</span>{c}<em /></div>
              ))}
            </div>
            <h3>"Policy checks"</h3>
            <p className="muted small">Each policy rule passes or fails, with how much room is left and why.</p>
          </div>
          <div className="out card lift" data-reveal style={d(240)}>
            <div className="mock note-mock on-paper" aria-hidden>
              <i style={{ width: "70%" }} /><p>Revenue fell to <b>3,626.48</b> in FY26 from <u>4,690.80</u></p>
              <i style={{ width: "90%" }} /><i style={{ width: "60%" }} />
            </div>
            <h3>Investment committee note</h3>
            <p className="muted small">Every figure is clickable: it opens the page it came from or its calculation.</p>
          </div>
        </div>
      </section>

      <section className="section">
        <h2 data-reveal>Measured, not claimed</h2>
        <p className="muted" data-reveal>
          Scored in December 2026 against written answer keys for 103 IPOs, 68 of them SME: 8,900 answers. A new
          layout is harder, so first runs are reported too. On the latest 10 SME prospectuses CapCheck had never seen,
          84.2% of the mandatory fields were read correctly and 70.9% of all values were verified
          automatically. 29 wrong values were marked verified in that run, 26 of them in one file that prints two
          sets of accounts. The causes are fixed.
        </p>
        <div className="grid3">
          <div className="card stat-card lift" data-reveal style={d(0)}>
            <div className="stat"><CountUp value={8326} /><span className="dim"> / 8,900</span></div>
            <p className="muted">answers read correctly and verified automatically today, across all 103 IPOs</p>
          </div>
          <div className="card stat-card lift" data-reveal style={d(120)}>
            <div className="stat"><CountUp value={0} /><span className="dim"> / 8,326</span></div>
            <p className="muted">of those verified values are wrong</p>
          </div>
          <div className="card stat-card lift" data-reveal style={d(240)}>
            <div className="stat"><CountUp value={29} /><span className="dim"> / 593</span></div>
            <p className="muted">verified values were wrong on the latest 10 prospectuses it had never seen, since fixed</p>
          </div>
        </div>
      </section>

      <section className="section" id="trust">
        <h2 data-reveal>Built for a bank's controls</h2>
        <p className="muted" data-reveal>Designed to align with RBI guidance on IT governance and model risk; not a
          certification.</p>
        <div className="grid3">
          {[
            ["Data stays where it should", "Confidential and internal documents are only ever processed by a local model. AI can be switched off entirely."],
            ["Nothing is overwritten", "Evidence is append-only. Every action goes into a hash-chained audit log that can be verified at any time."],
            ["Four eyes, enforced", "Roles are checked on every request, and the database refuses an approval by the person who prepared the work."],
          ].map(([h, p], k) => (
            <div key={h} className="card stack lift trust-card" data-reveal style={d(k * 120)}>
              <span className="lock" aria-hidden />
              <h3>{h}</h3><p className="muted">{p}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="cta-end" data-reveal>
        <h2>See it on a real RHP</h2>
        <p className="muted">Open the Tonbo Imaging demo as the analyst who prepares it, or as the checker who
          approves it. One click, no password.</p>
        <Link to="/signin" className="btn primary big lift">Open the live demo <span aria-hidden>→</span></Link>
      </section>

      <footer className="foot">
        <span>CapCheck IPO · prototype for the AUreka hackathon</span>
        <span className="spacer" />
        <span>Decision support for an investment committee; not investment advice.</span>
      </footer>
    </div>
  );
}
