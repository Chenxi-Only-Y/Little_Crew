import { type NodeScope } from "./nodeRunLocks";
import { AudioLines, Upload, Video } from "lucide-react";
import catalog from "../../../../contracts/engines.json" with { type: "json" };
import { ApiRequestError, readJson, type CanvasVisionModels, type NodeWorkflowResult, type PrevisLayout } from "../../shared/api/client";
import type { Board, Position } from "../../shared/workspace";
import { activeConnections, isPureSeriesReuse, uploadedImages, videoImages } from "./engineLinks";
import { freeChoices } from "./engineTasks";
import { defaultProducts, type EngineNode, type EnginePlan as Plan, type EnginePlanRequest as PlanRequest } from "./enginePlan";
import { type DirectorContext } from "./DirectorDrawer";
import { defaultRevisionModel, defaultVisionModelId, modelLabels, musicCloudModel, referenceVisionLabel, referenceVisionProducts, registryImagePrefix, registryVideoPrefix, speechCloudModel, visualVerdictLabel, workflowVisionFor, type ContinuityEdits, type Control, type ModelField, type NodeEdit, type ReferenceKind, type VisualReview } from "./engineControls";
import type { PrevisSession } from "./graphDraft";
import { workflowPorts } from "./workflowContracts";
import { roles } from "../crew/roles";
import { type Region, type RepairCheck, type FindingRef } from "./mediaQuality";
import { handoffChanges } from "./handoffChanges";

type Evidence = { provider: string; model: string; engine: string; implementations?: string[] };

type BoundaryRef = { reportId: string; runId: string; pairIndex: number; findingIndex: number };

export type QualityRepair = { companions?: QualityRepair[]; shotNumber?: number; boundary?: BoundaryRef; image?: string; region?: Region | null; suggestion?: Region; finding?: FindingRef; target: string; source: string; prompt: string; attempt: number };

export type Result = NodeWorkflowResult["nodes"][string] & {
  mediaRevision?: string; repairAttempt?: number; repairCheck?: RepairCheck; cacheHit?: boolean; evidence?: Evidence; costCny?: number | null; seconds?: number;
  needsUpdate?: boolean; lastAttempt?: string; runId?: string; textRevision?: string; inputVersion?: string;
  keptAfterRepair?: boolean;
  retainedVersion?: { mediaRevision: string; runId: string; value: Result["value"]; evidence?: Evidence; repairAttempt: number };
};

export type Run = { state: string; stage?: string; error?: string; activeNodeId?: string | null; activeNodeIds?: string[];
  paused?: boolean; pauseRequested?: boolean;
  recovery?: { scope: Execution; inFlight?: string[] }; result?: {
  planHash: string; nodes: Record<string, Result>; replan?: { request: PlanRequest; plan: Plan; reason?: string }; assetWarning?: string;
} };

export type PrevisEvent = { nodeId: string; index: number; total: number; layout: PrevisLayout };

export type Execution = { onlyTargets?: string[]; target?: string; downstream?: boolean; force?: boolean; reuseInputs?: boolean;
  parallelism?: number; skipEditing?: boolean;
  recoveryInFlight?: string[];
  reviewAroundShotId?: string; repairFrameNodeId?: string; directorRequireReview?: boolean; recoverFrom?: string };

export type InspectorTab = "prompt" | "parameters";

export type PendingEngine = { engine: string; position: Position; from?: string };

export type Draft = {
  seasonRunId?: string;
  request?: PlanRequest; plan?: Plan; edits: Record<string, NodeEdit>; results: Record<string, Result>;
  pendingEngines?: Record<string, PendingEngine>;
  productEdits?: Record<string, Record<string, NodeEdit>>;
  filmOrigins?: Record<string, { master: string; project: string; revision: string; timeline: string }>;
  artifactNames?: Record<string, Record<string, string>>;
  runId?: string;
  runHistory?: string[];
  interruptedRuns?: Record<string, NonNullable<Run["recovery"]>>;
  nodeRuns?: Record<string, string>;
  nodeScopes?: Record<string, NodeScope>;
  previsSessions?: Record<string, PrevisSession>;
  continuityEdits?: ContinuityEdits;
};

// Mirror director_context.VERSION_FIELDS. Selection, run status and asset cache are live UI state.
export function directorPlanIdentity(context: DirectorContext) {
  const { boardId, request, edits, seriesKey, continuityEdits, previsEdits, nextEpisodeId, editingBackend, seasonId, directorScope } = context;
  return JSON.stringify({ boardId, request, edits, seriesKey, continuityEdits, previsEdits, nextEpisodeId, editingBackend, seasonId, directorScope },
    (_key, value) => value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value);
}

export const visionDefaults: Record<string, Record<string, string>> = catalog.visionEffortDefaults;

export const blank: Draft = { edits: {}, results: {} };

export const AUTO_RUN_KEY = "littlecrew.workspace.autoRun";

export const AUTO_RUN_EVENT = "lc-workspace-auto-run";

export function readAutoRun() {
  try { return localStorage.getItem(AUTO_RUN_KEY) === "true"; }
  catch { return false; }
}

export const fitPadding = () => ({ x: "28px", top: "32px", bottom: "32px" } as const);

export const engineKind = (engine: string): Board["items"][number]["kind"] =>
  engine === "compose" ? "film" : engine === "video" ? "shot" : engine === "image" ? "scene" : "data";

// Existing generated plans use 185px lanes. Leave manual positions in canvas coordinates.
const plannedLaneHeight = 185;

export const previewLaneHeight = 308;

export function engineNodePosition(node: Pick<EngineNode, "id" | "position">, manual?: boolean): Position {
  if (manual || node.id.includes(":manual-")) return node.position;
  const lane = (node.position.y - 90) / plannedLaneHeight;
  return Number.isInteger(lane) && lane >= 0 ? { x: node.position.x, y: 90 + lane * previewLaneHeight } : node.position;
}

export const engines = catalog.engines as Record<string, { title: string; products: Record<string, {
  title: string; scope: string; provider: string; references?: ReferenceKind[]; controls?: Control[]; multipleImages?: boolean;
  webReferenceSearch?: boolean;
}> }>;

export const productTitles = Object.fromEntries(Object.values(engines).flatMap(group =>
  Object.entries(group.products).map(([id, product]) => [id, product.title])));

export const products = Object.assign({}, ...Object.values(engines).map(entry => entry.products)) as typeof engines[string]["products"];

export const roleTitles = new Map(roles.map(role => [role.id, role.title]));

export function transferableInputs(input: NodeEdit | undefined, artifact: string): NodeEdit {
  if (!input) return {};
  const spec = products[artifact];
  const keys = new Set<string>(["sourceText", "inputMode", ...spec.controls ?? [], ...spec.references ?? []]);
  if (keys.has("model")) ["reasoningEffort", "maxTokens"].forEach(key => keys.add(key));
  if (spec.multipleImages) ["referenceImages", "webReferenceSources"].forEach(key => keys.add(key));
  if (keys.has("imageService")) {
    ["stylePreset", "lighting", "colorPreset", "styleBinding", "promptModel", "promptStrategy",
      "promptVariant", "promptTemperature", "promptEffort"].forEach(key => keys.add(key));
  }
  return Object.fromEntries(Object.entries(input).filter(([key]) => keys.has(key)));
}

export function removeImageMention(text: string | undefined, number: number) {
  return text?.replace(/@图片([1-9][0-9]*)/g, (mention, raw: string) => {
    const index = Number(raw);
    return index === number ? `原图片${number}（已移除）` : index > number ? `@图片${index - 1}` : mention;
  });
}

export function shiftLibraryMentions(edit: NodeEdit, newImages: number) {
  const first = uploadedImages(edit).length + 1;
  const end = first + (edit.seriesReferenceIds?.length ?? 0);
  return edit.sourceText?.replace(/@图片([1-9][0-9]*)/g, (mention, raw: string) => {
    const index = Number(raw);
    return index >= first && index < end ? `@图片${index + newImages}` : mention;
  });
}

export function editorFields(node?: EngineNode, edit?: NodeEdit) {
  const spec = node ? products[node.artifact] : undefined;
  const directTextProduct = (node?.artifact === "script.final" || node?.artifact === "script.draft") && !!edit?.textRevision;
  const directInput = isPureSeriesReuse(edit) || edit?.seriesRevision !== undefined
    || edit?.adoptReference === true || edit?.referenceAudio
    || edit?.referenceVideo && node?.artifact === "shot.video" || directTextProduct;
  const controls = node?.source === undefined && !directInput ? spec?.controls ?? [] : [];
  const modelFields = (Object.keys(modelLabels) as ModelField[]).filter(field => controls.includes(field));
  if (node?.artifact === "shot.video" && edit?.referenceVideo && !edit.adoptReference) modelFields.push("videoModel", "visionModel");
  if (edit?.seriesAssetId && edit.seriesRevision !== undefined) modelFields.push("revisionModel");
  const fixedModel = edit?.adoptReference ? "直接采用上传产物"
    : directTextProduct ? "直接采用上传/编辑文本"
    : isPureSeriesReuse(edit) ? "资产库 · 直接复用"
    : edit?.referenceAudio ? "直接采用上传音频"
    : node?.artifact === "episode.master" ? "FFmpeg · 剪辑与混流" : undefined;
  const editableScript = node?.source ?? (node?.artifact === "script.draft" ? node.params.text || undefined : undefined);
  return {
    editableScript, modelFields, fixedModel,
    canPrompt: node?.artifact === "shot.video"
      ? !edit?.adoptReference && !!(edit?.videoModel ?? node.params.videoModel)?.startsWith(registryVideoPrefix)
      : controls.includes("prompt") && (!modelFields.includes("model") || !!edit?.model),
    parameters: (spec?.controls ?? []).filter(key => !Object.hasOwn(modelLabels, key) && !["prompt", "adoptReference", "vision", "temperature"].includes(key)),
  } as const;
}

const phaseOrder = new Map(catalog.phases.flat().map((artifact, index) => [artifact, index]));

export function accepts(from: string, to: string, imported = false) {
  if (imported && from === "script.final" && to === "script.planning") return true;
  const upstream = phaseOrder.get(from), downstream = phaseOrder.get(to);
  if (upstream === undefined || downstream === undefined || upstream >= downstream) return false;
  const ports = workflowPorts(products[to]?.provider, to);
  return !!ports && (ports.required.includes(from) || ports.optional.includes(from));
}

export function linkError(from?: EngineNode, to?: EngineNode) {
  if (!from || !to || from.id === to.id) return "请选择另一个引擎节点";
  if (to.source !== undefined) return "这个节点已直接导入内容，无需连接输入";
  if (to.freeCreation) return freeChoices(from.artifact).some(type => type.artifact === to.artifact)
    ? "" : "该素材不适用于此节点，可在用途菜单中切换。";
  if (!accepts(from.artifact, to.artifact, from.source !== undefined)) return `${to.title}不接收${productTitles[from.artifact]}`;
  if (["scene.image", "previs.layouts"].includes(from.artifact) && from.sceneBinding && to.sceneBinding &&
      (from.sceneBinding.id !== to.sceneBinding.id || from.sceneBinding.version !== to.sceneBinding.version)) {
    return "场景参考和白模必须连接到相同地点、相同结构版本的镜头";
  }
  if (from.scope === "shot" && to.scope === "shot" && from.target !== to.target) return "逐镜节点需连接同一镜头编号";
  return "";
}

export const referenceSpecs = {
  referenceImage: { icon: Upload, name: "参考图", upload: "上传图片", accept: "image/jpeg,image/png,image/webp" },
  referenceVideo: { icon: Video, name: "视频", upload: "上传视频", accept: ".mp4,.mov,video/mp4,video/quicktime" },
  referenceAudio: { icon: AudioLines, name: "音频（WAV）", upload: "上传音频（WAV）", accept: ".wav,audio/wav" },
};

export function clipboardReferenceKind(file: File): ReferenceKind | undefined {
  const extension = file.name.toLowerCase().match(/\.[^.]+$/)?.[0];
  return (Object.keys(referenceSpecs) as ReferenceKind[]).find(kind =>
    referenceSpecs[kind].accept.split(",").some(format => format === file.type || format === extension)
  ) ?? (extension && [".jpg", ".jpeg", ".png", ".webp"].includes(extension) ? "referenceImage" : undefined);
}

export function sourcePlaceholder(artifact: string) {
  if (artifact === "shot.voice") return "输入旁白，或每行填写「角色：台词」";
  if (artifact === "shot.music") return "输入配乐气氛与风格";
  if (artifact === "prop.image") return "例如：一部黑色转盘电话，沿用参考图的外壳形状，保留磨损和电木材质";
  if (artifact === "previs.layouts") return "例如：全景，@林夏 站在站台中央，相机缓慢推进";
  if (artifact === "episode.master") return "";
  if (artifact.startsWith("review.") || artifact === "compliance.report" || artifact === "continuity.report") return "";
  return "输入剧本、创作提示或画面描述…";
}

export function hasNodeInput(node: EngineNode, plan?: Plan) {
  return node.source !== undefined || !!sourcePlaceholder(node.artifact) ||
    !!products[node.artifact].references?.length || !!plan?.edges.some(edge => edge.to === node.id);
}

export const post = <T,>(url: string, data: unknown) => readJson<T>(url, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

export function runNotFound(error: unknown) {
  return error instanceof ApiRequestError && error.status === 404;
}

export function adoptedUpload(artifact: string, edit?: NodeEdit): Result | undefined {
  if (edit?.referenceAudio && (artifact === "shot.voice" || artifact === "shot.music")) {
    return { status: "ready", type: artifact, value: { audio: "/v1/workflow-media/" + encodeURIComponent(edit.referenceAudio) } };
  }
  if (!edit?.adoptReference) return;
  const video = artifact === "shot.video" && edit.referenceVideo;
  const image = artifact !== "shot.video" && uploadedImages(edit)[0];
  if (!video && !image) return;
  return { status: "ready", type: artifact, value: video
    ? { video: "/v1/workflow-media/" + encodeURIComponent(video) }
    : { image: "/v1/workflow-media/" + encodeURIComponent(image || "") } };
}

export function readRun(id: string) {
  return readJson<Run>("/v1/runs/" + encodeURIComponent(id), { signal: AbortSignal.timeout(10_000) });
}

export function restore(value: string | null): Draft {
  try {
    const saved: Draft = JSON.parse(value || "null") ?? blank;
    const request = saved.request;
    // Older canvases relied on the defaults at creation time. Preserve those products across plugin changes.
    if (request && !request.manual && !request.products && saved.plan?.nodes.some(n => n.artifact === "episode.master")) {
      request.products = defaultProducts.filter(key =>
        (request.shotMode === "storyboard" || !catalog.storyboardDefaultExtras.includes(key)) &&
        (request.videoInput !== "text" || key !== "shot.image"));
      if (request.voice) request.products.push("shot.voice");
    }
    return saved;
  }
  catch { return blank; }
}

export function selectedPrevisNode(key: string): string | null {
  try { return sessionStorage.getItem(key); } catch { return null; }
}

export function affectedNodes(plan: Plan, target: string) {
  const affected = new Set([target]);
  for (const id of affected) {
    for (const edge of plan.edges) if (edge.from === id) affected.add(edge.to);
  }
  return affected;
}

export function trackRun(draft: Draft, runId: string, nodeScope?: NodeScope): Draft {
  const runHistory = [runId, ...(draft.runHistory ?? [])].slice(0, 24);
  if (!nodeScope) return { ...draft, runHistory, runId };
  return { ...draft, runHistory, nodeRuns: { ...draft.nodeRuns, [nodeScope.target]: runId },
    nodeScopes: { ...draft.nodeScopes, [runId]: nodeScope } };
}

export function visionChoices(artifact: string, models: CanvasVisionModels) {
  return models[artifact === "review.verdict" ? "verdict"
    : workflowVisionFor(artifact)?.catalog ?? referenceVisionProducts[artifact] ?? "review"] ?? [];
}

export function executionInputs(plan: Plan, edits: Draft["edits"], { target, downstream, reuseInputs, onlyTargets }: Execution) {
  const nodes = new Map(plan.nodes.map(node => [node.id, node]));
  const edges = [...activeConnections(plan.edges, edits, nodes, registryVideoPrefix)];
  const scope = onlyTargets?.length ? new Set(onlyTargets)
    : target ? downstream ? affectedNodes({ ...plan, edges }, target) : new Set([target]) : new Set(plan.nodes.map(node => node.id));
  if (!reuseInputs) {
    for (const id of scope) {
      for (const edge of edges) if (edge.to === id) scope.add(edge.from);
    }
  }
  return { scope, nodes, edges };
}

export function modelUses(plan: Plan | undefined, edits: Draft["edits"], execution: Execution, visionModels: CanvasVisionModels) {
  if (!plan) return [];
  const { scope, nodes, edges } = executionInputs(plan, edits, execution);
  const plannedProps = new Set(plan.nodes.filter(node => node.prop).map(node => node.id));
  const models = new Set<string>();
  for (const id of scope) {
    if (edits[id]?.textRevision || edits[id]?.mediaRevision) continue;
    if (edits[id]?.seriesRevision?.trim()) models.add(registryImagePrefix + (edits[id].revisionModel ?? defaultRevisionModel));
    const edit = edits[id];
    const entry = nodes.get(id);
    const artifact = entry?.artifact;
    const videoModel = edit?.videoModel ?? entry?.params.videoModel;
    const referenceOptimizer = !!referenceVisionProducts[artifact ?? ""];
    const stopsNormalGen = isPureSeriesReuse(edit) || edit?.seriesRevision !== undefined;
    const cloudVideo = artifact === "shot.video" && edit?.adoptReference !== true && videoModel?.startsWith(registryVideoPrefix);
    if (cloudVideo && videoModel) models.add(videoModel);
    if (artifact !== "review.verdict" && edit?.model) models.add(edit.model);
    const generatedFrame = artifact !== "cover.image" && artifact !== "shot.video" ||
      !uploadedImages(edit).length && !edit?.referenceVideo && !edges.some(edge => edge.to === id && (edge.label === "shot.image" || artifact === "shot.video" && videoImages.has(edge.label ?? "")));
    const adoptsUpload = edit?.adoptReference === true || (edit?.adoptReference !== false && !edit?.imageService && (
      !!artifact && products[artifact].controls?.includes("adoptReference") && artifact !== "shot.video"
      && edit?.referenceImages?.length === 1 && !edit?.sourceText?.trim() && !edit?.prompt && !edit?.promptModel
      && !(referenceOptimizer && edit?.vision)
      && !edit?.seriesReferenceIds?.length && !plannedProps.has(id)
      && !(entry?.freeCreation && edges.some(edge => edge.to === id))
      && !edges.some(edge => edge.to === id && (edge.label === "character.anchor_set" || edge.label === "prop.image"))));
    if ((edit?.vision || artifact === "review.verdict") && !adoptsUpload) {
      const choices = visionChoices(artifact ?? "", visionModels);
      const visionId = edit?.visionModel ?? defaultVisionModelId(artifact ?? "");
      const title = choices.find(choice => choice.id === visionId)?.title ?? visionId;
      const workflowCheck = workflowVisionFor(artifact ?? "");
      if (artifact === "review.verdict") models.add(title + "（" + visualVerdictLabel + "）");
      else if (workflowCheck) {
        if (artifact !== "previs.layouts" || uploadedImages(edit).length || edges.some(edge => edge.to === id && edge.label === "scene.image"))
          models.add(title + "（" + workflowCheck.label + "）");
      }
      else if (!referenceOptimizer) models.add(title + "（视觉抽检）");
      else if (!stopsNormalGen && !adoptsUpload && edit?.promptStrategy !== "original")
        models.add(referenceVisionLabel + (uploadedImages(edit).length ? " · 读图 · " : " · 文字 · ") + title);
      if (edit?.checkConsistency && referenceOptimizer && !stopsNormalGen)
        models.add(title + "（生成后跨集一致性检查，额外 1 次）");
    }
    if ((artifact !== "shot.video" || cloudVideo || videoModel === "h3") && edit?.promptStrategy !== "original" && !stopsNormalGen && !adoptsUpload && !(referenceOptimizer && edit?.vision) && (!edit?.referenceVideo || cloudVideo) && edit?.promptModel &&
        (artifact !== "cover.image" || generatedFrame))
      models.add(referenceOptimizer ? referenceVisionLabel + " · 文字 · " + edit.promptModel : edit.promptModel + "（创意提示词）");
    if (!stopsNormalGen && !adoptsUpload && !cloudVideo && generatedFrame && edit?.imageService?.startsWith(registryImagePrefix))
      models.add(edit.imageService);
    const audio = edits[id]?.voiceModel || edits[id]?.musicModel;
    if (!edits[id]?.referenceAudio && audio?.startsWith("registry-audio:")) models.add(audio.slice("registry-audio:".length));
    if (!edits[id]?.referenceAudio && edits[id]?.voiceModel === "tts-http") models.add(speechCloudModel);
    if (!edits[id]?.referenceAudio && edits[id]?.musicModel === "cloud") models.add(musicCloudModel);
  }
  return [...models];
}

export function keepResults(previous: Draft, next: Plan) {
  if (!previous.plan) return previous.results;
  const old = previous.plan;
  const oldById = new Map(old.nodes.map(node => [node.id, node]));
  const affected = new Set<string>();
  const active = activeConnections(next.edges, previous.edits, new Map(next.nodes.map(n => [n.id, n])), registryVideoPrefix);
  for (const node of next.nodes) {
    const before = oldById.get(node.id);
    const inputIds = (plan: Plan) => plan.edges.filter(edge => edge.to === node.id).map(edge => edge.from);
    const configuration = (entry: EngineNode, plan: Plan) => {
      const { shotNumber, ...params } = entry.params;
      return [entry.artifact, entry.freeCreation, entry.source, params, entry.shotIdentity ?? shotNumber, entry.pairedShot, entry.seconds, entry.scene, entry.sceneBinding, inputIds(plan)];
    };
    const shotInputsChanged = node.artifact === "shot.list" && (next.shotMode === "storyboard"
      ? old.storyboardBasis !== next.storyboardBasis : old.shotCount !== next.shotCount);
    const changed = !before || shotInputsChanged ||
      JSON.stringify(configuration(before, old)) !== JSON.stringify(configuration(node, next));
    if (changed && !(previous.edits[node.id]?.mediaRevision || previous.edits[node.id]?.adoptReference))
      for (const id of affectedNodes({ ...next, edges: [...active] }, node.id)) affected.add(id);
  }
  const results = { ...previous.results };
  for (const node of next.nodes) {
    const result = previous.results[node.id];
    if (node.source !== undefined && node.source !== oldById.get(node.id)?.source) {
      // This slot now shows the imported text. The prior generation remains in run history.
      delete results[node.id];
    } else if (result?.type === node.artifact) results[node.id] = updateShotNumber(node, result);
  }
  return markResults(results, affected);
}

export function markResults(results: Draft["results"], affected: Iterable<string>) {
  const retained = { ...results };
  for (const id of affected) {
    if (retained[id]?.status === "ready") retained[id] = { ...retained[id], needsUpdate: true };
  }
  return retained;
}

export function checkedRunResults(
  run: NonNullable<Run["result"]>, draft: Draft, versions: Record<string, string> | undefined,
): Draft["results"] {
  const nodes = new Map(draft.plan?.nodes.map(node => [node.id, node]));
  return Object.fromEntries(Object.entries(run.nodes).flatMap(([id, result]) => {
    const node = nodes.get(id);
    if (!node || result.type && result.type !== node.artifact) return [];
    const current = result.inputVersion ? result.inputVersion === versions?.[id] : run.planHash === draft.plan?.hash;
    if (!current && (result.status !== "ready" || draft.results[id]?.status === "ready")) return [];
    return [[id, current ? result : updateShotNumber(node, { ...result, needsUpdate: true })]];
  }));
}

export function retainBetterVersion(draft: Draft, incoming: Draft["results"]): Draft {
  let edits = draft.edits;
  for (const [id, candidate] of Object.entries(incoming)) {
    const keep = candidate.retainedVersion;
    const output = candidate.value as { generationDetails?: { frameFormat?: { region?: Region } }[] } | undefined;
    if (!keep && candidate.status === "ready" && !candidate.needsUpdate && !edits[id]?.mediaRevision &&
        candidate.mediaRevision && output?.generationDetails?.some(d => d.frameFormat?.region)) {
      edits = { ...edits, [id]: { ...edits[id], mediaRevision: candidate.mediaRevision } };
    }
    if (!keep || candidate.needsUpdate || candidate.status !== "ready" || edits[id]?.mediaRevision) continue;
    edits = { ...edits, [id]: { ...edits[id], mediaRevision: keep.mediaRevision } };
    incoming[id] = { status: "ready", type: candidate.type, ...keep, keptAfterRepair: true };
  }
  return edits === draft.edits ? draft : { ...draft, edits };
}

export function attachOpinion(draft: Draft, target: string, revision: string, second: import("./engineControls").FrameOpinion) {
  const row = draft.results[target];
  const value = row?.value as { visualReview?: VisualReview } | undefined;
  const report = value?.visualReview;
  if (!report?.contract || row.mediaRevision !== revision || row.needsUpdate || !second.assessment) return draft;
  const confirmed = second.assessment.action === "repair";
  const priority = { level: confirmed ? "major" : "verify", assessment: second.assessment,
    label: confirmed ? "两次抽检确认同一问题，待确认返工" : "意见不一致或证据不足，请人工核对" };
  return { ...draft, results: { ...draft.results, [target]: { ...row, value: { ...value,
    visualReview: { ...report, priority, secondOpinion: second } } } } };
}

export function mergeResults(results: Draft["results"], incoming: Draft["results"], plan: Plan, runId?: string) {
  const changed = handoffChanges(plan.edges, results, incoming);
  const merged = markResults(results, changed);
  for (const [id, result] of Object.entries(incoming)) {
    const old = merged[id];
    if (old?.status === "ready" && result.status !== "ready") {
      merged[id] = { ...old, lastAttempt: result.error };
    } else {
      merged[id] = result.status === "ready" && runId && !result.keptAfterRepair ? { ...result, runId } : result;
    }
  }
  return merged;
}

export function displayResult(saved?: Result, current?: Result, artifact?: string) {
  const previous = saved?.type && artifact && saved.type !== artifact ? undefined : saved;
  if (!current) return previous;
  return current.status !== "ready" && previous?.status === "ready"
    ? { ...previous, lastAttempt: current.error } : current;
}

export function updateShotNumber(node: EngineNode, result: Result): Result {
  return node.shotIdentity && result.value && "shotNumber" in Object(result.value)
    ? { ...result, value: { ...result.value as object, shotNumber: node.params.shotNumber } } : result;
}

export function applyReplanDraft(
  previous: Draft,
  replan: { request: PlanRequest; plan: Plan; reason?: string; inheritedEdits?: Draft["edits"] },
  incoming: Draft["results"],
  runId: string,
  options?: { clearRunId?: boolean; clearNodeId?: string },
): Draft {
  const { request, plan: next } = replan;
  const nodes = new Map(next.nodes.map(node => [node.id, node]));
  const inheritedPrevisEdit = previous.edits[`previs.layouts:${request.episodeId}`];
  const inherited = inheritedPrevisEdit ? next.nodes.flatMap(node =>
    node.artifact === "previs.layouts" && node.scope === "shot" ? [[node.id, inheritedPrevisEdit] as const] : []) : [];
  const previousFrameModels = (previous.request?.shotLayout ?? [])
    .map(shot => previous.edits[`shot.image:${shot.id}`]?.imageService);
  const frameModel = previousFrameModels[0];
  if (frameModel && previousFrameModels.every(model => model === frameModel)) {
    for (const node of next.nodes) {
      if (node.artifact === "shot.image" && node.shotIdentity && !previous.edits[node.id]) {
        inherited.push([node.id, { imageService: frameModel }]);
      }
    }
  }
  const shotNumbers = new Map(next.nodes.flatMap(node => node.shotIdentity && node.params.shotNumber
    ? [[node.shotIdentity.id, node.params.shotNumber] as const] : []));
  const nodeRuns = previous.nodeRuns
    ? Object.fromEntries(Object.entries(previous.nodeRuns).filter(([id]) => id !== options?.clearNodeId && nodes.has(id)))
    : undefined;
  return {
    ...previous,
    runId: options?.clearRunId ? undefined : previous.runId,
    nodeRuns,
    request,
    plan: next,
    edits: { ...Object.fromEntries(inherited), ...replan.inheritedEdits, ...Object.fromEntries(Object.entries(previous.edits).filter(([id]) => nodes.has(id))) },
    productEdits: previous.productEdits && Object.fromEntries(Object.entries(previous.productEdits).filter(([id]) => nodes.has(id))),
    continuityEdits: previous.continuityEdits && Object.fromEntries(Object.entries(previous.continuityEdits)
      .flatMap(([id, change]) => shotNumbers.has(id) ? [[id, { ...change, shotNumber: shotNumbers.get(id)! }]] : [])),
    results: mergeResults(keepResults(previous, next), Object.fromEntries(Object.entries(incoming)
      .flatMap(([id, value]) => nodes.has(id) ? [[id, updateShotNumber(nodes.get(id)!, value)]] : [])), next, runId),
  };
}
