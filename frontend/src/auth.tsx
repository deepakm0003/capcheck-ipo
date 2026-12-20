import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";

import { api, ApiError } from "./api";
import { Shell } from "./components/Shell";
import type { Me } from "./types";

export function useMe() {
  return useQuery<Me | null>({
    queryKey: ["me"],
    queryFn: async () => {
      try {
        return await api.get<Me>("/api/auth/me");
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        throw e;
      }
    },
    staleTime: 60_000,
  });
}

const UserContext = createContext<Me | null>(null);

export function useUser(): Me {
  const me = useContext(UserContext);
  if (!me) throw new Error("useUser outside a signed-in page");
  return me;
}

export function useSignOut() {
  const qc = useQueryClient();
  return async () => {
    await api.post("/api/auth/logout").catch(() => undefined);
    qc.clear();
    window.location.assign("/");
  };
}

/** On a demonstration site, the other one-click account, so one person can try both sides.
 * Null everywhere else. The server lists the accounts and records every switch as a demo sign-in. */
export function useOtherDemoAccount(me: Me) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["demo-accounts"], queryFn: () => api.get<Me[]>("/api/auth/demo"), staleTime: Infinity });
  const other = data?.some((a) => a.name === me.name) ? data.find((a) => a.role !== me.role) : undefined;
  if (!other) return null;
  return {
    role: other.role,
    open: async () => {
      try {
        await api.post("/api/auth/demo", { username: other.name });
      } catch {
        window.location.assign("/signin"); // the account is no longer offered, or the server is restarting
        return;
      }
      qc.clear();
      window.location.reload();
    },
  };
}

/** Pages behind sign-in. Sends visitors to /signin and brings them back afterwards. */
export function RequireUser() {
  const { data: me, isLoading } = useMe();
  const location = useLocation();
  if (isLoading) return <div className="page muted">Loading…</div>;
  if (!me) return <Navigate to={`/signin?next=${encodeURIComponent(location.pathname)}`} replace />;
  return (
    <UserContext.Provider value={me}>
      <Shell me={me}>
        <Outlet />
      </Shell>
    </UserContext.Provider>
  );
}
