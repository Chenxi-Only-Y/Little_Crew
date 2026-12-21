import type { NodeWorkflowResult, PrevisEdit, PrevisLayout } from "../../shared/api/client";
import type { PrevisSession } from "./graphDraft";

export function workflowClip(result?: NodeWorkflowResult["nodes"][string]) {
  return result?.type === "shot.video" || result?.type === "episode.master"
    ? result.value as { video: string; seconds: number; fps: number; shotId?: string; sceneId?: string; shotNumber?: number; previsReference?: { shotId: string; movement: string };
      cutOnAction?: boolean; soundPlan?: import("./voicePlacement").SoundPlan;
      timeline?: Array<{ shotId?: string; shotNumber?: number; sceneId?: string; start: number; end: number }> } : undefined;
}

export function workflowImage(result?: NodeWorkflowResult["nodes"][string]) {
  return (result?.value as { image?: string } | undefined)?.image;
}

export function workflowAudio(result?: NodeWorkflowResult["nodes"][string]) {
  return (result?.value as { audio?: string } | undefined)?.audio;
}

export function previsLayouts(result?: NodeWorkflowResult["nodes"][string]): PrevisLayout[] {
  if (result?.type !== "previs.layouts" || !Array.isArray(result.value)) return [];
  return result.value.map(entry => entry?.layout ?? entry)
    .filter(layout => typeof layout?.shotId === "string" && layout.shot && Array.isArray(layout.subjects));
}

export function previsRevision(edit?: PrevisEdit) {
  return JSON.stringify(Object.fromEntries(Object.entries(edit ?? {}).filter(([key]) => key !== "referenceImage")));
}

export function applyPrevisEdit(layout: PrevisLayout, edit?: PrevisEdit): PrevisLayout {
  if (!edit) return layout;
  return { ...layout, ...edit, shot: { ...layout.shot, ...edit.shot } };
}

export function previsMedia(session?: PrevisSession, shotId = session?.selected ?? session?.layouts[0]?.shotId) {
  if (!session || !shotId) return;
  const preview = session.previews[shotId];
  if (!preview) return;
  const revision = previsRevision(session.edits[shotId]);
  if (preview.revision === revision) return preview.media;
  // Older saved previews included the editor's reference image in the revision.
  if (typeof preview.revision === "string" && preview.revision.includes('"referenceImage"')) {
    try {
      if (previsRevision(JSON.parse(preview.revision)) === revision) return preview.media;
    } catch { /* An unreadable saved revision requires a new render. */ }
  }
}

export function previsRenderedMedia(session?: PrevisSession) {
  if (!session) return;
  const selected = previsMedia(session);
  if (selected) return selected;
  for (const { shotId } of session.layouts) {
    const media = previsMedia(session, shotId);
    if (media) return media;
  }
}
