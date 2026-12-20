import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { useOtherDemoAccount, useSignOut } from "../auth";
import type { AiMode, Me } from "../types";

const AI_LABEL: Record<AiMode["ai_mode"], string> = {
  remote: "AI: public documents may use the remote model",
  local_only: "AI: local model only",
  deterministic_only: "AI: off (rules only)",
};

export function AiBadge() {
  const { data } = useQuery({ queryKey: ["ai-mode"], queryFn: () => api.get<AiMode>("/api/ai-mode") });
  if (!data) return null;
  return (
    <span className="chip" title="Confidential and internal documents never leave the local network.">
      {AI_LABEL[data.ai_mode]}
    </span>
  );
}

export function Shell({ me, children }: { me: Me; children: ReactNode }) {
  const signOut = useSignOut();
  const other = useOtherDemoAccount(me);
  return (
    <div className="app">
      <header className="topbar">
        <Link to="/ipos" className="brand">Cap<span>Check</span></Link>
        <Link to="/ipos" className="small muted">IPOs</Link>
        <Link to="/quick" className="small muted">Quick check</Link>
        <Link to="/learning" className="small muted">Learning</Link>
        <div className="spacer" />
        <AiBadge />
        <span className="chip" title="Signed-in user and role">{me.name} · {me.role}</span>
        {other && <button className="btn small" onClick={other.open}>Switch to {other.role}</button>}
        <button className="btn small" onClick={signOut}>Sign out</button>
      </header>
      <div className="app-body">{children}</div>
    </div>
  );
}
