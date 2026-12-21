import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { readJson } from "./client";
import { editorPreference, resolveEditor, type EditorPreference } from "./editorChoice";
export type { EditingBackend, EditorPreference } from "./editorChoice";

type Tool = "blender" | "openfilm" | "jianying" | "choose-editor";
const event = "lc:external-editor";
const subscribe = (notify: () => void) => {
  window.addEventListener(event, notify);
  window.addEventListener("storage", notify);
  return () => {
    window.removeEventListener(event, notify);
    window.removeEventListener("storage", notify);
  };
};
const preference = (tool: Tool) => localStorage.getItem("lc-editor-" + tool) !== "internal";
export function useExternalPreference(tool: Tool) {
  const external = useSyncExternalStore(subscribe, () => preference(tool));
  return [external, (on: boolean) => {
    localStorage.setItem("lc-editor-" + tool, on ? "external" : "internal");
    window.dispatchEvent(new Event(event));
  }] as const;
}

export type FilmPluginState = {
  enabled: boolean; source?: boolean; packageSha256?: string | null; localPackage?: boolean; installed: boolean; configured: boolean; available: boolean; mode: "desktop" | "cli" | null;
};
export const filmKey = ["openfilm-installation"] as const;
export type JianyingState = { installed: boolean; configured: boolean; damaged: boolean; enabled: boolean; connected: boolean; available: boolean; node: boolean; version: string };
export const jianyingKey = ["jianying-installation"] as const;
export function useJianying() {
  return useQuery({ queryKey: jianyingKey, retry: false, refetchOnWindowFocus: "always",
    queryFn: () => readJson<JianyingState>("/v1/jianying", { cache: "no-store" }) });
}
export function jianyingCommand<T>(body: object) {
  return readJson<T>("/v1/jianying", { method: "POST",
    headers: { "Content-Type": "application/json", "X-Little-Crew-Jianying": "1" },
    body: JSON.stringify(body) });
}
function useEditorChoice(key: string) {
  const value = useSyncExternalStore(subscribe, () => editorPreference(localStorage.getItem(key)));
  const select = (v: EditorPreference) => {
    if (v === "auto") localStorage.removeItem(key);
    else localStorage.setItem(key, v);
    window.dispatchEvent(new Event(event));
  };
  return { value, select };
}
export function useDefaultEditor() {
  return useEditorChoice("lc:default-editor");
}
export function useProjectEditor(project: string | undefined) {
  const film = useOpenFilm(), jy = useJianying();
  const choice = useEditorChoice("lc:project-editor:" + (project || "standalone"));
  const fallback = useDefaultEditor();
  const available = { openfilm: !film.isError && !!film.data?.enabled, jianying: !jy.isError && !!jy.data?.enabled, none: true };
  const pending = film.isPending || jy.isPending;
  const selected = resolveEditor(choice.value, fallback.value, available, pending);
  return { ...selected, available, select: choice.select, choice: choice.value, pending, film: film.data };
}
export function useOpenFilm() {
  return useQuery({ queryKey: filmKey, retry: false, refetchOnWindowFocus: "always",
    queryFn: () => readJson<FilmPluginState>("/v1/openfilm", { cache: "no-store" }) });
}
export function filmCommand<T>(body: object) {
  return readJson<T>("/v1/openfilm", { method: "POST",
    headers: { "Content-Type": "application/json", "X-Little-Crew-OpenFilm": "1" },
    body: JSON.stringify("scope" in body ? { background: true, ...body } : body) });
}

// Only an explicit click may launch a local editor. Never persist the launch request in a URL.
type Request = { tool: Tool; episode?: string; node?: string; key: string; brief?: string; editorTask?: string };
let current: Request | undefined;
export function launchEditor(tool: Tool, episode?: string, node?: string, brief?: string, editorTask?: string) {
  current = { tool, episode, node, brief, editorTask, key: crypto.randomUUID() };
  window.dispatchEvent(new Event(event));
}
export function useEditorRequest() {
  return useSyncExternalStore(subscribe, () => current);
}
export function closeEditor(request: Request) {
  if (current === request) {
    current = undefined;
    window.dispatchEvent(new Event(event));
  }
}
