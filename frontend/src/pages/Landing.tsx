import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { CountUp, reducedMotion, useReveal } from "../motion";
import "./landing.css";

// Figures shown in the demo card are from the Tonbo Imaging RHP (physical page numbers).
const SAMPLE = [
  { name: "Revenue from operations, FY26", value: "3,626.48", page: 334, also: "page 85 agrees" },
  { name: "Profit after tax, FY26", value: "508.80", page: 334, also: "page 85 agrees" },
  { name: "EPS, diluted, FY26", value: "8.88", page: 335, also: "matches profit ÷ shares" },
];

// RHPs CapCheck has been run on (public documents filed with SEBI).
const RUN_ON = ["Tonbo Imaging", "Atomberg Technologies", "Gujarat Victory Forgings", "Svatantra Microfin",
  "Encube Ethicals"];

function DemoCard() {
  const [i, setI] = useState(0);
  const [checked, setChecked] = useState<Set<number>>(new Set([0]));
  const [auto, setAuto] = useState(() => !reducedMotion());
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (!auto || paused) return;
    const t = window.setTimeout(() => {
      const next = (i + 1) % SAMPLE.length;
      setI(next);
      setChecked((c) => new Set(c).add(next));
    }, 3200);
    return () => window.clearTimeout(t);
  }, [i, auto, paused]);

  const s = SAMPLE[i];
  return (
    <div className="demo rise" style={{ "--d": "260ms" } as React.CSSProperties}
      aria-label="Example: click a value to see where it came from"
      onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}>
      <div className="demo-bar">
        <span className="dots" aria-hidden><i /><i /><i /></span>
        <strong>Review</strong><span className="muted">Tonbo Imaging · RHP</span>
        <span className="spacer" />
        <span className={`chip ${checked.size === SAMPLE.length ? "ok" : "warn"} tick-chip`} key={checked.size}>
          ✓ {checked.size} of {SAMPLE.length} checked
        </span>
      </div>
      <div className="demo-body">
        <div className="demo-list">
          {SAMPLE.map((r, k) => (
            <button key={r.name} className="demo-row" aria-pressed={k === i}
              onClick={() => { setAuto(false); setI(k); setChecked((c) => new Set(c).add(k)); }}>
              <span className={`tick${checked.has(k) ? " on" : ""}`} aria-hidden>✓</span>
              <span className="grow">{r.name}</span><span className="num">{r.value}</span>
            </button>
          ))}
          <div className="demo-why" key={`why-${i}`}>
            <span className="small muted">Why it is marked verified</span>
            <span className="small">Printed on page {s.page} · {s.also}</span>
          </div>
        </div>
        <div className="demo-page">
          <div className="small muted num" style={{ marginBottom: 6 }}>RHP · page {s.page}</div>
          <div className="sheet" key={i}>
            <div className="scan" aria-hidden />
            <div className="ln" style={{ width: "70%" }} /><div className="ln" style={{ width: "92%" }} />
            <div className="ln" style={{ width: "84%" }} />
            <div className="src num">{s.name.split(",")[0]} … {s.value}</div>
            <div className="ln" style={{ width: "88%" }} /><div className="ln" style={{ width: "60%" }} />
            <div className="ln" style={{ width: "76%" }} /><div className="ln" style={{ width: "50%" }} />
          </div>
        </div>
      </div>
      {auto && <div className="demo-progress" key={`p-${i}`} data-paused={paused} aria-hidden />}
    </div>
  );
}

export function Landing() {
  const root = useReveal<HTMLDivElement>();
  return (
    <div ref={root} className="landing">
      <nav className="land-nav">
        <Link to="/" className="brand">Cap<span>Check</span></Link>
        <span className="spacer" />
        <a href="#how" className="small nav-link">How it works</a>
        <a href="#trust" className="small nav-link">Security</a>
        <Link to="/signin" className="btn small primary">Sign in</Link>
      </nav>

      <header className="hero">
        <div className="hero-glow" aria-hidden />
        <div>
          <span className="eyebrow rise" style={{ "--d": "0ms" } as React.CSSProperties}>
            <span className="pulse" aria-hidden /> IPO note and investment working, prepared from the RHP
          </span>
          <h1 className="rise" style={{ "--d": "60ms" } as React.CSSProperties}>
            No cap. <mark className="sweep">Every number</mark> checked.
          </h1>
          <p className="lead rise" style={{ "--d": "140ms" } as React.CSSProperties}>
            CapCheck reads an IPO offer document, ties every figure to the page and line it came from,
            recalculates what the document prints, and prepares the IPO working and policy checks for a
            maker and a checker to approve.
          </p>
          <div className="ctas rise" style={{ "--d": "220ms" } as React.CSSProperties}>
            <Link to="/signin" className="btn primary lift">Open the Tonbo demo <span aria-hidden>→</span></Link>
            <a href="#how" className="btn lift">See how it works</a>
          </div>
        </div>
        <DemoCard />
      </header>

      <div className="marquee" aria-label={`RHPs CapCheck has been run on: ${RUN_ON.join(", ")}`}>
        <span className="marquee-label small">Run on RHPs filed with SEBI</span>
        <div className="marquee-window" aria-hidden>
          <div className="marquee-track">
            {[...RUN_ON, ...RUN_ON].map((n, k) => <span key={k} className="marquee-item">{n}</span>)}
          </div>
        </div>
      </div>

      <section className="section" id="how">
        <h2 data-reveal>AI reads, code calculates, a person decides</h2>
        <p className="muted" data-reveal>Each step leaves evidence a reviewer can open.</p>
        <div className="flow" data-reveal aria-hidden><span /></div>
        <div className="grid3">
          {[
            ["1 · Read", "Every value has a source",
              "Rules read the RHP tables and keep the page, position and quote for each value. A value must agree across pages and with the accounts' own totals to be marked verified. An AI model only double-checks row labels; it never writes a number."],
            ["2 · Calculate", "Exact arithmetic, shown",
              "Market cap, P/E, growth and policy headroom are calculated in code with exact decimals, from verified values only. Figures the document prints are recalculated and compared."],
            ["3 · Decide", "Maker and checker",
              "A maker reviews only what the checks could not settle. A different person approves the exact snapshot. If anything changes afterwards, the approval no longer holds."],
          ].map(([n, h, p], k) => (
            <div key={n} className="card stack lift" data-reveal style={{ "--d": `${k * 120}ms` } as React.CSSProperties}>
              <span className="step-n"><span className="step-dot">{k + 1}</span>{n.split(" · ")[1]}</span>
              <h3>{h}</h3>
              <p className="muted">{p}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="section">
        <h2 data-reveal>Measured, not claimed</h2>
        <p className="muted" data-reveal>
          Scored against a hand-built answer key for the Tonbo Imaging RHP and price band advertisement.
          It was then run on four more RHPs filed in late 2026; every value it marked verified there was checked by
          hand against the page. All five were used to improve the extractor, so none of them is a blind test.
        </p>
        <div className="grid3">
          <div className="card lift" data-reveal style={{ "--d": "0ms" } as React.CSSProperties}>
            <div className="stat"><CountUp value={104} /> / 104</div>
            <p className="muted">Tonbo values extracted correctly or sent to a person</p>
          </div>
          <div className="card lift" data-reveal style={{ "--d": "120ms" } as React.CSSProperties}>
            <div className="stat"><CountUp value={0} /></div>
            <p className="muted">wrong values marked verified, across all five RHPs</p>
          </div>
          <div className="card lift" data-reveal style={{ "--d": "240ms" } as React.CSSProperties}>
            <div className="stat"><CountUp value={20} /> / 20</div>
            <p className="muted">Excel formulas that agree with the engine on reconciliation</p>
          </div>
        </div>
      </section>

      <div className="band" id="trust">
        <section className="section">
          <h2 data-reveal>Built for a bank's controls</h2>
          <p className="muted" data-reveal>Designed to align with RBI guidance on IT governance and model risk; not a
            certification.</p>
          <div className="grid3">
            {[
              ["Data stays where it should", "Confidential and internal documents are only ever processed by a local model. AI can be switched off entirely; the rules and calculations still work."],
              ["Nothing is overwritten", "Evidence is append-only in the database. Every action goes into a hash-chained audit log that can be verified at any time."],
              ["Four eyes, enforced", "Roles are checked on every request, and the database itself refuses an approval by the person who prepared the work."],
            ].map(([h, p], k) => (
              <div key={h} className="card stack lift" data-reveal style={{ "--d": `${k * 120}ms` } as React.CSSProperties}>
                <h3>{h}</h3><p className="muted">{p}</p>
              </div>
            ))}
          </div>
        </section>
      </div>

      <section className="section cta-end" data-reveal>
        <h2>See it on a real RHP</h2>
        <p className="muted">Open the Tonbo Imaging demo as the analyst who prepares it, or as the checker who
          approves it.</p>
        <Link to="/signin" className="btn primary lift">Open the demo <span aria-hidden>→</span></Link>
      </section>

      <footer className="foot">
        <span>CapCheck IPO · prototype for the AUreka hackathon</span>
        <span>Decision support for an investment committee; not investment advice.</span>
      </footer>
    </div>
  );
}
