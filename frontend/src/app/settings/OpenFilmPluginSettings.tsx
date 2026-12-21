import { filmCommand, filmKey, useExternalPreference, useOpenFilm, type FilmPluginState } from "../../shared/api/externalEditors";

export function useOpenFilmSettings() {
  const { data, isFetching, refetch } = useOpenFilm();
  const [direct, setDirect] = useExternalPreference("openfilm");
  return {
    id: "openfilm" as const, name: "OpenFilm", key: filmKey, data, isFetching, refetch, direct, setDirect,
    missing: "未检测到 OpenFilm，请安装桌面版后重新检测。",
    external: data?.mode === "desktop" ? "剪辑师 · 后台剪辑" : "OpenFilm CLI",
    internal: "内置剪辑台",
    detail: data?.mode === "desktop" ? "可在小剧组内剪辑、查看进度和预览。停用会关闭后台服务与网关，保留工程和产物。"
      : "仅支持 CLI 工程交接，自动剪辑需要 OpenFilm 桌面版。",
    configure: (enable: boolean, zip?: string, local = false) => filmCommand<FilmPluginState>({
      action: enable ? "plugin_enable" : "plugin_disable", ...(zip && { package: zip }), ...(local && { useLocalPackage: true }),
    }),
  };
}
