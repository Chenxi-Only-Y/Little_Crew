import { useQuery } from "@tanstack/react-query";
import type { PluginState } from "../../shared/api/blender";
import { readJson } from "../../shared/api/client";

const url = "/v1/settings/comfy-plugin";
export const comfyKey = ["comfy-plugin"] as const;
type State = PluginState & { managed: boolean; busy: boolean; programAvailable: boolean };

export function comfyAction(action: "enable" | "disable" | "stop" | "uninstall", zip?: string, local = false) {
  return readJson<State>(url, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" },
    body: JSON.stringify({ action, ...(zip && { package: zip }), ...(local && { useLocalPackage: true }) }),
  });
}

export function useComfySettings() {
  const { data, isFetching, refetch } = useQuery({
    queryKey: comfyKey, queryFn: () => readJson<State>(url, { cache: "no-store" }),
    retry: false, refetchOnMount: "always", refetchOnWindowFocus: "always",
  });
  return {
    id: "comfy" as const, name: "ComfyUI", key: comfyKey, data, isFetching, refetch,
    missing: "缺少配套插件校验信息，请更新小剧组。",
    detail: "包含 SDXL 工作流，启用后可导入 Krea 2 工作流。需自行安装 ComfyUI 和模型。",
    configure: (enable: boolean, zip?: string, local = false) => comfyAction(enable ? "enable" : "disable", zip, local),
  };
}
