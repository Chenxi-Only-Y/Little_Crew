export type EditingBackend = "none" | "openfilm" | "jianying";
export type EditorPreference = EditingBackend | "auto";

export function editorPreference(value: string | null): EditorPreference {
  return value === "openfilm" || value === "jianying" || value === "none" ? value : "auto";
}

export function resolveEditor(project: EditorPreference, fallback: EditorPreference,
  available: Record<EditingBackend, boolean>, pending: boolean) {
  const preferred = project === "auto" ? fallback : project;
  const value: EditingBackend = preferred !== "auto" ? preferred :
    pending ? "none" : available.openfilm ? "openfilm" : available.jianying ? "jianying" : "none";
  return { value, ready: !pending && value !== "none" && available[value] };
}
