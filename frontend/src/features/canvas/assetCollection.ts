import type { SeriesAsset, SeriesCharacter } from "../../shared/api/client";
import type { EnginePlan } from "./enginePlan";
import type { NodeEdit } from "./engineControls";

export type LibraryItem = SeriesAsset | SeriesCharacter;
export type Usage = { episode: string; title: string; id: string };
export type LibraryDraft = {
  plan?: EnginePlan; edits?: Record<string, NodeEdit>; results?: Record<string, { value?: unknown }>;
};
export const familyOf = (item: LibraryItem) => "kind" in item
  ? item.familyId || item.id
  : "character:" + (item.sheet.characterId || item.sheet.name.trim().toLowerCase());
export const revisionOf = (item: LibraryItem) => "kind" in item ? item.revision ?? 1 : item.version;

export function libraryIndex(items: LibraryItem[], drafts: { episode: string; draft: LibraryDraft }[]) {
  const families = new Map<string, LibraryItem[]>();
  const media = new Map<string, string[]>();
  const uses = new Map<string, Usage[]>();
  for (const item of items) {
    const family = familyOf(item);
    families.set(family, [...families.get(family) ?? [], item]);
    const url = "kind" in item ? item.url : item.image;
    if (url) media.set(url.split("/").at(-1)!, [...media.get(url.split("/").at(-1)!) ?? [], item.id]);
  }
  for (const group of families.values()) group.sort((a, b) => revisionOf(b) - revisionOf(a));
  for (const { episode, draft } of drafts) {
    if (!Array.isArray(draft?.plan?.nodes)) continue;
    const nodes = draft.plan.nodes.filter(node => typeof node?.id === "string");
    const inputs = new Map<string, Set<string>>();
    const output = new Map<string, Set<string>>();
    const index = (value: unknown, set: Set<string>) => {
      if (typeof value === "string") {
        if (!/^(?:\/v1\/workflow-media\/)?[0-9a-f]{32}\.(png|wav|mp4)$/.test(value)) return;
        for (const id of media.get(value.split("/").at(-1)!) ?? []) set.add(id);
      } else if (value && typeof value === "object") {
        for (const part of Object.values(value)) index(part, set);
      }
    };
    for (const node of nodes) {
      const edit = draft.edits?.[node.id];
      const refs = new Set<string>(Array.isArray(edit?.seriesReferenceIds) ? edit.seriesReferenceIds : []);
      if (edit?.seriesAssetId) refs.add(edit.seriesAssetId);
      index([edit?.referenceImage, edit?.referenceImages, edit?.referenceVideo, edit?.referenceAudio, edit?.timelineEdit], refs);
      inputs.set(node.id, refs);
      const files = new Set<string>();
      index(draft.results?.[node.id]?.value, files);
      output.set(node.id, files);
    }
    for (const edge of Array.isArray(draft.plan.edges) ? draft.plan.edges : []) {
      if (!edge || !inputs.has(edge.to)) continue;
      const edit = draft.edits?.[edge.to];
      if (edit?.inputMode === "manual" || edit?.adoptReference) continue;
      for (const key of output.get(edge.from) ?? []) inputs.get(edge.to)?.add(key);
    }
    for (const node of nodes) {
      for (const id of inputs.get(node.id) ?? []) {
        uses.set(id, [...uses.get(id) ?? [], { episode, id: node.id, title: node.title }]);
      }
    }
  }
  return { families, uses };
}
