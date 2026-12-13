import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, ApiError } from "../api";
import { useUser } from "../auth";
import type { Ipo } from "../types";

export function IpoList() {
  const me = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { data: ipos, isLoading } = useQuery({ queryKey: ["ipos"], queryFn: () => api.get<Ipo[]>("/api/ipos") });
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: (issuer_name: string) => api.post<Ipo>("/api/ipos", { issuer_name }),
    onSuccess: (ipo) => {
      qc.invalidateQueries({ queryKey: ["ipos"] });
      navigate(`/ipos/${ipo.id}/documents`);
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (name.trim().length >= 2) create.mutate(name.trim());
  }

  return (
    <main className="page stack" style={{ gap: 24 }}>
      <div className="rowflex">
        <h1 style={{ fontSize: 26 }}>IPOs</h1>
        <span className="spacer" />
      </div>

      {me.role === "maker" && (
        <form className="card rowflex" onSubmit={submit} style={{ alignItems: "end" }}>
          <label style={{ flex: 1 }}>Issuer name
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Tonbo Imaging India Limited"
              maxLength={300} />
          </label>
          <button className="btn primary" disabled={create.isPending || name.trim().length < 2}>Start an IPO</button>
          {create.error && <p className="error">{(create.error as ApiError).message}</p>}
        </form>
      )}

      {isLoading && <p className="muted">Loading…</p>}
      {ipos && ipos.length === 0 && (
        <div className="card stack">
          <h3>No IPOs yet</h3>
          <p className="muted">{me.role === "maker" ? "Start one above, then upload its offer documents."
            : "A maker starts an IPO and uploads its documents; it appears here for you to check."}</p>
        </div>
      )}
      <div className="stack">
        {ipos?.map((ipo) => (
          <Link key={ipo.id} to={`/ipos/${ipo.id}/review`} className="card rowflex" style={{ textDecoration: "none" }}>
            <div className="stack" style={{ gap: 2 }}>
              <strong style={{ fontSize: 17 }}>{ipo.issuer_name}</strong>
              <span className="small muted">{ipo.board === "sme" ? "SME" : "Mainboard"} · started by {ipo.created_by}</span>
            </div>
            <span className="spacer" />
            <span className="small">Open →</span>
          </Link>
        ))}
      </div>
    </main>
  );
}
