import type { EngineNode, EnginePlan } from "./enginePlan";
import type { NodeEdit } from "./engineControls";
import type { Board } from "../../shared/workspace";
import type { NodeWorkflowResult } from "../../shared/api/client";
import { sameShotInput } from "./handoffChanges.ts";

type Edge = EnginePlan["edges"][number];
export const visualReferences = new Set(["character.anchor_set", "prop.image", "scene.image"]);
export const videoImages = new Set(["shot.image", ...visualReferences]);

// Project the current graph, never the previous run's handoff or a second copy in NodeEdit.
export function upstreamReferences(board: Pick<Board, "items" | "edges">, target: string, running: ReadonlySet<string>) {
  const sources = new Set(board.edges.filter(edge => edge.to === target && !edge.inactive).map(edge => edge.from));
  if (!sources.size) return [];
  const items = new Map(board.items.map(item => [item.id, item]));
  return [...sources].flatMap(id => {
    const item = items.get(id);
    if (!item || id === target) return [];
    const pending = running.has(id) ? "生成中" : item.versionBadge ||
      (item.status === "ready" ? undefined : item.status === "failed" ? "需处理" : item.workflowPreview || "待执行");
    const kind = item.media?.video ? "视频" : item.media?.image ? "图片" : item.workflowAudio ? "音频" : "文本";
    const subtitle = pending || (item.workflowCard?.issue ? "沿用上次产物" :
      item.workflowCard?.metric || item.document?.trim() || item.workflowCard?.detail || item.workflowPreview || kind);
    return [{ id, title: item.title, kind, pending, subtitle: subtitle.slice(0, 100),
      image: pending ? undefined : item.media?.image } as const];
  });
}

export function uploadedImages(edit?: NodeEdit): string[] {
  return edit?.referenceImages?.length ? edit.referenceImages : edit?.referenceImage ? [edit.referenceImage] : [];
}

type Receipt = NodeWorkflowResult["nodes"][string] & { needsUpdate?: boolean; lastAttempt?: string };

// Resolve both shots against the same live shot list. A tail is an optional still,
// never a video-to-video dependency or a reason to schedule a preceding render.
export function cutReference(target: EngineNode, edit: NodeEdit, nodes: EngineNode[], active: ReadonlySet<Edge>,
  resultOf: (id: string) => Receipt | undefined, running: ReadonlySet<string>, imageAllowed: boolean) {
  const id = target.shotIdentity?.id;
  if (!id || target.artifact !== "shot.video" || target.freeCreation || target.pairedShot ||
      edit.inputMode === "manual" || edit.mediaRevision || edit.adoptReference) return;
  const links = [...active].filter(e => e.label === "shot.list");
  const boards = links.filter(e => e.to === target.id);
  if (boards.length !== 1) return;
  const boardId = boards[0].from;
  const fresh = (key: string) => {
    const item = resultOf(key);
    if (!running.has(key) && item?.status === "ready" && !item.needsUpdate && !item.lastAttempt) return item;
  };
  const board = fresh(boardId);
  const plans = board?.executionPlans;
  const index = (target.params.shotNumber ?? 0) - 1;
  const plan = plans?.[index];
  const cut = plan?.cut;
  if (!board || !plan || plan.shotId !== id || !cut || plans?.[index - 1]?.shotId !== cut.previousId) return;
  const matches = nodes.filter(n => n.artifact === "shot.video" && n.shotIdentity?.id === cut.previousId &&
    n.params.shotNumber === index && n.shotIdentity.sceneId === target.shotIdentity?.sceneId &&
    !n.freeCreation && !n.pairedShot && links.some(e => e.to === n.id && e.from === boardId));
  const source = matches.length === 1 ? matches[0] : undefined;
  const receipt = source && fresh(source.id);
  const input = receipt?.handoff?.inputs.find(s => s.nodeId === boardId);
  const clip = receipt?.value as { shotId?: string; shotIds?: string[]; sceneId?: string } | undefined;
  const valid = !!receipt && clip?.shotId === cut.previousId && !clip.shotIds &&
    clip.sceneId === target.shotIdentity?.sceneId && receipt.handoff?.decision === "produced" &&
    input?.status === "ready" && sameShotInput(input, board);
  const observations = valid && receipt.handoff?.motion?.observedEnd;
  const mismatches: string[] = [];
  if (observations) for (const [actor, expected] of Object.entries(cut.expected ?? {})) {
    const seen = observations[actor];
    if (!seen) continue;
    if (seen.support && expected.support && seen.support !== expected.support)
      mismatches.push(`${actor}的支点与上镜末帧抽检不一致`);
    if (seen.hand && expected.hand && seen.hand !== expected.hand)
      mismatches.push(`${actor}的持物手与上镜末帧抽检不一致`);
  }
  const tail = valid && cut.tailCompatible && !cut.conflicts.length && !mismatches.length &&
    /^\/v1\/workflow-media\/[a-f0-9]{32}\.png$/.test(receipt.tailFrame ?? "") ? receipt.tailFrame : undefined;
  const images = uploadedImages(edit);
  const pinned = !!tail && images.some(name => tail.endsWith("/" + name));
  const canUse = !!tail && imageAllowed && (edit.videoInput ?? target.params.videoInput) !== "text" &&
    !images.length && !edit.seriesReferenceIds?.length && !edit.referenceVideo && !edit.motionReference;
  return { cut, plan, source, tail, pinned, canUse, mismatches };
}

export function imageReferenceCount(id: string, edit: NodeEdit, edges: Edge[], active: ReadonlySet<Edge>) {
  const inputs = uploadedImages(edit).length + (edit.seriesReferenceIds?.length ?? 0);
  return inputs + (edit.inputMode === "manual" ? 0 :
    edges.filter(edge => edge.to === id && active.has(edge) && videoImages.has(edge.label ?? "")).length);
}

export function needsImageReference(...args: Parameters<typeof imageReferenceCount>) {
  return imageReferenceCount(...args) > 0;
}

export function comfyMode(count: number, current: NodeEdit["comfyInput"]): NodeEdit["comfyInput"] {
  if (current === "layout") return current;
  return count > 1 ? "multi" : count === 1 ? "image" : undefined;
}

// Every redraw has one frame input. Follow it backwards to avoid a same-stage cycle.
export function redrawCycle(from: string, to: string, edges: Edge[]) {
  const inputs = new Map(edges.filter(e => e.label === "shot.image").map(e => [e.to, e.from]));
  const seen = new Set<string>();
  for (let id: string | undefined = from; id && !seen.has(id); id = inputs.get(id)) {
    if (id === to) return true;
    seen.add(id);
  }
  return false;
}

export function isPureSeriesReuse(edit?: NodeEdit) {
  return !!(edit?.seriesAssetId && edit.seriesRevision === undefined && !edit.sourceText?.trim()
    && !edit.prompt && !uploadedImages(edit).length && edit.adoptReference !== true);
}

// A saved connection can be temporarily inactive. Select the same inputs as engine_workflow
// before computing canvas locks, cost confirmation, previews and prerequisite runs.
export function activeConnections(edges: Edge[], edits: Record<string, NodeEdit>, nodes: Map<string, EngineNode>,
  cloudPrefix: string) {
  const frames = new Set(edges.filter(e => e.label === "shot.image").map(e => e.to));
  const subjects = new Set(edges.filter(e => e.label === "character.anchor_set" || e.label === "prop.image").map(e => e.to));
  const active = new Set<Edge>();
  for (const edge of edges) {
    const target = nodes.get(edge.to);
    if (!target) continue;
    const edit = edits[edge.to] ?? {};
    const { inputMode, referenceVideo, seriesRevision, adoptReference, timelineEdit, videoModel, textRevision } = edit;
    if (edit.mediaRevision || inputMode === "manual" || isPureSeriesReuse(edit) || seriesRevision !== undefined ||
        adoptReference || textRevision) continue;
    const type = target.artifact;
    if (edit.referenceAudio && (type === "shot.voice" || type === "shot.music")) continue;
    const label = edge.label ?? "";
    const uploaded = uploadedImages(edit).length > 0;
    if (type === "episode.master" && timelineEdit && ["shot.video", "shot.voice", "shot.music"].includes(label)) continue;
    if (type === "previs.layouts" && label === "scene.image" && (!edit.vision || uploaded)) continue;
    if (target.engine === "image" && !target.freeCreation && adoptReference !== false && !edit.imageService &&
        edit.referenceImages?.length === 1 && !edit.sourceText?.trim() && !edit.prompt && !edit.promptModel &&
        !(visualReferences.has(type) && edit.vision) && !edit.seriesReferenceIds?.length &&
        !target.prop && !subjects.has(target.id)) continue;
    if (type === "shot.video") {
      const localClip = referenceVideo && !(videoModel ?? target.params.videoModel)?.startsWith(cloudPrefix);
      if ((edit.videoInput ?? target.params.videoInput) === "text" && videoImages.has(label)) continue;
      if ((uploaded || localClip || (target.videoStrategy && edit.motionReference && referenceVideo)) && videoImages.has(label)) continue;
      if (visualReferences.has(label) && frames.has(edge.to)) continue;
      if (localClip && label === "previs.layouts") continue;
    }
    active.add(edge);
  }
  return active;
}

export function videoSupportsInputs(modes: string[] | undefined, images: boolean, video: boolean) {
  if (!images && !video) return !!modes?.includes("video.t2v");
  return (!images || !!modes?.includes("video.i2v")) && (!video || !!modes?.includes("video.r2v"));
}
