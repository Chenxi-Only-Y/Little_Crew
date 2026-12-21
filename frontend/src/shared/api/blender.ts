import { useQuery } from "@tanstack/react-query";
import { readJson } from "./client";

export type PluginState = { enabled: boolean; available: boolean; source?: boolean; packageSha256?: string | null; localPackage?: boolean; installed: boolean };
export const blenderKey = ["blender-plugin"] as const;
export function useBlenderPlugin() {
  return useQuery({ queryKey: blenderKey,
    queryFn: () => readJson<PluginState>("/v1/previs/plugin", { cache: "no-store" }),
    retry: false, refetchOnMount: "always", refetchOnWindowFocus: "always" });
}
export function blenderPost<T>(endpoint: "live" | "plugin", body: object) {
  return readJson<T>("/v1/previs/" + endpoint, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Previs": "1" },
    body: JSON.stringify(body), keepalive: "action" in body && body.action === "stop",
  });
}
