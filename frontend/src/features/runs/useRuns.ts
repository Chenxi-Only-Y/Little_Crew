import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { readJson, type Run, type RunState } from "../../shared/api/client";

export const runLabels: Record<RunState, string> = {
  pending: "排队中", running: "运行中", succeeded: "已交付", failed: "失败", unknown: "待核对",
};

export function useRuns() {
  return useQuery({
    queryKey: ["runs"],
    queryFn: async () => (await readJson<{ runs: Run[] }>("/v1/runs")).runs,
    retry: false, refetchInterval: 15000,
  });
}

export function useRun(runId: string | undefined) {
  const client = useQueryClient();
  const [progress, setProgress] = useState<{ id: string; stage: string }>();
  const query = useQuery({
    queryKey: ["run", runId],
    queryFn: () => readJson<Run>(`/v1/runs/${encodeURIComponent(runId!)}`),
    enabled: !!runId, retry: false,
    refetchInterval: current => current.state.data?.state === "running" || current.state.data?.state === "pending" ? 5000 : false,
  });
  const active = query.data?.state === "running" || query.data?.state === "pending";

  useEffect(() => {
    if (!runId || !active) return;
    const stream = new EventSource(`/v1/runs/${encodeURIComponent(runId)}/events`);
    stream.onmessage = event => {
      try {
        const payload = JSON.parse(event.data) as { stage?: string; state?: RunState };
        if (payload.stage) setProgress({ id: runId, stage: payload.stage });
        if (payload.state && ["succeeded", "failed", "unknown"].includes(payload.state)) {
          stream.close();
          void client.invalidateQueries({ queryKey: ["run", runId] });
          void client.invalidateQueries({ queryKey: ["runs"] });
          void client.invalidateQueries({ queryKey: ["delivery", runId] });
        }
      } catch { /* polling reconciles unexpected stream payloads */ }
    };
    return () => stream.close();
  }, [active, client, runId]);

  return { ...query, stage: active && progress && progress.id === runId ? progress.stage : query.data?.stage };
}
