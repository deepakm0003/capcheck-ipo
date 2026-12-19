import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api } from "./api";
import type { Job } from "./types";

/** True while this IPO's documents are being read. When the reading ends, every figure is fetched again. */
export function useReading(ipoId: string): boolean {
  const qc = useQueryClient();
  const busy = (jobs?: Job[]) => !!jobs?.some((j) => j.status === "queued" || j.status === "running");
  const { data } = useQuery({
    queryKey: ["jobs", ipoId], queryFn: () => api.get<Job[]>(`/api/ipos/${ipoId}/jobs`),
    refetchInterval: (q) => (busy(q.state.data) ? 3000 : false),
  });
  const reading = busy(data);
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !reading) qc.invalidateQueries();
    was.current = reading;
  }, [reading, qc]);
  return reading;
}
