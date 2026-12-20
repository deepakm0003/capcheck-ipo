import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { api, ApiError } from "../api";
import type { Me } from "../types";
import "./signin.css";

const ROLE_TEXT: Record<string, [string, string]> = {
  maker: ["Analyst (maker)", "Uploads the offer documents, reviews the values the checks could not settle, and submits the IPO for approval."],
  checker: ["Checker", "Opens a submitted IPO, sees exactly what the maker reviewed, and approves it or returns it with a reason."],
};

export function SignIn() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const demo = useQuery({ queryKey: ["demo-accounts"], queryFn: () => api.get<Me[]>("/api/auth/demo") });
  const hasDemo = (demo.data?.length ?? 0) > 0;
  const [showForm, setShowForm] = useState(false);

  function done(me: Me) {
    qc.setQueryData(["me"], me);
    const next = params.get("next");
    navigate(next && next.startsWith("/") && !next.startsWith("//") ? next : "/ipos", { replace: true });
  }

  async function run(key: string, call: () => Promise<Me>) {
    setBusy(key);
    setError(null);
    try {
      done(await call());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't reach the server. Try again.");
    } finally {
      setBusy(null);
    }
  }

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    run("form", () => api.post<Me>("/api/auth/login", {
      username: String(form.get("username") ?? ""), password: String(form.get("password") ?? ""),
    }));
  }

  return (
    <div className="signin">
      <aside className="signin-side">
        <Link to="/" className="brand">Cap<span>Check</span></Link>
        <div className="side-copy">
          <h2>Two people, one decision</h2>
          <p>CapCheck records who prepared each IPO and who approved it. The person who prepared the work
            cannot approve it, so every sign-in has a role.</p>
        </div>
        <div className="handoff" aria-hidden>
          <div className="who"><span className="avatar">M</span><span>Maker prepares</span></div>
          <div className="wire"><span className="packet">IPO</span></div>
          <div className="who"><span className="avatar dark">C</span><span>Checker approves</span></div>
        </div>
        <p className="side-foot">Every sign-in and every action is written to a hash-chained audit log.</p>
      </aside>

      <main className="signin-main">
        <div className="signin-box">
          <h1>Sign in</h1>
          {hasDemo && (
            <>
              <p className="muted">No password needed on this demonstration site. Start as the analyst; you can switch to the
                checker at any time from the top bar.</p>
              <div className="demo-accounts">
                {demo.data!.map((a, k) => {
                  const [title, text] = ROLE_TEXT[a.role] ?? [a.role, ""];
                  return (
                    <button key={a.name} className="account" disabled={busy !== null}
                      style={{ animationDelay: `${k * 90}ms` }}
                      onClick={() => run(a.name, () => api.post<Me>("/api/auth/demo", { username: a.name }))}>
                      <span className={`avatar${a.role === "checker" ? " dark" : ""}`}>{a.role === "maker" ? "M" : "C"}</span>
                      <span className="account-text">
                        <strong>{title}</strong>
                        <span className="small muted">{text}</span>
                        <span className="small num">{a.name}</span>
                      </span>
                      <span className="go" aria-hidden>{busy === a.name ? "…" : "→"}</span>
                    </button>
                  );
                })}
              </div>
              <section className="try" aria-labelledby="try-title">
                <h2 id="try-title">What to try</h2>
                <ol>
                  <li><b>As the analyst:</b> open an IPO, then Review values. Click a value to see the page it was read from.</li>
                  <li>Open Policy checks for the rules and the headroom, then IC note for the draft note.</li>
                  <li>Press Submit for approval. If critical values are open, settle them or give a reason.</li>
                  <li><b>Switch to checker</b> and approve it, or return it with a reason.</li>
                  <li>Download the Excel working and the Word note. Both state the approval status.</li>
                </ol>
                <p className="small muted">Everyone who visits shares this site, so an IPO may already be approved: change an
                  analyst input to submit it again, or start a new IPO with your own offer document. Upload public
                  documents only. Each visit is recorded in the audit log as a demo sign-in.</p>
              </section>
              <button className="linkish small" onClick={() => setShowForm((s) => !s)} aria-expanded={showForm}>
                {showForm ? "Hide" : "Sign in with a password instead"}
              </button>
            </>
          )}
          {(!hasDemo || showForm) && (
            <form className="stack signin-form" onSubmit={submit}>
              <label>User name<input name="username" autoComplete="username" required autoFocus={!hasDemo} /></label>
              <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
              <button className="btn primary" disabled={busy !== null} style={{ justifyContent: "center" }}>
                {busy === "form" ? "Signing in…" : "Sign in"}
              </button>
              <p className="small muted">Five wrong passwords lock the name for 15 minutes.</p>
            </form>
          )}
          {error && <p className="error" role="alert">{error}</p>}
        </div>
      </main>
    </div>
  );
}
