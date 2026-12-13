import { useState } from "react";
import { Link } from "react-router-dom";

import "./landing.css";

// Figures shown in the demo card are from the Tonbo Imaging RHP (physical page numbers).
const SAMPLE = [
  { name: "Revenue from operations, FY26", value: "3,626.48", page: 334 },
  { name: "Profit after tax, FY26", value: "508.80", page: 334 },
  { name: "EPS, diluted, FY26", value: "8.88", page: 335 },
];

function DemoCard() {
  const [i, setI] = useState(0);
  const s = SAMPLE[i];
  return (
    <div className="demo" aria-label="Example: click a value to see where it came from">
      <div className="demo-bar">
        <strong>Review</strong><span className="muted">Tonbo Imaging · RHP</span>
        <span className="spacer" /><span className="chip ok">✓ 3 checks passed</span>
      </div>
      <div className="demo-body">
        <div className="demo-list">
          {SAMPLE.map((r, k) => (
            <button key={r.name} className="demo-row" aria-pressed={k === i} onClick={() => setI(k)}>
              <span>{r.name}</span><span className="num">{r.value}</span>
            </button>
          ))}
        </div>
        <div className="demo-page">
          <div className="small muted num" style={{ marginBottom: 6 }}>RHP · page {s.page}</div>
          <div className="sheet">
            <div className="ln" style={{ width: "70%" }} /><div className="ln" style={{ width: "92%" }} />
            <div className="ln" style={{ width: "84%" }} />
            <div className="src num">{s.name.split(",")[0]} … {s.value}</div>
            <div className="ln" style={{ width: "88%" }} /><div className="ln" style={{ width: "60%" }} />
            <div className="ln" style={{ width: "76%" }} />
          </div>
        </div>
      </div>
    </div>
  );
}

export function Landing() {
  return (
    <>
      <nav className="land-nav">
        <Link to="/" className="brand">Cap<span>Check</span></Link>
        <span className="spacer" />
        <a href="#how" className="small">How it works</a>
        <a href="#trust" className="small">Security</a>
        <Link to="/signin" className="btn small primary">Sign in</Link>
      </nav>

      <header className="hero">
        <div>
          <h1>No cap. <mark>Every number</mark> checked.</h1>
          <p className="lead">
            CapCheck reads an IPO offer document, ties every figure to the page and line it came from,
            recalculates what the document prints, and prepares the IPO working and policy checks for a
            maker and a checker to approve.
          </p>
          <div className="ctas">
            <Link to="/signin" className="btn primary">Open the Tonbo demo</Link>
            <a href="#how" className="btn">See how it works</a>
          </div>
        </div>
        <DemoCard />
      </header>

      <section className="section" id="how">
        <h2>AI reads, code calculates, a person decides</h2>
        <p className="muted">Each step leaves evidence a reviewer can open.</p>
        <div className="grid3">
          <div className="card stack">
            <span className="step-n">1 · Read</span>
            <h3>Every value has a source</h3>
            <p className="muted">Rules read the RHP tables and keep the page, position and quote for each value.
              A value must agree across pages and with the accounts' own totals to be marked verified.
              An AI model only double-checks row labels; it never writes a number.</p>
          </div>
          <div className="card stack">
            <span className="step-n">2 · Calculate</span>
            <h3>Exact arithmetic, shown</h3>
            <p className="muted">Market cap, P/E, growth and policy headroom are calculated in code with exact decimals,
              from verified values only. Figures the document prints are recalculated and compared.</p>
          </div>
          <div className="card stack">
            <span className="step-n">3 · Decide</span>
            <h3>Maker and checker</h3>
            <p className="muted">A maker reviews only what the checks could not settle. A different person approves
              the exact snapshot. If anything changes afterwards, the approval no longer holds.</p>
          </div>
        </div>
      </section>

      <section className="section">
        <h2>Measured, not claimed</h2>
        <p className="muted">
          Scored against a hand-built answer key for the Tonbo Imaging RHP and price band advertisement.
          These documents were used while building the extractor; a new, unseen RHP has not been scored yet.
        </p>
        <div className="grid3">
          <div className="card"><div className="stat num">104 / 104</div><p className="muted">values extracted correctly</p></div>
          <div className="card"><div className="stat num">0</div><p className="muted">silent errors (a wrong value marked verified)</p></div>
          <div className="card"><div className="stat num">20 / 20</div><p className="muted">Excel formulas that agree with the engine on reconciliation</p></div>
        </div>
      </section>

      <div className="band" id="trust">
        <section className="section">
          <h2>Built for a bank's controls</h2>
          <p className="muted">Designed to align with RBI guidance on IT governance and model risk; not a certification.</p>
          <div className="grid3">
            <div className="card stack"><h3>Data stays where it should</h3>
              <p className="muted">Confidential and internal documents are only ever processed by a local model.
                AI can be switched off entirely; the rules and calculations still work.</p></div>
            <div className="card stack"><h3>Nothing is overwritten</h3>
              <p className="muted">Evidence is append-only in the database. Every action goes into a hash-chained
                audit log that can be verified at any time.</p></div>
            <div className="card stack"><h3>Four eyes, enforced</h3>
              <p className="muted">Roles are checked on every request, and the database itself refuses an approval
                by the person who prepared the work.</p></div>
          </div>
        </section>
      </div>

      <footer className="foot">
        <span>CapCheck IPO · prototype for the AUreka hackathon</span>
        <span>Decision support for an investment committee; not investment advice.</span>
      </footer>
    </>
  );
}
