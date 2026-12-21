import { useExternalPreference } from "../../shared/api/externalEditors";
import { blenderKey, blenderPost, useBlenderPlugin, type PluginState } from "../../shared/api/blender";

export function useBlenderSettings() {
  const { data, refetch, isFetching } = useBlenderPlugin();
  const [direct, setDirect] = useExternalPreference("blender");
  return {
    id: "blender" as const, name: "Blender", key: blenderKey, data, isFetching, refetch, direct, setDirect,
    missing: "安装 Blender 后，选择程序路径。",
    external: "Blender", internal: "内置预演台",
    detail: "可使用预演台和白模 Agent。停用后保留已有工程与产物。",
    configure: (enable: boolean, zip?: string, local = false) => blenderPost<PluginState>("plugin", {
      action: enable ? "enable" : "disable", ...(zip && { package: zip }), ...(local && { useLocalPackage: true }),
    }),
  };
}
