import { useCallback, useEffect, useId, useMemo, useRef, useState, type ClipboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import type { CharacterState } from "@aora-bot/react";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Check, ChevronDown, ChevronUp, Download, FolderOpen, Globe, MousePointer2, Play, Plus, Search, SlidersHorizontal, TextCursorInput, Upload, UsersRound, Video, X } from "lucide-react";
import catalog from "../../../../contracts/engines.json";
import { listSeriesAssets, listSeriesCharacters, readJson, renderPrevisPreview, saveSeriesCharacter, seriesAssetsKey, seriesCharactersKey, updateSeriesAssets, uploadWorkflowAudio, uploadWorkflowFrame, uploadWorkflowVideo,
  collectWorkspace,
  type CanvasImageChoice, type CanvasMediaModels, type CanvasModelChoice, type CanvasVisionModels, type CharacterReference, type NodeWorkflowResult,
  type PrevisEdit, type PrevisLayout, type ReferencePromptDetails } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import type { Board, Position } from "../../shared/workspace";
import { openWorkspaceLocation, replaceWorkspaceLocation, startWindowDrag, withOpenDirector, workspaceEditingHref, workspacePrevisHref,
  type DirectorView } from "../../app/AppNavigation";
import { ProductionCanvas } from "./ProductionCanvas";
import { EnginePicker, type EngineOption } from "./EnginePicker";
import { ModelMenu, ModelSampling, textPreset, type Effort, type Tuning } from "./ModelTuning";
import { defaultProducts, enginePlanStorageKey, initialEnginePlanRequest, previewEnginePlan, type EngineNode, type EnginePlan as Plan, type EpisodeScript,
  type EnginePlanRequest as PlanRequest } from "./enginePlan";
import { ShowrunnerDialog } from "./ShowrunnerDialog";
import { DirectorDrawer, type DirectorCanvasPicker, type DirectorChange, type DirectorContext } from "./DirectorDrawer";
import { NavigationAction } from "../../app/NavigationAction";
import type { DirectorMentionHandle } from "./DirectorComposer";
import { useCanvasHistory, type CanvasChange } from "./canvasHistory";
import { SeriesAssetLibrary, type SeriesContext } from "./SeriesAssetLibrary";
import { WebReferenceSearch } from "./WebReferenceSearch";
import { TimelineEditor, TimelineHeader, type TimelineEdit, type TimelineSource } from "./TimelineEditor";
import {
  alternateEditModel, applyContinuityEdit, checkLabels, defaultVisionModelId, handNames, issueLabels,
  maxImageReferences, modelLabels, musicCloudModel, numberControls, outputResolution, referenceVisionLabel,
  referenceVisionProducts, registryImagePrefix, registryVideoPrefix, seriesEditModel, seriesEditTitle,
  speechCloudModel, textControls, videoModelGroups, visualColorOptions, visualLightingOptions, visualReviewLabels,
  visualStyleOptions, visualVerdictLabel, workflowVision, workflowVisionFor,
  type ContinuityEdits, type ContinuityIssue, type ContinuityPair, type Control, type ModelField, type NodeEdit,
  type ReferenceKind, type VisualReview, type WebReferenceSource,
} from "./engineControls";
import { applyPrevisEdit, previsLayouts, previsRenderedMedia, previsRevision, workflowAudio, workflowClip, workflowImage } from "../canvas/nodeWorkflow";
import type { PrevisSession } from "./graphDraft";
import { workflowPorts } from "./workflowContracts";
import { PrevisPage, type LivePrevis, type PrevisGenerated } from "../inspector/PrevisPage";
import { WorkflowProductPreview } from "../inspector/WorkflowProductPreview";
import { WorkflowTextEditor, type EditedText } from "../inspector/WorkflowTextEditor";
import { workflowArtifact } from "./workflowArtifact";
import type { TextModel } from "../crew/roles";
import "./engineWorkspace.css";

type Evidence = { provider: string; model: string; engine: string; implementations?: string[] };
type Result = NodeWorkflowResult["nodes"][string] & {
  cacheHit?: boolean; evidence?: Evidence; costCny?: number | null; seconds?: number;
  needsUpdate?: boolean; lastAttempt?: string; runId?: string; textRevision?: string; inputVersion?: string;
};
type Run = { state: string; stage?: string; error?: string; activeNodeId?: string | null; activeNodeIds?: string[];
  recovery?: { scope: Execution; inFlight?: string[] }; result?: {
  planHash: string; nodes: Record<string, Result>; replan?: { request: PlanRequest; plan: Plan; reason?: string }; assetWarning?: string;
} };
type PrevisEvent = { nodeId: string; index: number; total: number; layout: PrevisLayout };
type Execution = { target?: string; downstream?: boolean; force?: boolean; reuseInputs?: boolean;
  reviewAroundShotId?: string; repairFrameNodeId?: string; directorRequireReview?: boolean; recoverFrom?: string };
type InspectorTab = "prompt" | "parameters";
type PendingEngine = { engine: string; position: Position; from?: string };
type Draft = {
  request?: PlanRequest; plan?: Plan; edits: Record<string, NodeEdit>; results: Record<string, Result>;
  pendingEngines?: Record<string, PendingEngine>;
  productEdits?: Record<string, Record<string, NodeEdit>>;
  artifactNames?: Record<string, Record<string, string>>;
  runId?: string;
  runHistory?: string[];
  interruptedRuns?: Record<string, NonNullable<Run["recovery"]>>;
  nodeRuns?: Record<string, string>;
  previsSessions?: Record<string, PrevisSession>;
  continuityEdits?: ContinuityEdits;
};
const blank: Draft = { edits: {}, results: {} };
const AUTO_RUN_KEY = "littlecrew.workspace.autoRun";
const AUTO_RUN_EVENT = "lc-workspace-auto-run";
function readAutoRun() {
  try { return localStorage.getItem(AUTO_RUN_KEY) === "true"; }
  catch { return false; }
}
const fitPadding = () => ({ x: "28px", top: "32px", bottom: "32px" } as const);
const engineKind = (engine: string): Board["items"][number]["kind"] =>
  engine === "compose" ? "film" : engine === "video" ? "shot" : engine === "image" ? "scene" : "data";
// Existing generated plans use 185px lanes. Leave manual positions in canvas coordinates.
const plannedLaneHeight = 185;
const previewLaneHeight = 308;
function engineNodePosition(node: EngineNode, manual?: boolean): Position {
  if (manual || node.id.includes(":manual-")) return node.position;
  const lane = (node.position.y - 90) / plannedLaneHeight;
  return Number.isInteger(lane) && lane >= 0 ? { x: node.position.x, y: 90 + lane * previewLaneHeight } : node.position;
}
const engines = catalog.engines as Record<string, { title: string; products: Record<string, {
  title: string; scope: string; provider: string; references?: ReferenceKind[]; controls?: Control[]; multipleImages?: boolean;
  webReferenceSearch?: boolean;
}> }>;
const productTitles = Object.fromEntries(Object.values(engines).flatMap(group =>
  Object.entries(group.products).map(([id, product]) => [id, product.title])));
const products = Object.assign({}, ...Object.values(engines).map(entry => entry.products)) as typeof engines[string]["products"];
const uploadedImages = (edit?: NodeEdit) => edit?.referenceImages ?? (edit?.referenceImage ? [edit.referenceImage] : []);
function removeImageMention(text: string | undefined, number: number) {
  return text?.replace(/@图片([1-9][0-9]*)/g, (mention, raw: string) => {
    const index = Number(raw);
    return index === number ? `原图片${number}（已移除）` : index > number ? `@图片${index - 1}` : mention;
  });
}
function shiftLibraryMentions(edit: NodeEdit, newImages: number) {
  const first = uploadedImages(edit).length + 1;
  const end = first + (edit.seriesReferenceIds?.length ?? 0);
  return edit.sourceText?.replace(/@图片([1-9][0-9]*)/g, (mention, raw: string) => {
    const index = Number(raw);
    return index >= first && index < end ? `@图片${index + newImages}` : mention;
  });
}
function isPureSeriesReuse(edit?: NodeEdit) {
  return !!(
    edit?.seriesAssetId && edit.seriesRevision === undefined && !edit.sourceText?.trim()
    && !edit.prompt && !uploadedImages(edit).length && edit.adoptReference !== true
  );
}
function editorFields(node?: EngineNode, edit?: NodeEdit) {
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
    canPrompt: controls.includes("prompt") && (!modelFields.includes("model") || !!edit?.model),
    parameters: (spec?.controls ?? []).filter(key => !Object.hasOwn(modelLabels, key) && !["prompt", "adoptReference", "vision", "temperature"].includes(key)),
  } as const;
}
const phaseOrder = new Map(catalog.phases.flat().map((artifact, index) => [artifact, index]));

function accepts(from: string, to: string) {
  const upstream = phaseOrder.get(from), downstream = phaseOrder.get(to);
  if (upstream === undefined || downstream === undefined || upstream >= downstream) return false;
  const ports = workflowPorts(products[to]?.provider, to);
  return !!ports && (ports.required.includes(from) || ports.optional.includes(from));
}

function linkError(from?: EngineNode, to?: EngineNode) {
  if (!from || !to || from.id === to.id) return "请选择另一个引擎节点";
  if (to.source !== undefined) return "这个节点已直接导入内容，无需连接输入";
  if (!accepts(from.artifact, to.artifact)) return `${to.title}不接收${productTitles[from.artifact]}`;
  if (from.scope === "shot" && to.scope === "shot" && from.target !== to.target) return "逐镜节点需连接同一镜头编号";
  return "";
}

const referenceSpecs = {
  referenceImage: { icon: Upload, name: "参考图", upload: "上传图片", accept: "image/jpeg,image/png,image/webp" },
  referenceVideo: { icon: Video, name: "视频", upload: "上传视频", accept: ".mp4,.mov,video/mp4,video/quicktime" },
  referenceAudio: { icon: AudioLines, name: "音频（WAV）", upload: "上传音频（WAV）", accept: ".wav,audio/wav" },
};

function clipboardReferenceKind(file: File): ReferenceKind | undefined {
  const extension = file.name.toLowerCase().match(/\.[^.]+$/)?.[0];
  return (Object.keys(referenceSpecs) as ReferenceKind[]).find(kind =>
    referenceSpecs[kind].accept.split(",").some(format => format === file.type || format === extension)
  ) ?? (extension && [".jpg", ".jpeg", ".png", ".webp"].includes(extension) ? "referenceImage" : undefined);
}

function positionEngineMenu(menu: HTMLDivElement | null, trigger: HTMLElement, rows: number) {
  if (!menu) return;
  const anchor = trigger.getBoundingClientRect();
  const height = Math.min(280, rows * 36 + 12, window.innerHeight - 16);
  const preferredTop = anchor.bottom + height + 14 <= window.innerHeight ? anchor.bottom + 6 : anchor.top - height - 6;
  menu.style.left = `${Math.max(8, Math.min(anchor.left, window.innerWidth - 216))}px`;
  menu.style.top = `${Math.max(8, Math.min(preferredTop, window.innerHeight - height - 8))}px`;
}

function ReferencePreviewImage({ src, alt }: { src: string; alt: string }) {
  const [preview, setPreview] = useState<{ left: number; top: number; width: number; height: number }>();
  const close = useCallback(() => setPreview(undefined), []);

  useEffect(() => {
    if (!preview) return;
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [close, preview]);

  function open(image: HTMLImageElement) {
    if (!image.naturalWidth) return;
    const bounds = image.getBoundingClientRect();
    const gap = 12;
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const ratio = image.naturalWidth / image.naturalHeight;
    const width = Math.min(460, vw - gap * 2, Math.min(380, vh - gap * 2) * ratio);
    const height = width / ratio;
    const clamp = (value: number, limit: number, size: number) => Math.max(gap, Math.min(value, limit - size - gap));
    const right = bounds.right + gap;
    const left = bounds.left - gap - width;
    const beside = right + width <= vw - gap || left >= gap;
    setPreview({
      width, height,
      left: beside ? (right + width <= vw - gap ? right : left) : clamp(bounds.left + (bounds.width - width) / 2, vw, width),
      top: beside ? clamp(bounds.top + (bounds.height - height) / 2, vh, height)
        : clamp(bounds.top >= height + gap * 2 ? bounds.top - height - gap : bounds.bottom + gap, vh, height),
    });
  }

  return <>
    <img src={src} alt={alt} className="engine-reference-image" tabIndex={0}
      onPointerEnter={event => { if (event.pointerType !== "touch") open(event.currentTarget); }}
      onPointerLeave={close} onFocus={event => open(event.currentTarget)} onBlur={close}
      onKeyDown={event => { if (event.key === "Escape" && preview) { event.stopPropagation(); close(); } }} />
    {preview && createPortal(<div className="engine-reference-zoom" style={preview} aria-hidden="true">
      <img src={src} alt="" />
    </div>, document.body)}
  </>;
}

function AddReference({ kinds, multipleImages, disabled, imagesFull, onUpload, onLibrary, onCanvas, onSearch }: {
  kinds: ReferenceKind[]; multipleImages: boolean; disabled: boolean; imagesFull: boolean;
  onUpload: (kind: ReferenceKind, files: File[]) => void;
  onLibrary?: () => void; onCanvas?: () => void; onSearch?: () => void;
}) {
  const id = useId();
  const inputs = useRef<Partial<Record<ReferenceKind, HTMLInputElement | null>>>({});
  const popover = useRef<HTMLDivElement>(null);
  const canUpload = kinds.some(kind => kind !== "referenceImage" || !imagesFull);
  const rows = kinds.length + Number(!!onLibrary) + Number(!!onCanvas) + Number(!!onSearch);
  const choose = (action: () => void) => {
    popover.current?.hidePopover();
    action();
  };
  return <>
    <button type="button" className="engine-reference-add" aria-label="添加素材" title="添加素材，也可在输入区粘贴文件" popoverTarget={id} disabled={disabled || !canUpload && !onSearch}
      onClick={event => positionEngineMenu(popover.current, event.currentTarget, rows)}><Plus size={22} /></button>
    <div ref={popover} id={id} popover="auto" className="engine-reference-menu" aria-label="素材来源">
      {kinds.map(kind => {
        const { icon: Icon, upload } = referenceSpecs[kind];
        return <button key={kind} type="button" disabled={disabled || kind === "referenceImage" && imagesFull}
          onClick={() => choose(() => inputs.current[kind]?.click())}><Icon size={16} />{upload}</button>;
      })}
      {onLibrary && <button type="button" disabled={disabled || !canUpload} onClick={() => choose(onLibrary)}><FolderOpen size={16} />从资产库添加</button>}
      {onCanvas && <button type="button" disabled={disabled || imagesFull} onClick={() => choose(onCanvas)}><MousePointer2 size={16} />从画布选择</button>}
      {onSearch && <button type="button" disabled={disabled} onClick={() => choose(onSearch)}><Globe size={16} />网页搜索</button>}
    </div>
    {kinds.map(kind => <input key={kind} ref={input => { inputs.current[kind] = input; }} type="file" hidden
      aria-label={referenceSpecs[kind].upload} multiple={kind === "referenceImage" && multipleImages}
      accept={referenceSpecs[kind].accept} disabled={disabled} onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        event.currentTarget.value = "";
        if (files.length) onUpload(kind, files);
      }} />)}
  </>;
}

function DirectProductButton({ kind, disabled, onUpload }: {
  kind: ReferenceKind; disabled: boolean; onUpload: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <Button type="button" variant="ghost" disabled={disabled} onClick={() => input.current?.click()}
      title="直接上传文件作为本节点产物，并供下游节点使用">
      <Upload size={14} />直接上传产物
    </Button>
    <input ref={input} type="file" hidden accept={referenceSpecs[kind].accept} disabled={disabled}
      onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        event.currentTarget.value = "";
        if (files.length) onUpload(files);
      }} />
  </>;
}

function DirectScriptButton({ disabled, onUpload }: { disabled: boolean; onUpload: (file: File) => void }) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <Button type="button" variant="ghost" disabled={disabled} onClick={() => input.current?.click()}
      title="上传剧本文本（.txt / .md）直接作为本节点产物，并供下游节点使用">
      <Upload size={14} />直接上传剧本产物
    </Button>
    <input ref={input} type="file" hidden accept=".txt,.md,text/plain,text/markdown" disabled={disabled}
      onChange={event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = "";
        if (file) onUpload(file);
      }} />
  </>;
}

function ProductMenu({ options, value, disabled, onChange }: {
  options: Array<{ id: string; title: string; unavailable?: string }>;
  value?: string; disabled: boolean; onChange: (value: string) => void;
}) {
  const id = useId();
  const popover = useRef<HTMLDivElement>(null);
  const title = options.find(option => option.id === value)?.title;
  return <footer className="engine-product-footer">
    <button type="button" className="engine-product-trigger" aria-label={title ? `切换产物，当前为${title}` : "选择产物"}
      popoverTarget={id} disabled={disabled} onClick={event => positionEngineMenu(popover.current, event.currentTarget, options.length)}>
      {title ?? "选择产物"}<ChevronDown size={14} />
    </button>
    <div ref={popover} id={id} popover="auto" className="engine-reference-menu engine-product-menu" aria-label="可选产物">
      {options.map(option => <button type="button" key={option.id} data-product={option.id}
        aria-current={option.id === value ? true : undefined} disabled={!!option.unavailable}
        onClick={() => { popover.current?.hidePopover(); onChange(option.id); }}>
        <span>{option.title}{option.unavailable && <small> · {option.unavailable}</small>}</span>
        {option.id === value && <Check size={15} aria-hidden="true" />}
      </button>)}
    </div>
  </footer>;
}

function sourcePlaceholder(artifact: string) {
  if (artifact === "shot.voice") return "输入旁白，或每行填写「角色：台词」";
  if (artifact === "shot.music") return "输入配乐气氛与风格";
  if (artifact === "prop.image") return "例如：一部黑色转盘电话，沿用参考图的外壳形状，保留磨损和电木材质";
  if (artifact === "previs.layouts") return "例如：全景，@林夏 站在站台中央，相机缓慢推进";
  if (artifact === "episode.master") return "";
  if (artifact.startsWith("review.") || artifact === "compliance.report" || artifact === "continuity.report") return "";
  return "输入剧本、创作提示或画面描述…";
}

function InlinePrompt({ value, placeholder, references, disabled, onChange }: {
  value: string; placeholder: string; references: string[]; disabled: boolean; onChange: (value: string) => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const [active, setActive] = useState<{ start: number; end: number; query: string }>();
  const matches = active ? references.filter(label => label.startsWith(active.query)) : [];

  function updateMention(element: HTMLTextAreaElement) {
    const end = element.selectionStart;
    const match = element.value.slice(0, end).match(/@([^\s@，。；、！？：]*)$/);
    setActive(match ? { start: end - match[0].length, end, query: match[1] } : undefined);
  }

  function insert(label: string) {
    if (!active) return;
    const mention = `@${label} `;
    const cursor = active.start + mention.length;
    onChange(value.slice(0, active.start) + mention + value.slice(active.end));
    setActive(undefined);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(cursor, cursor);
    });
  }

  return <div className="engine-inline-composer">
    <textarea ref={input} className="engine-inline-prompt" aria-label="输入内容" value={value} placeholder={placeholder}
      rows={3} maxLength={12000} disabled={disabled} onClick={event => updateMention(event.currentTarget)}
      onBlur={() => setActive(undefined)}
      onChange={event => {
        onChange(event.target.value);
        updateMention(event.currentTarget);
      }}
      onKeyDown={event => {
        if (!matches.length || event.nativeEvent.isComposing) return;
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          insert(matches[0]);
        } else if (event.key === "Escape") {
          event.stopPropagation();
          setActive(undefined);
        }
      }} />
    {!!matches.length && <div className="engine-inline-mentions" role="group" aria-label="引用素材">
      {matches.map(label => <button type="button" key={label} onPointerDown={event => event.preventDefault()}
        onClick={() => insert(label)}>@{label}</button>)}
    </div>}
  </div>;
}

function hasNodeInput(node: EngineNode, plan?: Plan) {
  return node.source !== undefined || !!sourcePlaceholder(node.artifact) ||
    !!products[node.artifact].references?.length || !!plan?.edges.some(edge => edge.to === node.id);
}

const post = <T,>(url: string, data: unknown) => readJson<T>(url, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

function restore(value: string | null): Draft {
  try { return JSON.parse(value || "null") ?? blank; }
  catch { return blank; }
}

function selectedPrevisNode(key: string): string | null {
  try { return sessionStorage.getItem(key); } catch { return null; }
}

function affectedNodes(plan: Plan, target: string) {
  const affected = new Set([target]);
  for (const id of affected) {
    for (const edge of plan.edges) if (edge.from === id) affected.add(edge.to);
  }
  return affected;
}

function relatedToActiveNodes(edges: Plan["edges"], active: Set<string>) {
  const related = new Set(active);
  for (const [from, to] of [["from", "to"], ["to", "from"]] as const) {
    const visited = new Set(active);
    for (const id of visited) {
      for (const edge of edges) if (edge[from] === id) visited.add(edge[to]);
    }
    for (const id of visited) related.add(id);
  }
  return related;
}

function usesConnection(edge: Plan["edges"][number], edits: Draft["edits"], target?: string) {
  const edit = edits[edge.to];
  const { inputMode, referenceVideo, seriesRevision, adoptReference, timelineEdit, videoModel, textRevision } = edit ?? {};
  if (inputMode === "manual" || isPureSeriesReuse(edit) || seriesRevision !== undefined || adoptReference === true || textRevision) return false;
  if (target === "episode.master" && timelineEdit && ["shot.video", "shot.voice", "shot.music"].includes(edge.label ?? "")) return false;
  if (target === "previs.layouts" && edge.label === "scene.image")
    return !!edits[edge.to]?.vision && !uploadedImages(edits[edge.to]).length;
  if (target !== "shot.video") return true;
  const localClip = referenceVideo && !videoModel?.startsWith(registryVideoPrefix);
  return !(edge.label === "shot.image" && (uploadedImages(edits[edge.to]).length || localClip) ||
    edge.label === "previs.layouts" && localClip);
}

function visionChoices(artifact: string, models: CanvasVisionModels) {
  return models[artifact === "review.verdict" ? "verdict"
    : workflowVisionFor(artifact)?.catalog ?? referenceVisionProducts[artifact] ?? "review"] ?? [];
}

function executionInputs(plan: Plan, edits: Draft["edits"], { target, downstream, reuseInputs }: Execution) {
  const artifacts = new Map(plan.nodes.map(node => [node.id, node.artifact]));
  const edges = plan.edges.filter(edge => usesConnection(edge, edits, artifacts.get(edge.to)));
  const scope = target ? downstream ? affectedNodes({ ...plan, edges }, target) : new Set([target]) : new Set(plan.nodes.map(node => node.id));
  if (!reuseInputs) {
    for (const id of scope) {
      for (const edge of edges) if (edge.to === id) scope.add(edge.from);
    }
  }
  return { scope, artifacts, edges };
}

function modelUses(plan: Plan | undefined, edits: Draft["edits"], execution: Execution, visionModels: CanvasVisionModels) {
  if (!plan) return [];
  const { scope, artifacts, edges } = executionInputs(plan, edits, execution);
  const plannedProps = new Set(plan.nodes.filter(node => node.prop).map(node => node.id));
  const models = new Set<string>();
  for (const id of scope) {
    if (edits[id]?.textRevision) continue;
    if (edits[id]?.seriesRevision?.trim()) models.add(seriesEditTitle(edits[id].revisionModel));
    const edit = edits[id];
    const artifact = artifacts.get(id);
    const referenceOptimizer = !!referenceVisionProducts[artifact ?? ""];
    const stopsNormalGen = isPureSeriesReuse(edit) || edit?.seriesRevision !== undefined;
    const cloudVideo = artifact === "shot.video" && edit?.adoptReference !== true && edit?.videoModel?.startsWith(registryVideoPrefix);
    if (cloudVideo && edit?.videoModel) models.add(edit.videoModel);
    if (artifact !== "review.verdict" && edit?.model) models.add(edit.model);
    const generatedFrame = artifact !== "cover.image" && artifact !== "shot.video" ||
      !uploadedImages(edit).length && !edit?.referenceVideo && !edges.some(edge => edge.to === id && edge.label === "shot.image");
    const adoptsUpload = edit?.adoptReference === true || (edit?.adoptReference !== false && !edit?.imageService && (
      !!artifact && products[artifact].controls?.includes("adoptReference") && artifact !== "shot.video"
      && edit?.referenceImages?.length === 1 && !edit?.sourceText?.trim() && !edit?.prompt && !edit?.promptModel
      && !(referenceOptimizer && edit?.vision)
      && !edit?.seriesReferenceIds?.length && !plannedProps.has(id)
      && !edges.some(edge => edge.to === id && (edge.label === "character.anchor_set" || edge.label === "prop.image"))));
    if ((edit?.vision || artifact === "review.verdict") && !adoptsUpload) {
      const choices = visionChoices(artifact ?? "", visionModels);
      const visionId = edit?.visionModel ?? defaultVisionModelId;
      const title = choices.find(choice => choice.id === visionId)?.title ?? visionId;
      const workflowCheck = workflowVisionFor(artifact ?? "");
      if (artifact === "review.verdict") models.add(title + "（" + visualVerdictLabel + "）");
      else if (workflowCheck) {
        if (artifact !== "previs.layouts" || uploadedImages(edit).length || edges.some(edge => edge.to === id && edge.label === "scene.image"))
          models.add(title + "（" + workflowCheck.label + "）");
      }
      else if (!referenceOptimizer) models.add(title + "（视觉抽检）");
      else if (!stopsNormalGen && !adoptsUpload)
        models.add(referenceVisionLabel + (uploadedImages(edit).length ? " · 读图 · " : " · 文字 · ") + title);
    }
    if (!stopsNormalGen && !adoptsUpload && !(referenceOptimizer && edit?.vision) && (!edit?.referenceVideo || cloudVideo) && edit?.promptModel &&
        (artifact !== "cover.image" || generatedFrame))
      models.add(referenceOptimizer ? referenceVisionLabel + " · 文字 · " + edit.promptModel : edit.promptModel + "（创意提示词）");
    if (!stopsNormalGen && !adoptsUpload && !cloudVideo && generatedFrame && edit?.imageService?.startsWith(registryImagePrefix))
      models.add(edit.imageService);
    if (!edits[id]?.referenceAudio && edits[id]?.voiceModel === "tts-http") models.add(speechCloudModel);
    if (!edits[id]?.referenceAudio && edits[id]?.musicModel === "cloud") models.add(musicCloudModel);
  }
  return [...models];
}

function keepResults(previous: Draft, next: Plan) {
  if (!previous.plan) return previous.results;
  const old = previous.plan;
  const oldById = new Map(old.nodes.map(node => [node.id, node]));
  const affected = new Set<string>();
  for (const node of next.nodes) {
    const before = oldById.get(node.id);
    const inputIds = (plan: Plan) => plan.edges.filter(edge => edge.to === node.id).map(edge => edge.from);
    const configuration = (entry: EngineNode, plan: Plan) => {
      const { shotNumber, ...params } = entry.params;
      return [entry.artifact, entry.source, params, entry.shotIdentity ?? shotNumber, entry.seconds, entry.scene, inputIds(plan)];
    };
    const shotInputsChanged = node.artifact === "shot.list" && (next.shotMode === "storyboard"
      ? old.storyboardBasis !== next.storyboardBasis : old.shotCount !== next.shotCount);
    const changed = !before || shotInputsChanged ||
      JSON.stringify(configuration(before, old)) !== JSON.stringify(configuration(node, next));
    if (changed) for (const id of affectedNodes(next, node.id)) affected.add(id);
  }
  const results = { ...previous.results };
  for (const node of next.nodes) {
    const result = previous.results[node.id];
    if (result?.type === node.artifact) results[node.id] = updateShotNumber(node, result);
  }
  return markResults(results, affected);
}

function markResults(results: Draft["results"], affected: Iterable<string>) {
  const retained = { ...results };
  for (const id of affected) {
    if (retained[id]?.status === "ready") retained[id] = { ...retained[id], needsUpdate: true };
  }
  return retained;
}

function checkedRunResults(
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

function mergeResults(results: Draft["results"], incoming: Draft["results"], plan: Plan, runId?: string) {
  const changed = new Set<string>();
  for (const [id, result] of Object.entries(incoming)) {
    if (!result.needsUpdate && result.status === "ready" && JSON.stringify(result.value) !== JSON.stringify(results[id]?.value)) {
      for (const downstream of affectedNodes(plan, id)) if (downstream !== id) changed.add(downstream);
    }
  }
  const merged = markResults(results, changed);
  for (const [id, result] of Object.entries(incoming)) {
    const old = merged[id];
    if (old?.status === "ready" && result.status !== "ready") {
      merged[id] = { ...old, lastAttempt: result.error };
    } else {
      merged[id] = result.status === "ready" && runId ? { ...result, runId } : result;
    }
  }
  return merged;
}

function displayResult(saved?: Result, current?: Result, artifact?: string) {
  const previous = saved?.type && artifact && saved.type !== artifact ? undefined : saved;
  if (!current) return previous;
  return current.status !== "ready" && previous?.status === "ready"
    ? { ...previous, lastAttempt: current.error } : current;
}

function updateShotNumber(node: EngineNode, result: Result): Result {
  return node.shotIdentity && result.value && "shotNumber" in Object(result.value)
    ? { ...result, value: { ...result.value as object, shotNumber: node.params.shotNumber } } : result;
}

function applyReplanDraft(
  previous: Draft,
  replan: { request: PlanRequest; plan: Plan; reason?: string },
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
    edits: { ...Object.fromEntries(inherited), ...Object.fromEntries(Object.entries(previous.edits).filter(([id]) => nodes.has(id))) },
    productEdits: previous.productEdits && Object.fromEntries(Object.entries(previous.productEdits).filter(([id]) => nodes.has(id))),
    continuityEdits: previous.continuityEdits && Object.fromEntries(Object.entries(previous.continuityEdits)
      .flatMap(([id, change]) => shotNumbers.has(id) ? [[id, { ...change, shotNumber: shotNumbers.get(id)! }]] : [])),
    results: mergeResults(keepResults(previous, next), Object.fromEntries(Object.entries(incoming)
      .flatMap(([id, value]) => nodes.has(id) ? [[id, updateShotNumber(nodes.get(id)!, value)]] : [])), next, runId),
  };
}

export function EngineWorkspace({ id, code, title, presetType, canvasHref, canvasHeading, visible, previs, showrunner, editing, series, sourceScript, textModels = [], imageServices = [], mediaModels = {}, visionModels = {} }: {
  id: string; code: string; title: string; presetType: NonNullable<Board["engineWorkflow"]>;
  sourceScript?: string;
  canvasHref: string; canvasHeading: ReactNode; visible: boolean; previs?: { nodeId: string | null; shotId: string | null };
  showrunner?: { open: boolean; host: HTMLDivElement | null; view: DirectorView; onToggleView?: () => void;
    onClose?: () => void; onExpression?: (state?: CharacterState) => void; openCanvas: (keepDirector: boolean) => void;
    createEpisodes?: (request: PlanRequest, episodes: EpisodeScript[]) => void; seriesPending?: boolean; seriesError?: string;
    nextEpisodeId?: () => string; createProduction?: (change: DirectorChange) => Promise<void> } & DirectorCanvasPicker;
  editing?: { nodeId: string | null; onClose: () => void };
  series?: SeriesContext;
  textModels?: TextModel[]; imageServices?: CanvasImageChoice[]; mediaModels?: CanvasMediaModels; visionModels?: CanvasVisionModels;
}) {
  const storageKey = enginePlanStorageKey(id);
  const selectionKey = storageKey + ":active-previs";
  const [initialDraft] = useState(() => {
    try {
      const value = localStorage.getItem(storageKey);
      return { value, draft: restore(value) };
    } catch { return { value: null, draft: blank }; }
  });
  const [draft, setDraftState] = useState(initialDraft.draft);
  const latestDraft = useRef(draft);
  const storedDraft = useRef(initialDraft.value);
  const readLatestDraft = useCallback(() => {
    try {
      const value = localStorage.getItem(storageKey);
      if (storedDraft.current !== value) {
        storedDraft.current = value;
        return restore(value);
      }
    } catch { /* Keep the in-memory draft when browser storage is unavailable. */ }
    return latestDraft.current;
  }, [storageKey]);
  const history = useCanvasHistory(id);
  const planEpisodeId = /^[A-Za-z0-9_-]{1,32}$/.test(code) ? code : "EP" + id.replace(/-/g, "").slice(0, 20);
  const [form, setForm] = useState<PlanRequest>(() => draft.request ?? {
    ...initialEnginePlanRequest(planEpisodeId, presetType), style: series?.style ?? "", script: sourceScript ?? "",
  });
  const [runConfirmOpen, setRunConfirmOpen] = useState(false);
  const [scriptPlanning, setScriptPlanning] = useState(false);
  const [seriesImportDraft, setSeriesImportDraft] = useState<{ openId: number; script: string }>();
  const [directorPick, setDirectorPick] = useState<((node: EngineNode) => void)>();
  const directorMention = useRef<DirectorMentionHandle>(null);
  const [directorMentionActive, setDirectorMentionActive] = useState(false);
  const [directorFocus, setDirectorFocus] = useState<{ id: string }>();
  const [deleteTarget, setDeleteTarget] = useState<string>();
  const [picker, setPicker] = useState<{ position: Position; anchor: Position; from?: string }>();
  const [scriptEdit, setScriptEdit] = useState<string>();
  const [documentId, setDocumentId] = useState<string>();
  const [selected, setSelected] = useState<string | null>(() => {
    if (previs) return null;
    const target = selectedPrevisNode(selectionKey);
    return draft.plan?.nodes.some(node => node.id === target && node.artifact === "previs.layouts") ? target : null;
  });
  const [seriesPickerNode, setSeriesPickerNode] = useState<string>();
  const [canvasPicker, setCanvasPicker] = useState<{ nodeId: string; error?: string }>();
  const [webSearchNode, setWebSearchNode] = useState<string>();
  const creatingTimeline = useRef(false);
  const previsRenderStop = useRef(false);
  const [nodeTool, setNodeTool] = useState<{ id: string; tool: InspectorTab } | undefined>(() =>
    selected ? { id: selected, tool: "prompt" } : undefined);
  const [createdNodeId, setCreatedNodeId] = useState<string>();
  const [execution, setExecution] = useState<Execution>({});
  const [continuityFollowup, setContinuityFollowup] = useState<{ report: string; shotId: string; number: number }>();
  const [pendingRepair, setPendingRepair] = useState<ContinuityIssue>();
  const [previsConfirmation, setPrevisConfirmation] = useState<{ onGenerated: PrevisGenerated }>();
  const previsCompletion = useRef<{ runId: string; nodeId: string; onGenerated: PrevisGenerated }>(undefined);
  const [storageError, setStorageError] = useState("");
  const [previsEvents, setPrevisEvents] = useState<{ runId: string; nodes: Record<string, LivePrevis> }>();
  const [activeExecution, setActiveExecution] = useState<{ runId: string; nodeIds: string[] }>();
  const [assetWarning, setAssetWarning] = useState("");
  const [nodeRunError, setNodeRunError] = useState("");
  const client = useQueryClient();
  const [showCreationBlock, setShowCreationBlock] = useState(false);
  const [storyboardNotice, setStoryboardNotice] = useState("");
  const [autoRun, setAutoRun] = useState(readAutoRun);
  const [replanNotice, setReplanNotice] = useState<{
    id: string; planHash: string; text: string; target?: string; nextCount: number;
  }>();
  const [pendingAutoContinue, setPendingAutoContinue] = useState("");
  const autoContinuedPlan = useRef("");
  const triedHistoryRecovery = useRef(false);
  const bootstrapped = useRef(false);
  const seededModels = useRef<Set<string>>(new Set());

  useEffect(() => {
    const sync = () => setAutoRun(readAutoRun());
    window.addEventListener(AUTO_RUN_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(AUTO_RUN_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  function toggleAutoRun(next: boolean) {
    setAutoRun(next);
    if (!next) setPendingAutoContinue("");
    try {
      localStorage.setItem(AUTO_RUN_KEY, next ? "true" : "false");
      window.dispatchEvent(new Event(AUTO_RUN_EVENT));
    } catch { /* Browser storage can be restricted in private windows. */ }
  }

  function setDraft(change: (current: Draft) => Draft, remember = false) {
    const before = readLatestDraft();
    const after = change(before);
    if (latestDraft.current === after) return;
    latestDraft.current = after;
    setDraftState(after);
    if (before === after) return;
    try {
      const value = JSON.stringify(after);
      localStorage.setItem(storageKey, value);
      storedDraft.current = value;
      setStorageError("");
    } catch { setStorageError("当前浏览器无法保存引擎草稿。"); }
    if (remember) history.record(() => restoreDraft(before, after));
  }

  function restoreDraft(target: Draft, from: Draft): CanvasChange {
    const current = readLatestDraft();
    const currentProducts = new Map(current.plan?.nodes.map(node => [node.id, node.artifact]));
    const edits = { ...target.edits };
    const sessions = { ...target.previsSessions };
    for (const node of target.plan?.nodes ?? []) {
      if (currentProducts.get(node.id) !== node.artifact) continue;
      if (from.edits[node.id] === target.edits[node.id]) {
        if (current.edits[node.id]) edits[node.id] = current.edits[node.id]; else delete edits[node.id];
      }
      if (from.previsSessions?.[node.id] === target.previsSessions?.[node.id]) {
        const session = current.previsSessions?.[node.id];
        if (session) sessions[node.id] = session; else delete sessions[node.id];
      }
    }
    const results = target.plan ? { ...target.results, ...keepResults(current, target.plan) } : target.results;
    for (const node of target.plan?.nodes ?? []) {
      if (from.results[node.id] !== target.results[node.id] && target.results[node.id]) results[node.id] = target.results[node.id];
    }
    const next = { ...target, edits, previsSessions: sessions, runId: current.runId, nodeRuns: current.nodeRuns,
      artifactNames: from.artifactNames === target.artifactNames ? current.artifactNames : target.artifactNames,
      continuityEdits: from.continuityEdits === target.continuityEdits ? current.continuityEdits : target.continuityEdits,
      results,
    };
    setDraft(() => next);
    setSelected(null);
    setNodeTool(undefined);
    setPicker(undefined);
    setScriptEdit(undefined);
    setCreatedNodeId(undefined);
    return () => restoreDraft(current, next);
  }

  const plan = draft.plan;
  function workflowInputs(current: Draft, timeline?: TimelineEdit, target?: string, repair?: ContinuityIssue) {
    const ids = new Set(current.plan?.nodes.map(node => node.id));
    const edits = timeline && target ? { ...current.edits, [target]: { ...current.edits[target], timelineEdit: timeline } } : current.edits;
    return {
      plan: current.request, confirmedHash: current.plan?.hash, seriesKey: series?.key, boardId: id,
      edits: Object.fromEntries(Object.entries(edits).filter(([key]) => ids.has(key))
        .map(([key, { webReferenceSources: _sources, ...edit }]) => [key, edit])),
      continuityEdits: applyContinuityEdit(current.continuityEdits, repair),
      previsEdits: Object.fromEntries(Object.entries(current.previsSessions ?? {}).flatMap(([key, session]) =>
        ids.has(key) && Object.keys(session.edits).length && session.basis === JSON.stringify(previsLayouts(current.results[key]))
          ? [[key, session.edits]] : [])),
    };
  }
  const inputRequest = plan && draft.request ? JSON.stringify(workflowInputs(draft)) : undefined;
  const versionsQuery = useQuery({
    queryKey: ["engine-input-versions", inputRequest],
    enabled: !!inputRequest && (!!draft.runId || !!Object.keys(draft.nodeRuns ?? {}).length),
    queryFn: ({ signal }) => readJson<Record<string, string>>("/v1/engine-input-versions", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: inputRequest, signal,
    }),
    retry: false, staleTime: 60_000,
  });
  const nodeVersions = versionsQuery.data;
  function versionsFor(current: Draft) {
    return inputRequest === JSON.stringify(workflowInputs(current)) ? nodeVersions : undefined;
  }
  useEffect(() => {
    if (triedHistoryRecovery.current || !plan || draft.runId || Object.keys(draft.nodeRuns ?? {}).length) return;
    const missing = new Map(plan.nodes.filter(node => {
      const result = draft.results[node.id];
      return result?.status !== "ready" || result.type !== node.artifact;
    }).map(node => [node.id, node]));
    const history = draft.runHistory ?? [];
    if (!missing.size || !history.length) return;
    triedHistoryRecovery.current = true;
    let active = true;
    void (async () => {
      const restored: Draft["results"] = {};
      for (const runId of history) {
        const run = await readJson<Run>(`/v1/runs/${encodeURIComponent(runId)}`).catch(() => undefined);
        if (!active) return;
        for (const [id, result] of Object.entries(run?.result?.nodes ?? {})) {
          const node = missing.get(id);
          if (!node || result.status !== "ready" || result.type !== node.artifact) continue;
          const value = result.value as { shotId?: string; shot?: { shotId?: string } } | undefined;
          const shotId = value?.shotId || value?.shot?.shotId;
          if (shotId && node.shotIdentity && node.shotIdentity.id !== shotId) continue;
          restored[id] = updateShotNumber(node, { ...result, runId, needsUpdate: true });
          missing.delete(id);
        }
        if (!missing.size) break;
      }
      if (!Object.keys(restored).length) return;
      setDraft(previous => {
        if (previous.plan?.hash !== plan.hash || previous.runId || Object.keys(previous.nodeRuns ?? {}).length) return previous;
        const available = Object.fromEntries(Object.entries(restored).filter(([id]) => previous.results[id]?.status !== "ready"));
        return Object.keys(available).length ? { ...previous, results: { ...previous.results, ...available } } : previous;
      });
    })();
    return () => { active = false; };
  }, [plan?.hash, draft.runId, draft.nodeRuns]);
  const nodeRunEntries = Object.entries(draft.nodeRuns ?? {});
  const hasNodeRuns = nodeRunEntries.length > 0;
  const needsPlanRefresh = !!plan && plan.version !== catalog.version;
  const runModels = runConfirmOpen ? modelUses(plan, draft.edits, execution, visionModels) : [];
  const runScope = runConfirmOpen && plan ? [...executionInputs(plan, draft.edits, execution).scope] : [];
  const storyboardModelRun = runScope.some(id => id.startsWith("shot.list:") && draft.edits[id]?.model);
  const stagedSceneRun = plan && runScope.some(id => {
    const modelId = draft.edits[id]?.imageService;
    return plan.nodes.some(node => node.id === id && node.artifact === "scene.image") &&
      imageServices.some(model => model.id === modelId && model.sceneReferenceEdits);
  });
  const planning = !!showrunner?.open && scriptPlanning;
  useEffect(() => {
    if (!showrunner?.open || planning) setDirectorPick(undefined);
  }, [showrunner?.open, planning]);
  useEffect(() => {
    if (!directorPick) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDirectorPick(undefined);
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [directorPick]);
  const seriesKey = series?.key ?? "";
  const hasSeriesReferences = Object.values(draft.edits).some(edit => edit.seriesAssetId || edit.seriesReferenceIds?.length);
  const seriesCatalog = useQuery({
    queryKey: seriesCharactersKey(seriesKey), enabled: !!seriesKey && (hasSeriesReferences || !!showrunner?.open), retry: false,
    queryFn: () => listSeriesCharacters(seriesKey, true),
  });
  const seriesAssetCatalog = useQuery({
    queryKey: seriesAssetsKey(seriesKey), enabled: !!seriesKey && !!showrunner?.open, retry: false,
    queryFn: () => listSeriesAssets(seriesKey),
  });
  const seriesReferences = useMemo(() => new Map(seriesCatalog.data?.assets.map(asset => [asset.id, asset])), [seriesCatalog.data]);
  const saveCharacter = useMutation({
    mutationFn: ({ reference }: { nodeId: string; reference: CharacterReference; continueEditing?: boolean }) =>
      saveSeriesCharacter(seriesKey, { ...reference, episode: code }),
    onSuccess: async ({ asset }, { nodeId, continueEditing }) => {
      await client.invalidateQueries({ queryKey: seriesCharactersKey(seriesKey) });
      await client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
      if (continueEditing) {
        updateEdit(nodeId, current => ({ ...current, seriesAssetId: asset.id, seriesRevision: "" }));
        setSelected(nodeId);
        setNodeTool({ id: nodeId, tool: "prompt" });
      }
    },
  });

  useEffect(() => {
    if (planning) setPicker(undefined);
  }, [planning]);

  useEffect(() => {
    const sync = (event?: StorageEvent) => {
      if (event && (event.storageArea !== localStorage || event.key !== null && event.key !== storageKey)) return;
      const next = readLatestDraft();
      if (next !== latestDraft.current) {
        latestDraft.current = next;
        setDraftState(next);
      }
    };
    window.addEventListener("storage", sync);
    sync();
    return () => window.removeEventListener("storage", sync);
  }, [readLatestDraft, storageKey]);

  const preview = useMutation({
    mutationFn: ({ request }: { request: PlanRequest; select?: string; created?: boolean; receiveFromLink?: boolean;
      promote?: string; switchProduct?: boolean; refresh?: boolean; directorEdits?: Draft["edits"]; duplicatePrevis?: { from: string; to: string[] } }) => previewEnginePlan(request),
    onSuccess: (result, { request, select, created, receiveFromLink, promote, switchProduct, refresh, directorEdits, duplicatePrevis }) => {
      const pendingReplan = !!result.awaitingStoryboard && !!request.shotLayout?.length;
      const savedRequest = request.shotLayout?.length && !request.shotLayoutBasis && !pendingReplan
        ? { ...request, shotLayoutBasis: result.storyboardBasis } : request;
      setStoryboardNotice(pendingReplan ? "镜头待更新 · 生成新的镜头表后展开" : "");
      setAssetWarning("");
      setForm(savedRequest);
      setDraft(previous => {
        const old = new Map(previous.plan?.nodes.map(node => [node.id, node]));
        const previousPrevis = duplicatePrevis && previous.edits[duplicatePrevis.from];
        const edits: Draft["edits"] = pendingReplan ? { ...previous.edits } : {};
        const productEdits: NonNullable<Draft["productEdits"]> = pendingReplan ? { ...previous.productEdits } : {};
        for (const node of result.nodes) {
          const oldProduct = old.get(node.id)?.artifact;
          const saved = previous.productEdits?.[node.id];
          const incomingEdit = directorEdits?.[node.id];
          const previousWebRefs = previous.edits[node.id]?.webReferenceSources;
          const current = incomingEdit
            ? (previousWebRefs && !("webReferenceSources" in incomingEdit)
              ? { ...incomingEdit, webReferenceSources: previousWebRefs } : incomingEdit)
            : previous.edits[node.id] ?? (duplicatePrevis?.to.includes(node.id) ? previousPrevis : undefined);
          const switched = oldProduct && oldProduct !== node.artifact;
          if (switched) productEdits[node.id] = { ...saved, [oldProduct]: current ?? {} };
          else if (saved) productEdits[node.id] = saved;
          let edit = switched ? saved?.[node.artifact] : current;
          if (edit && node.source !== undefined) {
            const { model, prompt, reasoningEffort, maxTokens, temperature, ...sourceEdit } = edit;
            if (model || prompt || reasoningEffort || maxTokens !== undefined || temperature !== undefined) {
              productEdits[node.id] = { ...saved, [node.artifact]: { model, prompt, reasoningEffort, maxTokens, temperature } };
            }
            edit = old.get(node.id)?.source !== node.source ? { ...sourceEdit, textRevision: undefined } : sourceEdit;
          } else if (old.get(node.id)?.source !== undefined && saved?.[node.artifact]) {
            edit = { ...saved[node.artifact], ...edit };
          }
          if (edit) edits[node.id] = receiveFromLink && node.id === select ? { ...edit, inputMode: undefined } : edit;
        }
        return {
          request: savedRequest, plan: result, edits, productEdits,
          artifactNames: previous.artifactNames,
          pendingEngines: previous.pendingEngines && Object.fromEntries(Object.entries(previous.pendingEngines)
            .filter(([id]) => id !== promote)),
          previsSessions: previous.previsSessions && Object.fromEntries(Object.entries(previous.previsSessions)
            .filter(([id]) => result.nodes.some(node => node.id === id && node.artifact === old.get(id)?.artifact
              && node.scope === old.get(id)?.scope && node.params.shotNumber === old.get(id)?.params.shotNumber))),
          continuityEdits: request.script === previous.request?.script ? previous.continuityEdits : undefined,
          runHistory: previous.runHistory,
          results: keepResults(previous, result),
        };
      }, !refresh);
      setPicker(undefined);
      setSelected(select ?? null);
      const entry = (promote || switchProduct) && result.nodes.find(node => node.id === select);
      setNodeTool(current => entry
        ? { id: entry.id, tool: hasNodeInput(entry, result) ? "prompt" : "parameters" }
        : !created && current?.id === select ? current : undefined);
      setCreatedNodeId(created ? select : undefined);
      setScriptEdit(undefined);
    },
  });

  const refreshPlan = preview.mutate;
  useEffect(() => {
    if (bootstrapped.current || draft.request || !sourceScript?.trim()) return;
    bootstrapped.current = true;
    refreshPlan({ request: { ...form, shotMode: "storyboard" }, refresh: true });
  }, [draft.request, form, refreshPlan, sourceScript]);
  useEffect(() => {
    if (needsPlanRefresh && !draft.runId && !hasNodeRuns && draft.request) refreshPlan({ request: draft.request, refresh: true });
  }, [needsPlanRefresh, draft.runId, hasNodeRuns, draft.request, refreshPlan]);

  function singleNodeTarget(scope: Execution) {
    if (!scope.target || !scope.reuseInputs || scope.downstream || scope.repairFrameNodeId) return;
    if (plan?.shotMode === "storyboard" && nodesById.get(scope.target)?.artifact === "shot.list") return;
    return scope.target;
  }

  const start = useMutation({
    mutationFn: ({ scope, confirmModelUse, repair, timeline }: { scope: Execution; confirmModelUse: boolean;
      nodeTarget?: string; onGenerated?: PrevisGenerated; repair?: ContinuityIssue; timeline?: TimelineEdit }) => post<{ runId: string }>("/v1/engine-workflow", {
      ...workflowInputs(draft, timeline, scope.target, repair), ...scope, confirmModelUse,
    }),
    onSuccess: ({ runId }, { scope, nodeTarget, onGenerated, repair }) => {
      if (scope.target && onGenerated) previsCompletion.current = { runId, nodeId: scope.target, onGenerated };
      setStoryboardNotice("");
      setNodeRunError("");
      controls.reset();
      setDraft(previous => {
        const runHistory = [runId, ...(previous.runHistory ?? [])].slice(0, 24);
        if (scope.recoverFrom) {
          const interruptedRuns = { ...previous.interruptedRuns };
          delete interruptedRuns[scope.recoverFrom];
          previous = { ...previous, interruptedRuns };
        }
        if (nodeTarget) return { ...previous, runHistory, nodeRuns: { ...previous.nodeRuns, [nodeTarget]: runId } };
        if (!repair?.frameNodeId || !previous.plan) return { ...previous, runHistory, runId };
        const affected = affectedNodes(previous.plan, repair.frameNodeId);
        return { ...previous, runHistory, runId, continuityEdits: applyContinuityEdit(previous.continuityEdits, repair),
          results: markResults(previous.results, affected) };
      });
      setPendingRepair(undefined);
      setRunConfirmOpen(false);
    },
  });

  const upload = useMutation({
    mutationFn: async ({ nodeId, kind, files, asProduct }: { nodeId: string; kind?: ReferenceKind; files: File[]; asProduct?: boolean }) => {
      const product = products[nodesById.get(nodeId)?.artifact ?? ""];
      const current = draft.edits[nodeId];
      const inputs = files.map(file => {
        const type = kind ?? clipboardReferenceKind(file);
        if (!type) throw new Error("不支持此文件格式。可粘贴 PNG、JPG、WebP、MP4、MOV 或 WAV 文件。");
        if (!product?.references?.includes(type)) throw new Error(`当前节点不支持${referenceSpecs[type].name}。`);
        return { file, type };
      });
      const images = inputs.filter(input => input.type === "referenceImage").length;
      if (!asProduct && product.multipleImages && images + uploadedImages(current).length + (current?.seriesReferenceIds?.length ?? 0) > maxImageReferences)
        throw new Error(`每个节点最多添加 ${maxImageReferences} 张参考图。`);
      if (((asProduct || !product.multipleImages) && images > 1) || inputs.filter(input => input.type === "referenceVideo").length > 1 ||
          inputs.filter(input => input.type === "referenceAudio").length > 1)
        throw new Error("当前节点每次只能添加一份此类型的素材。");
      return Promise.all(inputs.map(async ({ file, type }) => ({ type, id: type === "referenceImage" ? (await uploadWorkflowFrame(file)).frame
        : type === "referenceVideo" ? (await uploadWorkflowVideo(file)).video : (await uploadWorkflowAudio(file)).audio })));
    },
    onSuccess: (assets, { nodeId, asProduct }) => updateEdit(nodeId, edit => {
      const multi = products[nodesById.get(nodeId)?.artifact ?? ""]?.multipleImages;
      const images = assets.filter(asset => asset.type === "referenceImage").map(asset => asset.id);
      const video = assets.find(asset => asset.type === "referenceVideo");
      const audio = assets.find(asset => asset.type === "referenceAudio");
      return {
        ...edit,
        ...(images.length ? (asProduct ? {
          referenceImage: multi ? undefined : images[0],
          referenceImages: multi ? [images[0]] : undefined,
          adoptReference: true, imageService: undefined, promptModel: undefined, vision: undefined,
        } : {
          referenceImage: multi ? undefined : images[0],
          referenceImages: multi ? [...uploadedImages(edit), ...images] : undefined,
          sourceText: multi ? shiftLibraryMentions(edit, images.length) : edit.sourceText,
          adoptReference: undefined,
        }) : {}),
        ...(video ? { referenceVideo: video.id, ...(asProduct ? { adoptReference: true, videoModel: undefined, vision: undefined } : {}) } : {}),
        ...(audio ? { referenceAudio: audio.id } : {}),
      };
    }),
  });

  const uploadDirectScript = useMutation({
    mutationFn: async ({ nodeId, documentPlan, request, directText }: {
      nodeId: string; documentPlan: Plan; request: PlanRequest; directText: string;
    }) => {
      const text = directText.trim();
      if (!text) throw new Error("剧本文本为空，请输入或上传非空剧本内容。");
      return post<EditedText>("/v1/engine-text-artifact", {
        plan: request, confirmedHash: documentPlan.hash, nodeId, seriesKey: series?.key, directText: text,
      });
    },
    onSuccess: (edited, { nodeId, documentPlan }) => {
      const current = readLatestDraft();
      const previousResult = current.results[nodeId];
      const artifact = current.plan?.nodes.find(entry => entry.id === nodeId)?.artifact
        ?? nodesById.get(nodeId)?.artifact ?? "script.final";
      saveText(nodeId, previousResult ?? { status: "ready", type: artifact }, documentPlan, edited);
      if (edited.replan) {
        const nextCount = edited.replan.plan.nodes.filter(node => node.source === undefined && node.id !== nodeId).length;
        const text = `已按上传剧本同步画布（${edited.replan.plan.characters.length} 位角色、${edited.replan.plan.sceneCount} 场）`;
        setStoryboardNotice(`${text}。可继续运行后续节点。`);
        if (nextCount > 0) setReplanNotice({ id: crypto.randomUUID(), planHash: edited.replan.plan.hash, text, nextCount });
      }
    },
  });

  // Another tab can commit the run result before this tab opens the Blender project.
  const observedRunId = previsCompletion.current?.runId ?? draft.runId;
  const run = useQuery({
    queryKey: ["engine-run", observedRunId], enabled: !!observedRunId,
    queryFn: () => readJson<Run>("/v1/runs/" + encodeURIComponent(observedRunId!)),
    refetchInterval: query => !query.state.error && (!query.state.data || isActive(query.state.data.state)) ? 900 : false,
    retry: false,
  });
  const individualRuns = useQueries({ queries: nodeRunEntries.map(([, id]) => ({
    queryKey: ["engine-run", id],
    queryFn: () => readJson<Run>("/v1/runs/" + encodeURIComponent(id)),
    refetchInterval: (query: { state: { data?: Run; error: Error | null } }) =>
      !query.state.error && isActive(query.state.data?.state) ? 700 : false as const,
    retry: 2,
  })), combine: results => results.map(({ data, error }, index) => ({
    nodeId: nodeRunEntries[index][0], runId: nodeRunEntries[index][1], data, error,
  })) });
  useEffect(() => {
    const finished = individualRuns.filter(({ data, error }) => error || data && !isActive(data.state));
    if (!finished.length || inputRequest && versionsQuery.isPending) return;
    const failure = finished.map(({ error, data }) => error?.message || data?.error).find(Boolean);
    const warning = finished.map(({ data }) => data?.result?.assetWarning).find(Boolean);
    if (failure) setNodeRunError(failure);
    if (warning) setAssetWarning(warning);
    if (seriesKey) void client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
    let appliedReplan: { replan: NonNullable<Run["result"]>["replan"]; results: Draft["results"] } | undefined;
    setDraft(previous => {
      const nodeRuns = { ...previous.nodeRuns };
      let results = previous.results;
      let changed = false;
      const interruptedRuns = { ...previous.interruptedRuns };
      for (const { nodeId, runId, data } of finished) {
        if (nodeRuns[nodeId] !== runId) continue;
        delete nodeRuns[nodeId];
        if (data?.state === "interrupted" && data.recovery) interruptedRuns[runId] = data.recovery;
        const result = data?.result;
        if (result && previous.plan && result.nodes[nodeId]) {
          const checked = checkedRunResults({ ...result, nodes: { [nodeId]: result.nodes[nodeId] } },
            { ...previous, results }, versionsFor(previous));
          if (result.replan && result.planHash === previous.plan.hash && result.replan.reason === "assets") {
            const nextState = applyReplanDraft(
              { ...previous, results, nodeRuns, interruptedRuns },
              result.replan,
              checked,
              runId,
              { clearNodeId: nodeId },
            );
            appliedReplan = { replan: result.replan, results: nextState.results };
            return nextState;
          }
          results = mergeResults(results, checked, previous.plan, runId);
        }
        changed = true;
      }
      return changed ? { ...previous, results, nodeRuns, interruptedRuns } : previous;
    }, Boolean(appliedReplan));
    if (appliedReplan?.replan) notifyReplan(appliedReplan.replan, appliedReplan.results, true);
  }, [individualRuns, client, seriesKey, inputRequest, nodeVersions, versionsQuery.isPending]);
  const controls = useMutation({
    mutationFn: ({ runId, action }: { runId: string; action: "pause" | "resume" | "cancel" }) =>
      post<{ state: string }>("/v1/engine-workflow/" + encodeURIComponent(runId) + "/" + action, {}),
  });
  function isActive(state?: string) { return !state || state === "pending" || state === "running"; }
  const currentRun = observedRunId === draft.runId ? run.data : undefined;
  const exclusiveRunning = !!draft.runId && !(observedRunId === draft.runId && run.error) && isActive(currentRun?.state);
  const running = start.isPending || exclusiveRunning || hasNodeRuns;
  const showLiveLayouts = !!previs;
  const runningNodeIds = useMemo(() => new Set([
    ...(!exclusiveRunning ? [] : activeExecution?.runId === draft.runId && activeExecution
      ? activeExecution.nodeIds : currentRun?.activeNodeIds ?? (currentRun?.activeNodeId ? [currentRun.activeNodeId] : [])),
    ...individualRuns.flatMap(({ data, nodeId }) => data?.activeNodeId && isActive(data.state) ? [nodeId] : []),
  ]), [exclusiveRunning, activeExecution, draft.runId, currentRun, individualRuns]);
  useEffect(() => {
    const runId = draft.runId;
    if (!exclusiveRunning || !runId) return;
    const stream = new EventSource(`/v1/runs/${encodeURIComponent(runId)}/events`);
    stream.onmessage = event => {
      try {
        const payload = JSON.parse(event.data) as { state?: string; nodeId?: string; nodeStatus?: string; activeNodeIds?: string[]; previs?: PrevisEvent };
        if (payload.state && !isActive(payload.state)) {
          setActiveExecution({ runId, nodeIds: [] });
          stream.close();
          void client.invalidateQueries({ queryKey: ["engine-run", runId] });
        } else if (payload.activeNodeIds) {
          setActiveExecution({ runId, nodeIds: payload.activeNodeIds });
        } else if (payload.nodeId && payload.nodeStatus) {
          const { nodeId, nodeStatus } = payload;
          setActiveExecution(previous => {
            const others = previous?.runId === runId ? previous.nodeIds.filter(id => id !== nodeId) : [];
            return { runId, nodeIds: nodeStatus === "running" ? [...others, nodeId] : others };
          });
        }
        const shot = payload.previs;
        if (!showLiveLayouts || !shot?.layout?.shotId) return;
        setPrevisEvents(previous => {
          const nodes = previous?.runId === runId ? previous.nodes : {};
          const existing = nodes[shot.nodeId];
          if (existing && shot.index <= existing.completed) return previous;
          return { runId, nodes: { ...nodes, [shot.nodeId]: { completed: shot.index, total: shot.total,
            layouts: [...(existing?.layouts ?? []), shot.layout] } } };
        });
      } catch { /* The run query still retrieves the final layouts. */ }
    };
    return () => stream.close();
  }, [client, draft.runId, exclusiveRunning, showLiveLayouts]);
  useEffect(() => {
    if (!running && !preview.isPending) setShowCreationBlock(false);
  }, [running, preview.isPending]);
  const selectedRun = individualRuns.find(item => item.nodeId === selected) ?? individualRuns[0];
  const controlRunId = draft.runId ?? selectedRun?.runId;
  const controlState = controls.variables?.runId === controlRunId ? controls.data?.state : undefined;
  const controlData = draft.runId ? currentRun : selectedRun?.data;
  const paused = controlState ? controlState === "paused" : controlData?.stage === "已在节点边界暂停";
  useEffect(() => {
    const data = run.data;
    if (!data || isActive(data.state) || !observedRunId || inputRequest && versionsQuery.isPending) return;
    if (seriesKey) void client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
    const result = data.result;
    if (result?.assetWarning) setAssetWarning(result.assetWarning);
    const checked = result && checkedRunResults(result, draft, nodeVersions);
    const completion = previsCompletion.current;
    if (completion && completion.runId === observedRunId) {
      previsCompletion.current = undefined;
      if (data.state === "succeeded" && checked?.[completion.nodeId]?.status === "ready" && !checked[completion.nodeId].needsUpdate) {
        completion.onGenerated(previsLayouts(checked[completion.nodeId]));
      }
    }
    if (observedRunId !== draft.runId) return;
    if (data.error) setNodeRunError(data.error);
    const currentStoryboard = (results: Draft["results"] | undefined) =>
      Object.values(results ?? {}).some(entry => entry.type === "shot.list" && entry.status === "ready" && !entry.needsUpdate);
    const replan = result?.planHash === plan?.hash && (result?.replan?.reason === "assets" || currentStoryboard(checked))
      ? result?.replan : undefined;
    let replannedResults: Draft["results"] | undefined;
    setDraft(previous => {
      if (previous.runId !== draft.runId) return previous;
      if (data.state === "interrupted" && data.recovery) {
        previous = { ...previous, interruptedRuns: { ...previous.interruptedRuns, [observedRunId]: data.recovery } };
      }
      if (!result || !previous.plan) return { ...previous, runId: undefined };
      const incoming = checkedRunResults(result, previous, versionsFor(previous));
      if (!replan || previous.plan.hash !== result.planHash || (!replan.reason && !currentStoryboard(incoming))) {
        return { ...previous, runId: undefined, results: mergeResults(previous.results, incoming, previous.plan, observedRunId) };
      }
      const nextState = applyReplanDraft(previous, replan, incoming, observedRunId, { clearRunId: true });
      replannedResults = nextState.results;
      return nextState;
    }, !!replan);
    if (replan && replannedResults) notifyReplan(replan, replannedResults, true);
  }, [run.data, observedRunId, draft.runId, plan?.hash, client, seriesKey, inputRequest, nodeVersions, versionsQuery.isPending]);

  function notifyReplan(
    replan: NonNullable<NonNullable<Run["result"]>["replan"]>,
    nextResults: Draft["results"],
    fromRun: boolean,
  ) {
    const remaining = replan.plan.nodes.filter(entry =>
      entry.source === undefined && nextResults[entry.id]?.status !== "ready" && !nextResults[entry.id]?.needsUpdate
    ).length;
    const text = replan.reason === "assets"
      ? `已按定稿与角色设定同步画布 · ${replan.plan.characters.length} 位角色、${replan.plan.sceneCount} 场`
      : `镜头表已更新 · ${replan.plan.shotCount} 镜${replan.request.products?.includes("prop.image") && !replan.plan.nodes.some(node => node.prop) ? "（镜头表里没有已登记的道具）" : ""}`;
    setStoryboardNotice(`${text}。${remaining > 0 ? "可继续运行后续节点。" : ""}`);
    if (remaining > 0) {
      setReplanNotice({ id: crypto.randomUUID(), planHash: replan.plan.hash, text, nextCount: remaining });
      if (fromRun && autoRun && autoContinuedPlan.current !== replan.plan.hash) {
        setPendingAutoContinue(replan.plan.hash);
      }
    }
  }

  const liveResults = currentRun?.result && draft.runId && !versionsQuery.isPending
    ? checkedRunResults(currentRun.result, draft, nodeVersions) : undefined;
  const nodesById = useMemo(() => new Map(plan?.nodes.map(node => [node.id, node])), [plan]);
  const collectedWorkspace = useRef("");
  useEffect(() => {
    const root = series?.workspaceRoot;
    if (!root || !plan || !draft.results) return;
    const entries = Object.entries(draft.results).flatMap(([nodeId, row]) => {
      if (!row || row.status !== "ready" || row.value == null) return [];
      const node = nodesById.get(nodeId);
      const type = node?.artifact ?? row.type;
      if (!type) return [];
      return [{ type, title: node?.title ?? type, value: row.value }];
    });
    if (!entries.length) return;
    const signature = JSON.stringify(entries);
    if (signature === collectedWorkspace.current) return;
    collectedWorkspace.current = signature;
    void collectWorkspace({ root, season: series.title, episode: code, entries }).catch(() => {
      collectedWorkspace.current = "";
    });
  }, [code, draft.results, nodesById, plan, series?.title, series?.workspaceRoot]);
  // 2026-12-06：创作类节点与动态展开节点默认绑可用文本/已配置云端出图模型，避免没选模型时走本地模板/未配置通道；
  // 每个节点只在初次进入画布时播种一次，用户显式改选后不覆盖。
  useEffect(() => {
    if (!plan) return;
    const preferredText = textModels.some(model => model.id === "deepseek-flash") ? "deepseek-flash" : textModels[0]?.id;
    setDraft(previous => {
      if (!previous.plan) return previous;
      let changed = false;
      const edits = { ...previous.edits };
      for (const node of previous.plan.nodes) {
        if (seededModels.current.has(node.id)) continue;
        const spec = products[node.artifact];
        const controls = spec?.controls ?? [];
        const current = edits[node.id];
        let patch: Partial<NodeEdit> | undefined;
        if (controls.includes("model") && preferredText && !(current && "model" in current)) {
          patch = { ...patch, model: preferredText };
        }
        if (controls.includes("imageService") && node.artifact !== "shot.video" && !(current && "imageService" in current)) {
          const compatible = imageServices.filter(model => !model.roles || model.roles.includes(spec?.provider));
          const preferredImage = compatible.find(model => model.configured === true);
          if (preferredImage) patch = { ...patch, imageService: preferredImage.id };
        }
        seededModels.current.add(node.id);
        if (patch) {
          edits[node.id] = { ...(current ?? {}), ...patch };
          changed = true;
        }
      }
      return changed ? { ...previous, edits } : previous;
    });
  }, [plan, textModels, imageServices]);
  useEffect(() => {
    if (!autoRun || !pendingAutoContinue || !plan || plan.hash !== pendingAutoContinue) return;
    if (running || preview.isPending || needsPlanRefresh || start.isPending) return;
    if (plan.nodes.some(entry => !seededModels.current.has(entry.id))) return;
    autoContinuedPlan.current = plan.hash;
    setPendingAutoContinue("");
    setReplanNotice(undefined);
    const confirmModelUse = modelUses(plan, draft.edits, {}, visionModels).length > 0;
    start.mutate({ scope: {}, confirmModelUse });
  }, [autoRun, pendingAutoContinue, plan, running, preview.isPending, needsPlanRefresh, start, draft.edits, visionModels]);
  const occupiedNodes = relatedToActiveNodes(
    hasNodeRuns ? (plan?.edges ?? []).filter(edge => usesConnection(edge, draft.edits, nodesById.get(edge.to)?.artifact)) : [],
    new Set(nodeRunEntries.map(([nodeId]) => nodeId)),
  );
  const seriesPickerProduct = seriesPickerNode ? nodesById.get(seriesPickerNode)?.artifact : undefined;
  const layoutNodes = plan?.nodes.filter(entry => entry.artifact === "previs.layouts") ?? [];
  const layoutNode = previs && (layoutNodes.find(entry => entry.id === previs.nodeId)
    ?? layoutNodes.find(entry => entry.id === selectedPrevisNode(selectionKey)) ?? layoutNodes[0]);
  const activePrevisId = previs ? layoutNode?.id : selected && nodesById.get(selected)?.artifact === "previs.layouts" ? selected : undefined;
  useEffect(() => {
    if (!activePrevisId) return;
    try { sessionStorage.setItem(selectionKey, activePrevisId); } catch { /* Selection is optional. */ }
  }, [activePrevisId, selectionKey]);
  const board = useMemo<Board>(() => ({
    id: "engine:" + id + ":" + (draft.request?.manual || !plan ? "manual" : "auto"), title, code,
    items: [...(plan?.nodes ?? []).map<Board["items"][number]>(node => {
      const result = displayResult(draft.results[node.id], liveResults?.[node.id], node.artifact);
      const asset = seriesReferences.get(draft.edits[node.id]?.seriesAssetId ?? "");
      const artifactName = draft.artifactNames?.[node.id]?.[node.artifact];
      const nodeTitle = artifactName || (asset ? `角色参考图-${asset.sheet.name}` : node.title);
      const image = workflowImage(result) || asset?.image, clip = workflowClip(result);
      const artifactView = !image && !clip && node.artifact !== "previs.layouts" ? workflowArtifact(result) : undefined;
      const artifactRow = artifactView?.rows.find(row => row.detail) ?? artifactView?.rows[0];
      const metric = artifactView?.metrics.slice(0, 2).map(({ value, label }) =>
        label === "结论" ? String(value) : `${value} ${label}`).join(" · ");
      const detail = artifactRow?.detail ? `${artifactRow.title}\n${artifactRow.detail}` : artifactRow?.title || artifactView?.note;
      const session = node.artifact === "previs.layouts" ? draft.previsSessions?.[node.id] : undefined;
      const media = session?.basis === JSON.stringify(previsLayouts(result)) ? previsRenderedMedia(session) : undefined;
      const ports = node.source === undefined ? workflowPorts(products[node.artifact]?.provider, node.artifact) : undefined;
      return {
        id: node.id, title: nodeTitle, label: engines[node.engine].title + "引擎", engineTitle: engines[node.engine].title + "引擎",
        engineId: node.engine,
        artifactType: node.artifact, artifactName, requiredInputs: ports?.required, optionalInputs: ports?.optional,
        versionBadge: result?.needsUpdate ? "待更新" : result?.textRevision ? "已编辑" : undefined,
        position: engineNodePosition(node, draft.request?.manual), kind: engineKind(node.engine),
        status: result?.status === "ready" ? "ready" : result && result.status !== "awaiting_confirmation" ? "failed" : "waiting",
        document: node.source, workflowAudio: workflowAudio(result),
        workflowPreview: runningNodeIds.has(node.id) ? "运行中"
          : result?.status === "awaiting_confirmation" ? "待重新生成"
          : node.artifact === "previs.layouts" && result?.status === "ready" && !media ? "布局已就绪 · 待渲染" : undefined,
        media: media ? { video: media.video, image: media.image, alt: nodeTitle }
          : clip ? { video: clip.video, image, alt: nodeTitle } : image ? { image, alt: nodeTitle } : undefined,
        workflowCard: { metric, issue: result?.lastAttempt || result?.error, detail: detail || (asset && draft.edits[node.id]?.seriesRevision !== undefined
          ? (result?.status === "ready" ? "改图已就绪" : `改图参考 · ${asset.label}`)
          : asset?.label ?? (result?.cacheHit ? "已复用" : undefined)) },
      };
    }), ...Object.entries(draft.pendingEngines ?? {}).flatMap(([id, slot]) => {
      const engine = engines[slot.engine];
      return engine ? [{ id, title: "待选产物", label: engine.title + "引擎", engineTitle: engine.title + "引擎",
        engineId: slot.engine, kind: engineKind(slot.engine), position: slot.position, status: "waiting" as const }] : [];
    })],
    edges: plan?.edges.map(edge => ({ ...edge, inactive: !usesConnection(edge, draft.edits, nodesById.get(edge.to)?.artifact),
      label: edge.label && productTitles[edge.label] })) ?? [],
  }), [id, title, code, plan, draft.request?.manual, draft.edits, draft.artifactNames, draft.results, draft.previsSessions, draft.pendingEngines, liveResults, runningNodeIds, seriesReferences, nodesById]);
  const directorNodes = useMemo(() => board.items.flatMap(item => {
    const node = nodesById.get(item.id);
    return node ? [{ ...node, title: item.title }] : [];
  }), [board.items, nodesById]);
  const documentItem = documentId ? board.items.find(item => item.id === documentId) : undefined;
  const documentResult = documentItem && displayResult(draft.results[documentItem.id], liveResults?.[documentItem.id], documentItem.artifactType);
  const node = selected ? nodesById.get(selected) : undefined;
  const pendingEngine = selected ? draft.pendingEngines?.[selected] : undefined;
  const nodeToDelete = board.items.find(entry => entry.id === deleteTarget);
  const item = board.items.find(entry => entry.id === selected);
  const result = selected ? displayResult(draft.results[selected], liveResults?.[selected], node?.artifact) : undefined;
  const failed = board.items.find(entry => entry.status === "failed");
  const edit: NodeEdit = (selected ? draft.edits[selected] : undefined) ?? {};
  const { editableScript, modelFields, fixedModel, canPrompt, parameters } = editorFields(node, edit);
  const pairedImageSize = parameters.includes("width") && parameters.includes("height");
  const structureBusy = running || preview.isPending || needsPlanRefresh;
  const isNodeBusy = (nodeId?: string) => exclusiveRunning || preview.isPending || needsPlanRefresh
    || Boolean(nodeId && (runningNodeIds.has(nodeId) || draft.nodeRuns?.[nodeId]))
    || (upload.isPending && upload.variables?.nodeId === nodeId)
    || (saveCharacter.isPending && saveCharacter.variables?.nodeId === nodeId)
    || (uploadDirectScript.isPending && uploadDirectScript.variables?.nodeId === nodeId);
  const selectedBusy = isNodeBusy(node?.id);
  const editingOpen = !!editing;
  const editingNode = editing?.nodeId ? nodesById.get(editing.nodeId) : node;
  const routeMaster = editingOpen ? (editingNode?.artifact === "episode.master" ? editingNode
    : plan?.nodes.find(entry => entry.artifact === "episode.master")) : undefined;
  const composeTarget = routeMaster?.id;
  useEffect(() => {
    if (!editingOpen || routeMaster || structureBusy || preview.error || creatingTimeline.current) return;
    creatingTimeline.current = true;
    const request = draft.request ?? { ...form, script: "", manual: true };
    const id = crypto.randomUUID();
    const x = Math.max(-230, ...(plan?.nodes.map(entry => entry.position.x) ?? [])) + 310;
    preview.mutate({ request: { ...request, additions: [...(request.additions ?? []), { id, artifact: "episode.master", position: { x, y: 90 } }] },
      select: `episode.master:manual-${id}`, created: true }, { onSettled: () => { creatingTimeline.current = false; } });
  }, [editingOpen, routeMaster, structureBusy, preview.error, preview.mutate, draft.request, form, plan]);

  function renderTimeline() {
    if (!editing) return null;
    if (!composeTarget) return <section className="timeline-workspace">
      <TimelineHeader title={title} code={code} backHref={canvasHref} onClose={editing.onClose} />
      <div className="timeline-page-message">
        {preview.error ? <><p role="alert">{preview.error.message}</p>
          <Button type="button" variant="ghost" onClick={() => preview.reset()}>重试</Button></>
          : <p role="status">正在准备当前集的剪辑时间线…</p>}
      </div>
    </section>;
    const config = draft.edits[composeTarget] ?? {};
    const sources = config.inputMode === "manual" ? [] : (plan?.edges ?? []).flatMap<TimelineSource>(edge => {
      if (edge.to !== composeTarget || !["shot.video", "shot.voice", "shot.music"].includes(edge.label ?? "")) return [];
      const output = liveResults?.[edge.from] ?? draft.results[edge.from];
      const label = nodesById.get(edge.from)?.title || productTitles[edge.label ?? ""] || "上游素材";
      if (output?.status !== "ready") return [];
      const clip = workflowClip(output);
      if (clip?.video) return [{ source: clip.video, kind: "video", label, seconds: clip.seconds,
        shotId: clip.shotId, shotNumber: clip.shotNumber, sceneId: clip.sceneId }];
      const audio = workflowAudio(output);
      return audio ? [{ source: audio, kind: "audio", label, track: edge.label === "shot.voice" ? "voice" : "music",
        seconds: (output.value as { seconds?: number } | undefined)?.seconds }] : [];
    });
    if (config.referenceVideo) sources.push({ source: `/v1/workflow-media/${config.referenceVideo}`, kind: "video", label: "节点上传视频", seconds: 6 });
    if (config.referenceAudio) sources.push({ source: `/v1/workflow-media/${config.referenceAudio}`, kind: "audio", label: "节点上传音频" });
    const result = liveResults?.[composeTarget] ?? draft.results[composeTarget];
    return <TimelineEditor key={composeTarget} title={title} code={code} backHref={canvasHref} value={config.timelineEdit} sources={sources} series={series}
      busy={structureBusy} exported={workflowClip(result)?.video} error={storageError || start.error?.message || result?.error}
      onClose={editing.onClose}
      onChange={timelineEdit => updateEdit(composeTarget, edit => ({ ...edit, timelineEdit }))}
      onExport={(timelineEdit, delivery) => {
        updateEdit(composeTarget, current => ({ ...current, timelineEdit }));
        start.mutate({ scope: { target: composeTarget, force: true, reuseInputs: true,
          directorRequireReview: delivery || undefined }, nodeTarget: composeTarget,
          confirmModelUse: false, timeline: timelineEdit });
      }} />;
  }

  const upstream = picker?.from ? nodesById.get(picker.from) : undefined;
  const maxShot = plan?.shotMode ? plan.shotCount : 32;
  const linkedShotListId = node?.artifact === "previs.layouts" && node.scope !== "shot" && edit.inputMode !== "manual"
    ? plan?.edges.find(edge => edge.to === node.id && edge.label === "shot.list")?.from : undefined;
  const splitShots = linkedShotListId ? (draft.results[linkedShotListId]?.value as { shots?: { shotId: string }[] } | undefined)?.shots : undefined;
  const pickerOptions: EngineOption[] = Object.entries(engines)
    .filter(([, entry]) => !upstream || Object.keys(entry.products).some(artifact => accepts(upstream.artifact, artifact)))
    .map(([id, entry]) => ({ id, title: entry.title }));
  const draftOrigin = pendingEngine?.from ? nodesById.get(pendingEngine.from) : undefined;
  const currentEngine = pendingEngine?.engine ?? node?.engine;
  const availableProducts = currentEngine ? Object.entries(engines[currentEngine]?.products ?? {})
    .filter(([artifact]) => !pendingEngine || !draftOrigin || accepts(draftOrigin.artifact, artifact))
    .map(([id, product]) => ({ id, title: product.title, scope: product.scope, unavailable:
      (id === "script.final" || id === "shot.list") && plan?.nodes.some(node => node.id !== selected && node.artifact === id) ? "本集已存在"
        : product.scope === "shot" && !maxShot ? "先生成镜头表" : undefined })) : [];

  function openAdd(position: Position, anchor: Position, from?: string) {
    if (running || preview.isPending) {
      setShowCreationBlock(true);
      return;
    }
    preview.reset();
    setPicker({ position, anchor, from });
  }

  function suggestShot(artifact: string) {
    const used = new Set((plan?.nodes ?? []).flatMap(node => {
      const number = node.params.shotNumber;
      return node.artifact === artifact && number !== undefined ? [number] : [];
    }));
    const next = Math.max(0, ...used) + 1;
    if (next <= maxShot) return next;
    for (let number = 1; number <= maxShot; number++) if (!used.has(number)) return number;
    return 1;
  }

  function createPendingEngine(engine: string, origin: { position: Position; from?: string }) {
    const id = "engine-draft:" + crypto.randomUUID();
    setDraft(previous => ({ ...previous, pendingEngines: { ...previous.pendingEngines, [id]: { engine, ...origin } } }), true);
    setPicker(undefined);
    setCanvasPicker(undefined);
    setScriptEdit(undefined);
    setSelected(id);
    setNodeTool({ id, tool: "prompt" });
    setCreatedNodeId(id);
  }

  function updatePendingEngine(id: string, update: Partial<PendingEngine>) {
    setDraft(previous => {
      const engine = previous.pendingEngines?.[id];
      return engine ? { ...previous, pendingEngines: { ...previous.pendingEngines, [id]: { ...engine, ...update } } } : previous;
    });
  }

  function createNode(artifact: string, position: Position, shot?: number, from?: string, promote?: string) {
    if (running || preview.isPending) return;
    const uid = promote?.slice("engine-draft:".length) ?? crypto.randomUUID();
    const request = draft.request ?? { ...form, script: "", manual: true };
    const target = artifact + ":manual-" + uid;
    const source = from ? nodesById.get(from) : undefined;
    const differentShot = shot !== undefined && source?.scope === "shot" && source.params.shotNumber !== shot;
    preview.mutate({
      request: { ...request, shotCount: request.shotMode ? undefined : Math.max(request.shotCount ?? 6, shot ?? 0),
        additions: [...(request.additions ?? []), { id: uid, artifact, position, shotNumber: shot,
          shotId: shot === undefined ? undefined : plan?.shotLayout?.[shot - 1]?.id }],
        links: from && !differentShot ? [...(request.links ?? []), { from, to: target }] : request.links },
      select: target, created: true, promote,
    });
  }

  function chooseProduct(artifact: string) {
    const product = availableProducts.find(entry => entry.id === artifact && !entry.unavailable);
    if (!selected || !product || structureBusy || node?.artifact === artifact) return;
    const retained = node ? draft.request?.productOverrides?.[node.id] : undefined;
    const retainedIndex = retained?.shotId ? plan?.shotLayout?.findIndex(row => row.id === retained.shotId) ?? -1 : -1;
    const retainedNumber = retainedIndex >= 0 ? retainedIndex + 1 : retained?.shotNumber;
    const shot = product.scope === "shot"
      ? Math.min(maxShot, node?.params.shotNumber ?? retainedNumber ?? draftOrigin?.params.shotNumber ?? suggestShot(artifact)) : undefined;
    if (pendingEngine) {
      createNode(artifact, pendingEngine.position, shot, draftOrigin?.id, selected);
      return;
    }
    if (!node || !draft.request) return;
    const request = draft.request;
    preview.mutate({
      request: { ...request, shotCount: request.shotMode ? undefined : Math.max(request.shotCount ?? 6, shot ?? 0),
        productOverrides: { ...request.productOverrides, [node.id]: {
          artifact, shotNumber: shot ?? node.params.shotNumber ?? retainedNumber,
          shotId: shot === undefined ? node.shotIdentity?.id ?? retained?.shotId : plan?.shotLayout?.[shot - 1]?.id,
        } } },
      select: node.id, switchProduct: true,
    });
  }

  function splitPrevis(entry: EngineNode, shots: { shotId: string }[]) {
    const request = draft.request;
    if (!request || structureBusy || shots.length < 2 || shots.length > maxShot) return;
    const position = engineNodePosition(entry, request.manual);
    const additions = shots.slice(1).map((shot, index) => ({
      id: crypto.randomUUID(), artifact: "previs.layouts", shotNumber: index + 2,
      shotId: plan?.shotMode ? shot.shotId : undefined,
      position: { x: position.x, y: position.y + (index + 1) * previewLaneHeight },
    }));
    const ids = [entry.id, ...additions.map(addition => `previs.layouts:manual-${addition.id}`)];
    const remap = (links?: PlanRequest["links"]) => links?.flatMap(link => {
      if (link.to === entry.id) return ids.map(to => ({ from: link.from, to }));
      if (link.from !== entry.id) return [link];
      const number = nodesById.get(link.to)?.params.shotNumber ?? 1;
      return ids[number - 1] ? [{ from: ids[number - 1], to: link.to }] : [];
    });
    preview.mutate({ request: { ...request, additions: [...(request.additions ?? []), ...additions],
      productOverrides: { ...request.productOverrides, [entry.id]: {
        artifact: "previs.layouts", shotNumber: 1, shotId: plan?.shotMode ? shots[0].shotId : undefined,
      } }, links: remap(request.links), excludedLinks: remap(request.excludedLinks),
    }, select: entry.id, duplicatePrevis: { from: entry.id, to: ids.slice(1) } });
  }
  function connectionError(from: string, to: string) {
    return linkError(nodesById.get(from), nodesById.get(to));
  }

  function connectNodes(from: string, to: string) {
    if (!draft.request || running || preview.isPending || connectionError(from, to)) return;
    if (plan?.edges.some(edge => edge.from === from && edge.to === to)) return;
    const links = (draft.request.links ?? []).filter(link => link.from !== from || link.to !== to);
    const excludedLinks = draft.request.excludedLinks?.filter(link => link.from !== from || link.to !== to);
    preview.mutate({ request: { ...draft.request, links: [...links, { from, to }], excludedLinks }, select: to, receiveFromLink: true });
  }

  function removeEngineLinks(links: NonNullable<PlanRequest["links"]>) {
    const request = draft.request;
    if (!request || structureBusy) return;
    const removed = (edge: { from: string; to: string }) =>
      links.some(link => link.from === edge.from && link.to === edge.to);
    const excludedLinks = [...(request.excludedLinks ?? []).filter(link => !removed(link)), ...links.map(({ from, to }) => ({ from, to }))];
    preview.mutate({ request: { ...request, links: request.links?.filter(link => !removed(link)), excludedLinks } });
  }

  function deleteNode() {
    if (!nodeToDelete || structureBusy) return;
    const { id } = nodeToDelete;
    if (draft.pendingEngines?.[id]) {
      setDraft(previous => ({ ...previous, pendingEngines: Object.fromEntries(Object.entries(previous.pendingEngines ?? {})
        .filter(([key]) => key !== id)) }), true);
      if (selected === id) {
        setSelected(null);
        setNodeTool(undefined);
      }
      setDeleteTarget(undefined);
      return;
    }
    const request = draft.request;
    if (!request) return;
    const additions = request.additions?.filter(entry => `${entry.artifact}:manual-${entry.id}` !== id);
    const excludedNodes = additions?.length !== request.additions?.length
      ? request.excludedNodes : [...(request.excludedNodes ?? []), id];
    const links = request.links?.filter(link => link.from !== id && link.to !== id);
    const excludedLinks = request.excludedLinks?.filter(link => link.from !== id && link.to !== id);
    const productOverrides = request.productOverrides && Object.fromEntries(Object.entries(request.productOverrides)
      .filter(([key]) => key !== id));
    preview.mutate({ request: { ...request, additions, excludedNodes, links, excludedLinks, productOverrides } }, {
      onSuccess: () => setDeleteTarget(undefined),
    });
  }

  function updateEdit(nodeId: string, change: (edit: NodeEdit) => NodeEdit) {
    setDraft(previous => {
      if (!previous.plan?.nodes.some(entry => entry.id === nodeId)) return previous;
      const current = previous.edits[nodeId] ?? {};
      const next = change(current);
      if (JSON.stringify(current) === JSON.stringify(next)) return previous;
      return {
        ...previous, edits: { ...previous.edits, [nodeId]: next },
        results: markResults(previous.results, executionInputs(previous.plan, previous.edits,
          { target: nodeId, downstream: true, reuseInputs: true }).scope),
      };
    });
  }
  function saveText(nodeId: string, result: Result, documentPlan: Plan, edited: EditedText) {
    if (readLatestDraft().plan?.hash !== documentPlan.hash) return;
    setDraft(previous => {
      const next = edited.replan?.plan ?? documentPlan;
      const liveIds = new Set(next.nodes.map(entry => entry.id));
      const results = keepResults(previous, next);
      const nextEdits = Object.fromEntries(Object.entries(previous.edits).filter(([id]) => liveIds.has(id)));
      nextEdits[nodeId] = { ...nextEdits[nodeId], textRevision: edited.revisionId };
      return { ...previous, plan: next, request: edited.replan?.request ?? previous.request,
        edits: nextEdits,
        results: mergeResults(results, { [nodeId]: { status: "ready", type: result.type, value: edited.value,
          runId: result.runId, textRevision: edited.revisionId } }, next),
      };
    }, true);
    if (edited.replan) setForm(edited.replan.request);
  }
  function setControl<K extends Control | "sourceText" | "inputMode">(key: K, value: NodeEdit[K]) {
    if (!node) return;
    updateEdit(node.id, current => ({ ...current, [key]: value,
      ...(key === "model" && !value ? { prompt: undefined, temperature: undefined } : {}),
      ...(key === "imageService" && value && current.adoptReference !== true ? { adoptReference: undefined } : {}),
    }));
  }
  function numberInput(key: keyof typeof numberControls) {
    const [label, min, max, step] = numberControls[key];
    return <input type="number" aria-label={label} min={min} max={max} step={step} placeholder="默认"
      value={edit[key] ?? ""} disabled={selectedBusy}
      onChange={event => setControl(key, Number.isFinite(event.target.valueAsNumber) ? event.target.valueAsNumber : undefined)}
      onBlur={event => {
        if (!event.target.value || event.target.validity.valid) return;
        const rounded = Math.round(event.target.valueAsNumber / step) * step;
        setControl(key, Number(Math.min(max, Math.max(min, rounded)).toFixed(1)));
      }} />;
  }
  function attachImage(nodeId: string, url: string, source?: WebReferenceSource) {
    const frame = /^\/v1\/workflow-media\/([a-f0-9]{32}\.png)$/.exec(url)?.[1];
    if (!frame) return "这个节点还没有可引用的图片。";
    const target = nodesById.get(nodeId);
    if (!target) return "找不到要添加参考图的节点。";
    const current = draft.edits[nodeId];
    if (uploadedImages(current).includes(frame)) return "";
    const multi = products[target.artifact].multipleImages;
    if (multi && uploadedImages(current).length + (current?.seriesReferenceIds?.length ?? 0) >= maxImageReferences)
      return `最多可添加 ${maxImageReferences} 张参考图。`;
    updateEdit(nodeId, edit => ({
      ...edit,
      referenceImage: multi ? undefined : frame, referenceImages: multi ? [...uploadedImages(edit), frame] : undefined,
      webReferenceSources: source ? { ...(multi ? edit.webReferenceSources : {}), [frame]: source }
        : multi ? edit.webReferenceSources : undefined,
      sourceText: multi ? shiftLibraryMentions(edit, 1) : edit.sourceText,
      adoptReference: source && products[target.artifact].controls?.includes("adoptReference") ? false : undefined,
    }));
    return "";
  }
  function canvasImage(nodeId: string) {
    return workflowImage(liveResults?.[nodeId] ?? draft.results[nodeId]) || board.items.find(item => item.id === nodeId)?.media?.image;
  }
  function chooseCanvasImage(nodeId: string) {
    if (!canvasPicker || nodeId === canvasPicker.nodeId) return;
    const error = attachImage(canvasPicker.nodeId, canvasImage(nodeId) ?? "");
    setCanvasPicker(error ? { ...canvasPicker, error } : undefined);
  }
  function inputPanel(entry: EngineNode, showSource = true) {
    const input = draft.edits[entry.id] ?? {};
    const nodeBusy = isNodeBusy(entry.id);
    const kinds = products[entry.artifact].references ?? [];
    const isDirectScript = entry.artifact === "script.final" || entry.artifact === "script.draft";
    const placeholder = sourcePlaceholder(entry.artifact);
    const hasConnections = plan?.edges.some(edge => edge.to === entry.id);
    const files = uploadedImages(input);
    const chosenRefs = input.seriesReferenceIds ?? [];
    const mixedVideo = entry.artifact === "shot.video" && !!input.referenceVideo && files.length > 0;
    const videoModel = mediaModels.videoModel?.find(choice => choice.id === input.videoModel);
    const supportsMixedVideo = ["video.i2v", "video.r2v"].every(mode => videoModel?.videoModes?.includes(mode));
    function pasteReference(event: ClipboardEvent<HTMLElement>) {
      if (!kinds.length) return;
      const clipboard = event.clipboardData;
      const files = Array.from(clipboard.files);
      if (!files.length) {
        for (const item of clipboard.items) {
          const file = item.kind === "file" ? item.getAsFile() : null;
          if (file) files.push(file);
        }
      }
      if (!files.length) return;
      event.preventDefault();
      if (!nodeBusy) upload.mutate({ nodeId: entry.id, files });
    }
    const references = [
      ...Array.from({ length: files.length + chosenRefs.length }, (_, index) => `图片${index + 1}`),
      ...(input.referenceVideo ? ["视频1"] : []), ...(input.referenceAudio ? ["音频1"] : []),
    ];
    const referenceExamples = [
      kinds.includes("referenceImage") ? "参考 @图片1 的造型" : "",
      kinds.includes("referenceVideo") ? "参考 @视频1" : "",
      kinds.includes("referenceAudio") ? "参考 @音频1" : "",
    ].filter(Boolean);
    const characterLinks = input.inputMode === "manual" ? [] : (plan?.edges ?? [])
      .filter(edge => edge.to === entry.id && edge.label === "character.anchor_set");
    const change = (patch: Partial<NodeEdit>) => updateEdit(entry.id, current => ({ ...current, ...patch }));
    const seriesAsset = input.seriesAssetId ? seriesReferences.get(input.seriesAssetId) : undefined;
    const revisingSeriesAsset = input.seriesRevision !== undefined;
    const supportsAdopt = !!products[entry.artifact].controls?.includes("adoptReference");
    const directProductKind: ReferenceKind | undefined = entry.artifact === "shot.video" ? "referenceVideo"
      : (entry.engine === "voice" || entry.engine === "music") ? "referenceAudio"
      : (supportsAdopt && kinds.includes("referenceImage")) ? "referenceImage" : undefined;
    const canToggleAdopt = supportsAdopt && (
      entry.artifact === "shot.video" ? !!input.referenceVideo : files.length === 1
    );
    const optionalPromptArtifact = entry.artifact === "character.anchor_set" || entry.artifact === "scene.image" || entry.artifact === "prop.image";
    return <div className="engine-input-content" onPaste={pasteReference}>
      {kinds.length > 0 && <div className="engine-reference-controls">
        <span className="engine-section-title">素材</span>
        {input.seriesAssetId && <div className="engine-reference-controls">
          {seriesAsset && <div className="engine-reference-preview"><ReferencePreviewImage src={seriesAsset.image} alt={seriesAsset.sheet.name} /></div>}
          <small>{seriesAsset ? `${seriesAsset.sheet.name} · ${seriesAsset.label} · 来源 ${seriesAsset.episode}` : "已选用系列人物资产"}</small>
          <label className="engine-field">使用方式
            <select disabled={nodeBusy} value={revisingSeriesAsset ? "revise" : "reuse"}
              onChange={event => change(event.target.value === "revise" ? { seriesRevision: "" } : { seriesRevision: undefined, revisionModel: undefined })}>
              <option value="reuse">直接复用（留空描述直接输出，加描述则基于该定妆扩展生成）</option>
              <option value="revise">用作改图参考</option>
            </select>
          </label>
          {revisingSeriesAsset && <label className="engine-field">改图说明
            <textarea rows={3} maxLength={1200} value={input.seriesRevision} disabled={nodeBusy}
              placeholder="例如 只把蓝色外套改成深灰风衣，保留五官、发型和构图"
              onChange={event => change({ seriesRevision: event.target.value })} />
          </label>}
          {revisingSeriesAsset && <small>改图使用 {seriesEditTitle(input.revisionModel)}。</small>}
          <div className="engine-reference-uploads">
            {series && <Button type="button" disabled={nodeBusy} onClick={() => setSeriesPickerNode(entry.id)}>更换定妆</Button>}
            <Button type="button" variant="ghost" disabled={nodeBusy}
              onClick={() => change({ seriesAssetId: undefined, seriesRevision: undefined, revisionModel: undefined })}>取消选用</Button>
          </div>
        </div>}
        <div className="engine-reference-strip">
          {files.map((asset, index) => <div key={asset} className="engine-reference-thumb">
            <ReferencePreviewImage src={"/v1/workflow-media/" + asset} alt={`参考图 ${index + 1}`} />
            <span className="engine-reference-index" aria-hidden="true">{index + 1}</span>
            {input.webReferenceSources?.[asset] && <a className="engine-reference-web-origin" href={input.webReferenceSources[asset].url}
              target="_blank" rel="noreferrer" title={input.webReferenceSources[asset].title} aria-label={`打开参考图 ${index + 1} 的网页来源`}><Globe size={13} /></a>}
            <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除参考图 ${index + 1}`}
              disabled={nodeBusy} onClick={() => {
                upload.reset();
                const remaining = files.filter(file => file !== asset);
                change({ referenceImage: undefined, referenceImages: remaining.length ? remaining : undefined,
                  webReferenceSources: input.webReferenceSources && Object.fromEntries(Object.entries(input.webReferenceSources)
                    .filter(([frame]) => frame !== asset)),
                  adoptReference: remaining.length === 1 && input.adoptReference === true ? true : undefined,
                  sourceText: removeImageMention(input.sourceText, index + 1) });
              }}><X size={12} /></Button>
          </div>)}
          {chosenRefs.map((id, index) => {
            const asset = seriesReferences.get(id);
            if (!asset) return null;
            return <div key={id} className="engine-reference-thumb" title={`${asset.sheet.name} · ${asset.label}`}>
              <ReferencePreviewImage src={asset.image} alt={asset.sheet.name} />
              <span className="engine-reference-index" aria-hidden="true">{files.length + index + 1}</span>
              <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除${asset.sheet.name}参考图`}
                disabled={nodeBusy} onClick={() => change({ seriesReferenceIds: chosenRefs.filter(key => key !== id),
                  sourceText: removeImageMention(input.sourceText, files.length + index + 1) })}><X size={12} /></Button>
            </div>;
          })}
          <AddReference kinds={kinds}
            multipleImages={!!products[entry.artifact].multipleImages}
            disabled={nodeBusy}
            imagesFull={!!products[entry.artifact].multipleImages && files.length + chosenRefs.length >= maxImageReferences}
            onUpload={(kind, files) => upload.mutate({ nodeId: entry.id, kind, files })}
            onLibrary={series ? () => setSeriesPickerNode(entry.id) : undefined}
            onCanvas={kinds.includes("referenceImage") ? () => setCanvasPicker({ nodeId: entry.id }) : undefined}
            onSearch={products[entry.artifact].webReferenceSearch ? () => setWebSearchNode(entry.id) : undefined} />
        </div>
        {(series || directProductKind) && <div className="engine-reference-uploads">
          {series && <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => setSeriesPickerNode(entry.id)}>
            <Search size={14} />搜索资产库
          </Button>}
          {directProductKind && <DirectProductButton kind={directProductKind} disabled={nodeBusy}
            onUpload={selectedFiles => upload.mutate({ nodeId: entry.id, kind: directProductKind, files: selectedFiles, asProduct: true })} />}
        </div>}
        {!previs && canvasPicker?.nodeId === entry.id && <div className="engine-reference-pick" role="status">
          <span>{canvasPicker.error || "点击画布上已有图片的节点"}</span>
          <Button type="button" variant="ghost" onClick={() => setCanvasPicker(undefined)}>取消选择</Button>
        </div>}
        {!!characterLinks.length && <small>{characterLinks.length} 个角色参考来自连线</small>}
        {kinds.filter(kind => kind !== "referenceImage").map(kind => {
          const asset = input[kind];
          if (!asset) return null;
          const src = "/v1/workflow-media/" + asset;
          const name = referenceSpecs[kind].name;
          return <div key={kind} className="engine-reference-preview">
            {kind === "referenceVideo" ? <video src={src} aria-label={name} controls playsInline preload="metadata" />
              : <audio src={src} aria-label={name} controls preload="metadata" />}
            <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除${name}`}
              title={`移除${name}`} disabled={nodeBusy} onClick={() => {
                upload.reset();
                change({ [kind]: undefined, ...(kind === "referenceVideo" && entry.artifact === "shot.video" ? { adoptReference: undefined } : {}) });
              }}>
              <X size={12} />
            </Button>
          </div>;
        })}
        {canToggleAdopt && <div className="engine-input-mode">
          <span>上传用途</span>
          <div role="group" aria-label="上传用途">
            <button type="button" aria-pressed={input.adoptReference !== true} disabled={nodeBusy}
              onClick={() => change({ adoptReference: false })}>用作参考素材</button>
            <button type="button" aria-pressed={input.adoptReference === true} disabled={nodeBusy}
              onClick={() => change({ adoptReference: true, imageService: undefined, videoModel: undefined, promptModel: undefined, vision: undefined })}>直接作为本节点产物</button>
          </div>
        </div>}
        {input.adoptReference === true && (
          <small>将直接输出上传文件作为本节点产物并传给下游，跳过模型生成。</small>
        )}
        {input.referenceAudio && (entry.engine === "voice" || entry.engine === "music") &&
          <small>上传音频将直接用作本节点的产物。</small>}
        {mixedVideo && !supportsMixedVideo && <small role="status">图片和视频已保留。请选择支持混合参考的视频模型，例如 88api Seedance。</small>}
        {entry.artifact === "shot.video" && !mixedVideo && files.length > 1 && !input.videoModel?.startsWith(registryVideoPrefix) &&
          <small role="status">请为多张参考图选择支持多图的视频模型。</small>}
        {upload.variables?.nodeId === entry.id && (upload.isPending ? <small role="status">正在上传素材…</small>
          : upload.error && <p className="form-error" role="alert">{upload.error.message}</p>)}
      </div>}
      {showSource && placeholder && <div className="engine-input-section">
        <span className="engine-section-title">{optionalPromptArtifact ? "补充描述（可选）" : "描述"}</span>
        <InlinePrompt value={input.sourceText ?? ""} references={references} disabled={nodeBusy}
          placeholder={optionalPromptArtifact
            ? "可选：留空时直接按上游设定或所选资产生成，填写则补充额外要求…"
            : referenceExamples.length && entry.artifact !== "shot.voice"
              ? `输入你的描述，用 @ 引用素材，例如：${referenceExamples.join("，")}` : placeholder}
          onChange={value => change({
            sourceText: value || undefined,
            adoptReference: input.adoptReference === true ? true : undefined,
          })} />
      </div>}
      {isDirectScript && plan && draft.request && <div className="engine-reference-controls">
        <div className="engine-reference-uploads">
          <DirectScriptButton disabled={nodeBusy}
            onUpload={file => {
              void file.text().then(text => uploadDirectScript.mutate({
                nodeId: entry.id, documentPlan: plan, request: draft.request!, directText: text,
              }));
            }} />
          {input.sourceText?.trim() && <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => uploadDirectScript.mutate({
              nodeId: entry.id, documentPlan: plan, request: draft.request!, directText: input.sourceText!,
            })}>直接采用描述为产物</Button>}
          {input.textRevision && <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => change({ textRevision: undefined })}>恢复模型生成</Button>}
        </div>
        {input.textRevision && <small>已直接采用上传/编辑剧本作为本节点产物并同步下游。</small>}
        {uploadDirectScript.variables?.nodeId === entry.id && (uploadDirectScript.isPending ? <small role="status">正在应用剧本产物…</small>
          : uploadDirectScript.error && <p className="form-error" role="alert">{uploadDirectScript.error.message}</p>)}
      </div>}
      {(hasConnections || input.inputMode === "manual") && <div className="engine-input-mode">
        <span>取材方式</span>
        <div role="group" aria-label="取材方式">
          <button type="button" aria-pressed={input.inputMode !== "manual"} disabled={nodeBusy}
            onClick={() => change({ inputMode: undefined })}>沿连线取材</button>
          <button type="button" aria-pressed={input.inputMode === "manual"} disabled={nodeBusy}
            onClick={() => change({ inputMode: "manual" })}>仅用本节点</button>
        </div>
      </div>}
    </div>;
  }
  function confirm(
    target?: string,
    downstream?: boolean,
    force?: boolean,
    reuseInputs?: boolean,
    options?: { skipAutoRun?: boolean; directorRequireReview?: boolean },
  ) {
    const defaultReuse = reuseInputs ?? (
      !!target && !!force && !downstream && !!plan && plan.edges
        .filter(edge => edge.to === target && usesConnection(edge, draft.edits, nodesById.get(target)?.artifact))
        .every(edge => nodesById.get(edge.from)?.source !== undefined || draft.results[edge.from]?.status === "ready")
    );
    const scope: Execution = {
      target, downstream, force, reuseInputs: defaultReuse,
      ...(options?.directorRequireReview ? { directorRequireReview: true } : {}),
    };
    const singleTarget = !previsConfirmation && !pendingRepair ? singleNodeTarget(scope) : undefined;
    const blocked = exclusiveRunning || hasNodeRuns && (!singleTarget || occupiedNodes.has(singleTarget));
    setExecution(scope);
    setPrevisConfirmation(undefined);
    setPendingRepair(undefined);
    setReplanNotice(undefined);
    start.reset();
    if (autoRun && !options?.skipAutoRun && !blocked && !start.isPending && plan) {
      const confirmModelUse = modelUses(plan, draft.edits, scope, visionModels).length > 0;
      setRunConfirmOpen(false);
      start.mutate({ scope, nodeTarget: singleTarget || undefined, confirmModelUse });
      return;
    }
    setRunConfirmOpen(true);
  }

  function repairContinuity(report: string, issue: ContinuityIssue) {
    const repairNode = issue.canApply ? issue.frameNodeId : issue.targetNodeId;
    if (!repairNode || !nodesById.has(repairNode)) return;
    setContinuityFollowup({ report, shotId: issue.shotId, number: issue.shotNumber });
    setSelected(repairNode);
    setNodeTool({ id: repairNode, tool: issue.canApply ? "parameters" : "prompt" });
    if (!issue.canApply) return;
    confirm(issue.videoNodeId ?? repairNode, false, true, false, { skipAutoRun: true });
    if (issue.videoNodeId)
      setExecution({ target: issue.videoNodeId, force: true, reuseInputs: false, repairFrameNodeId: repairNode });
    setPendingRepair(issue);
  }

  function recheckContinuity() {
    if (!continuityFollowup || !nodesById.has(continuityFollowup.report)) return;
    const { report, shotId } = continuityFollowup;
    setSelected(report);
    setNodeTool({ id: report, tool: "parameters" });
    setExecution({ target: report, reuseInputs: true, force: true, reviewAroundShotId: shotId });
    setPrevisConfirmation(undefined);
    setPendingRepair(undefined);
    start.reset();
    setRunConfirmOpen(true);
  }

  function generatePrevis(target: string, onGenerated: PrevisGenerated) {
    const reuseInputs = (plan?.edges ?? []).filter(edge => edge.to === target && usesConnection(edge, draft.edits, nodesById.get(edge.to)?.artifact))
      .every(edge => nodesById.get(edge.from)?.source !== undefined || draft.results[edge.from]?.status === "ready");
    const scope = { target, downstream: false, force: true, reuseInputs };
    setExecution(scope);
    start.reset();
    if (!autoRun && modelUses(plan, draft.edits, scope, visionModels).length) {
      setPrevisConfirmation({ onGenerated });
      setRunConfirmOpen(true);
      return;
    }
    start.mutate({ scope, confirmModelUse: modelUses(plan, draft.edits, scope, visionModels).length > 0, onGenerated });
  }

  const confirmTarget = !previsConfirmation && !pendingRepair ? singleNodeTarget(execution) : undefined;
  const blockedByRuns = exclusiveRunning || hasNodeRuns && (!confirmTarget || occupiedNodes.has(confirmTarget));
  const directorSelection = previs ? (nodesById.get(previs.nodeId ?? "")?.artifact === "previs.layouts" ? previs.nodeId
    : plan?.nodes.find(entry => entry.artifact === "previs.layouts")?.id)
    : editing ? composeTarget : selected;

  function directorContext(): DirectorContext {
    const current = readLatestDraft();
    const ids = new Set(current.plan?.nodes.map(entry => entry.id));
    const { edits, continuityEdits, previsEdits } = workflowInputs(current);
    return {
      request: current.request ?? { ...form, manual: true },
      edits,
      selected: directorSelection, seriesKey: series?.key, boardId: id, nextEpisodeId: showrunner?.nextEpisodeId?.(),
      runId: current.runId ?? (directorSelection ? current.nodeRuns?.[directorSelection] : undefined) ?? Object.values(current.nodeRuns ?? {})[0],
      failed: Object.keys(current.results).filter(key => ids.has(key) && (current.results[key].status === "failed" || current.results[key].lastAttempt)),
      continuityEdits, previsEdits,
      assets: [...(seriesCatalog.data?.assets ?? []).map(asset => ({
        id: asset.id, label: asset.label, type: "character", episode: asset.episode, sheet: asset.sheet?.name,
      })), ...(seriesAssetCatalog.data?.assets ?? []).map(asset => ({
        id: asset.id, label: asset.title, type: asset.type, episode: asset.episode,
        nodeId: current.plan?.nodes.find(node => node.title === asset.title && node.artifact === asset.type)?.id,
      }))],
    };
  }

  async function renderAllPrevis(nodeIds?: string[]) {
    const plan = draft.plan;
    if (!plan) return;
    previsRenderStop.current = false;
    const targets = nodeIds?.length ? new Set(nodeIds) : undefined;
    const assetSource = series && { seriesKey: series.key, episode: code };
    const sessions: Record<string, PrevisSession> = { ...(draft.previsSessions ?? {}) };
    for (const node of plan.nodes) {
      if (previsRenderStop.current) break;
      if (node.artifact !== "previs.layouts" || (targets && !targets.has(node.id))) continue;
      const layouts = previsLayouts(draft.results[node.id]);
      if (!layouts.length) continue;
      const basis = JSON.stringify(layouts);
      const previous = sessions[node.id]?.basis === basis ? sessions[node.id] : undefined;
      const session: PrevisSession = {
        basis, layouts, selected: previous?.selected ?? layouts[0]?.shotId,
        edits: previous?.edits ?? {}, previews: previous?.previews ?? {},
      };
      for (const layout of layouts) {
        if (previsRenderStop.current) break;
        const revision = previsRevision(session.edits[layout.shotId]);
        if (session.previews[layout.shotId]?.revision === revision) continue;
        try {
          const media = await renderPrevisPreview(applyPrevisEdit(layout, session.edits[layout.shotId]), assetSource);
          if (previsRenderStop.current) break;
          session.previews = { ...session.previews, [layout.shotId]: { revision, media } };
          sessions[node.id] = session;
          setDraft(previousDraft => ({ ...previousDraft,
            previsSessions: { ...(previousDraft.previsSessions ?? {}), [node.id]: session } }));
        } catch { /* 单镜渲染失败保留布局，继续下一个。 */ }
      }
    }
    setDraft(previousDraft => ({ ...previousDraft, previsSessions: { ...sessions } }));
  }

  function applyPrevisEdits(entries: NonNullable<DirectorChange["previsEdits"]>) {
    setDraft(previous => {
      const sessions = { ...(previous.previsSessions ?? {}) };
      for (const [nodeId, shotEdits] of Object.entries(entries)) {
        const layouts = previsLayouts(previous.results[nodeId]);
        if (!layouts.length) continue;
        const basis = JSON.stringify(layouts);
        const current = sessions[nodeId]?.basis === basis ? sessions[nodeId] : {
          basis, layouts, selected: layouts[0]?.shotId, edits: {}, previews: {},
        } as PrevisSession;
        const edits = { ...current.edits };
        const previews = { ...current.previews };
        for (const [shotId, raw] of Object.entries(shotEdits)) {
          const patch = raw as PrevisEdit;
          edits[shotId] = { ...(edits[shotId] ?? {}), ...patch,
            shot: { ...(edits[shotId]?.shot ?? {}), ...(patch.shot ?? {}) } };
          delete previews[shotId];
        }
        sessions[nodeId] = { ...current, edits, previews };
      }
      return { ...previous, previsSessions: sessions,
        results: markResults(previous.results, Object.keys(entries)) };
    });
  }

  async function applyDirectorChange(change: DirectorChange, expected: DirectorContext) {
    const { op, target, runId, handoff } = change;
    if (change.op === "stop-previs") {
      previsRenderStop.current = true;
      return;
    }
    if (change.op === "previs-edit") {
      applyPrevisEdits(change.previsEdits ?? {});
      return;
    }
    if (change.op === "download-master") {
      const nodeId = change.target;
      const result = nodeId ? draft.results[nodeId] : undefined;
      const url = workflowClip(result)?.video ?? workflowImage(result) ?? workflowAudio(result);
      if (url) {
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = `${title}-${code}-成片`;
        anchor.rel = "noreferrer";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
      }
      return;
    }
    if (change.op === "render-previs") {
      await renderAllPrevis(change.targets);
      return;
    }
    // 自动补齐“合成前检查 → 成片”的连线后，先把修好的计划应用到画布，再挂运行。
    if (change.planRepair && change.request) {
      await preview.mutateAsync({ request: change.request, directorEdits: change.edits as Draft["edits"] });
    }
    if (runId) {
      if (op === "pause" || op === "resume" || op === "cancel") {
        controls.reset();
        void client.invalidateQueries({ queryKey: ["engine-run", runId] });
        void client.invalidateQueries({ queryKey: ["director-task", runId] });
      } else {
        setStoryboardNotice("");
        setNodeRunError("");
        setDraft(previous => ({ ...previous, runId, runHistory: [runId, ...(previous.runHistory ?? [])].slice(0, 24) }));
      }
    }
    if (op === "pause" || op === "resume" || op === "cancel") return;
    const { assets: _currentAssets, ...currentContext } = directorContext();
    const { assets: _expectedAssets, ...expectedContext } = expected;
    if (JSON.stringify({ ...currentContext, runId: expected.runId }) !== JSON.stringify(expectedContext)) {
      if (runId) return;
      throw new Error("画布已变化，请重新提出计划。");
    }
    if (op === "production") {
      if (!showrunner?.createProduction) throw new Error("当前入口无法创建单集。");
      await showrunner.createProduction(change);
      return;
    }
    if (op === "adopt-character") {
      const targets = change.targets ?? [];
      setDraft(previous => {
        if (!previous.plan) return previous;
        const edits = { ...previous.edits, ...(change.edits as Draft["edits"]) };
        const stale = new Set(targets.flatMap(target =>
          [...executionInputs(previous.plan!, edits, { target, downstream: true, reuseInputs: false }).scope]));
        return { ...previous, edits, results: markResults(previous.results, stale) };
      }, true);
      setStoryboardNotice(`已采用人物资产 · ${targets.length} 个节点待更新`);
      return;
    }
    if (op === "register-asset") {
      if (!series || !change.assetKind || !change.name || !change.url) throw new Error("资产信息不完整。");
      if (change.assetKind === "character") {
        await saveSeriesCharacter(series.key, { image: change.url, episode: code, label: change.name,
          sheet: { name: change.name, aliases: [], promptFragment: "" } });
      } else {
        await updateSeriesAssets({ seriesKey: series.key, episode: code, entries: [{
          type: change.assetKind === "scene" ? "scene.image" : "prop.image",
          title: change.name, value: { image: change.url },
        }] });
      }
      await Promise.all([
        client.invalidateQueries({ queryKey: ["series-characters", series.key] }),
        client.invalidateQueries({ queryKey: ["series-assets", series.key] }),
      ]);
      setStoryboardNotice(`已存入资产库 · ${change.name}`);
      return;
    }
    if (["plan", "add", "remove", "link", "unlink", "batch"].includes(op)) {
      await preview.mutateAsync({ request: change.request, directorEdits: change.edits as Draft["edits"] });
      if (op === "batch" && change.previsEdits) applyPrevisEdits(change.previsEdits);
    } else if ((op === "edit" || op === "rework") && target) {
      setDraft(previous => {
        if (!previous.plan) return previous;
        const edited = change.edits[target];
        if (!edited || JSON.stringify(expected.edits[target]) === JSON.stringify(edited)) return previous;
        return { ...previous, edits: { ...previous.edits, [target]: {
          ...edited, webReferenceSources: previous.edits[target]?.webReferenceSources,
        } as NodeEdit }, results: markResults(previous.results, executionInputs(previous.plan, previous.edits,
          { target, downstream: true, reuseInputs: true }).scope) };
      }, true);
    }
    if (handoff) {
      showrunner?.openCanvas(false);
      confirm(handoff.target ?? undefined, handoff.downstream, handoff.force, handoff.reuseInputs,
        { directorRequireReview: handoff.directorRequireReview });
    }
  }

  const runDialog = <Modal open={runConfirmOpen} onOpenChange={open => {
    if (!open && !start.isPending) { setRunConfirmOpen(false); setPendingRepair(undefined); }
  }} title="确认运行计划">
    <div className="run-form">
      <p>{execution.target ? plan?.nodes.find(entry => entry.id === execution.target)?.title : `全图 · ${plan?.shotCount} 镜 · ${plan?.nodes.length} 个节点`}</p>
      {execution.recoverFrom && <p>优先复用已落盘且仍有效的产物。中断时未返回结果的云端请求可能已经计费，续跑会重新提交缺失的节点。</p>}
      {execution.reviewAroundShotId && <p>使用已生成的镜头，只复核第 {continuityFollowup?.number} 镜的前后接点。</p>}
      {pendingRepair && <p>第 {pendingRepair.shotNumber} 镜由{pendingRepair.expected.character}用{handNames[pendingRepair.expected.hand]}持{pendingRepair.expected.prop}。本次更新首帧{pendingRepair.videoNodeId && "和对应视频"}。</p>}
      {execution.target && execution.force && !execution.recoverFrom && !previsConfirmation && !execution.reviewAroundShotId && !pendingRepair && <fieldset className="engine-run-scope" disabled={start.isPending}>
        <legend>运行范围</legend>
        <label className="engine-check"><input type="radio" name="engine-scope" checked={!!execution.reuseInputs}
          onChange={() => setExecution(previous => ({ ...previous, downstream: false, reuseInputs: true }))} />仅此节点（使用已就绪的上游产物）</label>
        <label className="engine-check"><input type="radio" name="engine-scope" disabled={hasNodeRuns} checked={!execution.downstream && !execution.reuseInputs}
          onChange={() => setExecution(previous => ({ ...previous, downstream: false, reuseInputs: false }))} />补齐上游并运行</label>
        <label className="engine-check"><input type="radio" name="engine-scope" disabled={hasNodeRuns} checked={!!execution.downstream}
          onChange={() => setExecution(previous => ({ ...previous, downstream: true, reuseInputs: false }))} />此节点及下游</label>
      </fieldset>}
      {!!runModels.length && <p>本次会调用 {runModels.map(id => [...textModels, ...imageServices, ...mediaModels.videoModel ?? []].find(model => model.id === id)?.title ?? id).join("、")}。
        费用按服务商账单结算。</p>}
      {storyboardModelRun && <p>分镜模型返回空白或不完整的镜头表时，会自动重试 1 次。</p>}
      {runModels.some(id => id === seriesEditModel || id === seriesEditTitle(alternateEditModel)) &&
        <p>本次改图会将选中的参考图和改图说明发送给 Sudorelay。</p>}
      {runModels.some(id => id.startsWith(registryImagePrefix)) && <p>出图提示词和模型支持的参考素材会发送给所选服务。</p>}
      {runModels.some(id => id.startsWith(registryVideoPrefix)) && <p>视频提示词与参考素材将发送给 88api。云端时长不足 4 秒按 4 秒生成，导出再裁回镜头时长。</p>}
      {stagedSceneRun && <p>场景参考图会依次生成原图、俯视图和四机位。已有单张原图时出图 2 次，其余情况最多 3 次。成功解读参考图后，还会验收展示板的一致性。</p>}
      {runModels.some(id => id.startsWith(referenceVisionLabel + " · 读图 · ")) &&
        <p>所选模型会一起解读参考图并优化提示词。解读失败时，会用同一模型按文字优化。出图仍会使用上传的参考图。</p>}
      {runModels.some(id => id.endsWith("（" + visualVerdictLabel + "）")) &&
        <p>审片会将首帧或从视频提取的样本画面发送给所选视觉模型。</p>}
      {runModels.some(id => Object.values(workflowVision).some(check => id.endsWith("（" + check.label + "）"))) &&
        <p>本次视觉模型会读取对应节点的参考图、首帧或视频按时间抽取的样本。</p>}
      {runModels.includes(speechCloudModel) && <p>对白文本会发送给百炼语音服务。</p>}
      {runModels.includes(musicCloudModel) && <p>配乐提示词会发送给所选配乐服务。</p>}
      {hasNodeRuns && <p>{blockedByRuns ? "请等待当前任务结束。" : "其他节点正在运行，本次只运行当前节点。"}</p>}
      {start.error && <p className="form-error" role="alert">{start.error.message}</p>}
      <div className="form-actions"><Button type="button" variant="primary" onClick={() => start.mutate({
        scope: execution, nodeTarget: confirmTarget || undefined,
        confirmModelUse: runModels.length > 0, onGenerated: previsConfirmation?.onGenerated, repair: pendingRepair,
      })} disabled={start.isPending || blockedByRuns}>确认并运行</Button></div>
    </div>
  </Modal>;

  const referenceLibrary = series && seriesPickerNode && seriesPickerProduct && <SeriesAssetLibrary series={series} episode={code}
      onClose={() => setSeriesPickerNode(undefined)} pick={{
        kinds: (products[seriesPickerProduct].references ?? []).map(kind => ({
          referenceImage: "image", referenceVideo: "video", referenceAudio: "audio",
        } as const)[kind]),
        selection: draft.edits[seriesPickerNode]?.seriesReferenceIds,
        selectionLimit: maxImageReferences - uploadedImages(draft.edits[seriesPickerNode]).length,
        onUse: asset => {
          if (!asset.url) return "素材文件不可用。";
          if (asset.kind === "image") {
            const message = attachImage(seriesPickerNode, asset.url);
            if (!message && !products[seriesPickerProduct].multipleImages) setSeriesPickerNode(undefined);
            return message;
          }
          const file = asset.url.slice("/v1/workflow-media/".length);
          updateEdit(seriesPickerNode, current => asset.kind === "video"
            ? { ...current, referenceVideo: file }
            : { ...current, referenceAudio: file });
          setSeriesPickerNode(undefined);
        },
        onToggleCharacter: seriesPickerProduct === "shot.image" ? asset => {
          updateEdit(seriesPickerNode, current => {
            const keys = current.seriesReferenceIds ?? [];
            const index = keys.indexOf(asset.id);
            return { ...current, adoptReference: undefined, seriesReferenceIds: index < 0
              ? [...keys, asset.id] : keys.filter(key => key !== asset.id),
              sourceText: index < 0 ? current.sourceText
                : removeImageMention(current.sourceText, uploadedImages(current).length + index + 1) };
          });
        } : undefined,
        onCharacter: seriesPickerProduct === "character.anchor_set" ? (asset, mode) => {
          updateEdit(seriesPickerNode, current => ({
            ...current, seriesAssetId: asset.id, adoptReference: undefined,
            seriesRevision: mode === "revise" ? "" : undefined,
            revisionModel: mode === "revise" ? current.revisionModel : undefined,
          }));
          setSeriesPickerNode(undefined);
        } : undefined,
      }} />;

  const webSearchTarget = webSearchNode ? nodesById.get(webSearchNode) : undefined;
  const webSearchProduct = webSearchTarget && products[webSearchTarget.artifact];
  const webSearchDialog = webSearchTarget && webSearchProduct?.webReferenceSearch && <WebReferenceSearch key={webSearchTarget.id}
    title={webSearchProduct.title} onClose={() => setWebSearchNode(undefined)}
    canAdd={!isNodeBusy(webSearchTarget.id) && (!webSearchProduct.multipleImages || uploadedImages(draft.edits[webSearchTarget.id]).length
      + (draft.edits[webSearchTarget.id]?.seriesReferenceIds?.length ?? 0) < maxImageReferences)}
    onUse={(frame, { title, url }) => attachImage(webSearchTarget.id, `/v1/workflow-media/${frame}`, { title, url })} />;

  const choicesFor = (artifact: string): Record<ModelField, CanvasModelChoice[]> => ({
    model: textModels, promptModel: textModels,
    imageService: imageServices.filter(model => !model.roles || model.roles.includes(products[artifact]?.provider)),
    videoModel: mediaModels.videoModel ?? [], voiceModel: mediaModels.voiceModel ?? [], musicModel: mediaModels.musicModel ?? [],
    visionModel: visionChoices(artifact, visionModels),
    revisionModel: [{ id: alternateEditModel, title: seriesEditTitle(alternateEditModel), provider: "Sudorelay", menuTitle: alternateEditModel }],
  });
  const modelDefaults: Record<ModelField, string> = {
    model: "本地规则", imageService: "默认出图模型", videoModel: "FFmpeg · 静帧运镜",
    voiceModel: "Breeze TTS", musicModel: "优先本地素材，缺失时用和弦垫音", visionModel: "关闭视觉抽检",
    revisionModel: seriesEditModel, promptModel: "使用原提示词",
  };

  const editModels = (entry: EngineNode, patch: Partial<NodeEdit>) =>
    updateEdit(entry.id, current => ({ ...current, ...patch }));

  function hasCreativeModel(entry: EngineNode, current: NodeEdit) {
    const stopsNormalGen = isPureSeriesReuse(current) || current.seriesRevision !== undefined;
    return !entry.source && !stopsNormalGen && (!current.referenceVideo || current.videoModel?.startsWith(registryVideoPrefix)) &&
      (!current.adoptReference || current.imageService) && current.adoptReference !== true && ["image", "video"].includes(entry.engine);
  }

  function renderModelPicker(entry: EngineNode, current: NodeEdit, field: ModelField) {
    const referenceOptimizer = field === "promptModel" && !!referenceVisionProducts[entry.artifact];
    const requiredVision = entry.artifact === "review.verdict" && field === "visionModel";
    const workflowCheck = field === "visionModel" ? workflowVisionFor(entry.artifact) : undefined;
    const label = referenceOptimizer ? referenceVisionLabel
      : requiredVision ? "审片 · VLM"
      : workflowCheck ? workflowCheck.label + " · VLM"
      : entry.artifact === "shot.video" && field === "imageService" ? "起始画面模型" : modelLabels[field];
    const uploadedVideo = field === "videoModel" && !!current.referenceVideo;
    const hasImages = field === "videoModel" && uploadedImages(current).length > 0;
    const usesVision = field === "visionModel" || referenceOptimizer && !!current.vision;
    const currentModel = usesVision
      ? (requiredVision || current.vision ? current.visionModel ?? defaultVisionModelId : "") : current[field] ?? "";
    const defaultTitle = workflowCheck ? "关闭" + workflowCheck.label : uploadedVideo && hasImages ? "选择混合参考模型"
      : uploadedVideo ? "FFmpeg · 裁切上传视频" : modelDefaults[field];
    const available = choicesFor(entry.artifact);
    const imageReaders = referenceOptimizer ? available.visionModel : [];
    const imageReaderIds = new Set(imageReaders.map(choice => choice.id));
    const choices = (referenceOptimizer ? [
      ...imageReaders.map(choice => ({ ...choice, detail: "图文优化" })),
      ...available.promptModel.filter(choice => !imageReaderIds.has(choice.id)).map(choice => ({ ...choice, detail: "文字优化" })),
    ] : available[field].filter(choice =>
      !uploadedVideo || choice.videoModes?.includes("video.r2v") && (!hasImages || choice.videoModes.includes("video.i2v"))
        || choice.id === currentModel && choice.id.startsWith(registryVideoPrefix)
    ).map(choice => ({
      ...choice,
      detail: field === "videoModel"
        ? videoModelGroups.filter(group => choice.videoModes?.includes(group.mode)).map(group => group.label).join(" / ")
        : undefined,
    })));
    const reasoning = usesVision ? {
      preset: "vision" as const, value: current.visionEffort,
      onChange: (effort?: Effort) => editModels(entry, { visionEffort: effort }),
    } : field === "promptModel" ? {
      preset: "creative" as const, value: current.promptEffort,
      onChange: (effort?: Effort) => editModels(entry, { promptEffort: effort }),
    } : field === "model" ? {
      preset: textPreset(entry.artifact), value: current.reasoningEffort,
      onChange: (effort?: Effort) => editModels(entry, { reasoningEffort: effort }),
    } : undefined;
    return <ModelMenu key={field} label={label} model={uploadedVideo && currentModel === "h3" ? "" : currentModel} disabled={isNodeBusy(entry.id)} vision={usesVision}
      choices={requiredVision ? choices : [{ id: "", title: defaultTitle, provider: "默认" }, ...choices]} reasoning={reasoning}
      onChange={model => {
        const value = model || undefined;
        if (referenceOptimizer) {
          const readsImages = imageReaderIds.has(model);
          editModels(entry, { vision: readsImages || undefined, visionModel: readsImages ? value : undefined,
            promptModel: readsImages ? undefined : value, adoptReference: undefined });
        } else if (field === "visionModel")
          editModels(entry, { vision: value && !requiredVision ? true : undefined, visionModel: value });
        else if (field === "model" && !value)
          editModels(entry, { model: undefined, prompt: undefined, temperature: undefined, reasoningEffort: undefined, maxTokens: undefined });
        else if (field === "imageService" || field === "promptModel")
          editModels(entry, { [field]: value, adoptReference: undefined });
        else editModels(entry, { [field]: value });
      }} />;
  }

  function renderModelPickers(entry: EngineNode, current: NodeEdit, fields: ModelField[], fixed?: string) {
    const primary = fields.filter(field => field !== "visionModel" && (entry.artifact !== "shot.video" || field !== "imageService"));
    if (hasCreativeModel(entry, current)) primary.push("promptModel");
    if (fields.includes("visionModel") && !referenceVisionProducts[entry.artifact]) primary.push("visionModel");
    if (!primary.length && !fixed) return null;
    return <div className="engine-compact-models">
      {fixed && <span className="engine-fixed-model">{fixed}</span>}
      {primary.map(field => renderModelPicker(entry, current, field))}
    </div>;
  }

  function renderModelTuning(entry: EngineNode, current: NodeEdit, fields: ModelField[]) {
    const requiredVision = entry.artifact === "review.verdict";
    const referenceOptimizer = !!referenceVisionProducts[entry.artifact];
    const usesVision = fields.includes("visionModel") && (current.vision || requiredVision)
      && (!referenceOptimizer || hasCreativeModel(entry, current));
    const visionId = current.visionModel ?? defaultVisionModelId;
    const nodeBusy = isNodeBusy(entry.id);
    return <>
      {fields.includes("model") && current.model && <ModelSampling model={current.model}
        label={modelLabels.model} preset={textPreset(entry.artifact)} disabled={nodeBusy} outputLimit
        value={{ temperature: current.temperature, effort: current.reasoningEffort, maxTokens: current.maxTokens }}
        onChange={(next: Tuning) => editModels(entry, { temperature: next.temperature, reasoningEffort: next.effort, maxTokens: next.maxTokens })} />}
      {usesVision && <ModelSampling model={visionId}
        label={referenceOptimizer ? referenceVisionLabel : "VLM"} preset="vision" disabled={nodeBusy} value={{ temperature: current.visionTemperature, effort: current.visionEffort }}
        onChange={next => editModels(entry, { visionTemperature: next.temperature, visionEffort: next.effort })} />}
      {hasCreativeModel(entry, current) && current.promptModel && !(referenceOptimizer && usesVision) && <ModelSampling model={current.promptModel}
        label={referenceOptimizer ? referenceVisionLabel : "创意提示词"} preset="creative" disabled={nodeBusy} value={{ temperature: current.promptTemperature, effort: current.promptEffort }}
        onChange={next => editModels(entry, { promptTemperature: next.temperature, promptEffort: next.effort })} />}

    </>;
  }

  const directorTools = <>
    {showrunner && <DirectorDrawer key={id} host={showrunner.host} open={showrunner.open && !scriptPlanning} onClose={showrunner.onClose}
      view={showrunner.view} onToggleView={showrunner.onToggleView} onExpression={showrunner.onExpression}
      title={title} code={code} conversationId={id} nodes={directorNodes} results={{ ...draft.results, ...liveResults }}
      canvasProjects={showrunner.canvasProjects} surfaceCanvasId={showrunner.surfaceCanvasId} onChooseCanvas={showrunner.onChooseCanvas}
      activeNodes={runningNodeIds} busy={structureBusy} runHistory={draft.runHistory}
      context={directorContext} onApply={applyDirectorChange} selectedId={directorSelection}
      autoRun={autoRun} onAutoRunChange={toggleAutoRun}
      replanNotice={replanNotice} onContinueWorkflow={() => {
        const target = replanNotice?.target;
        setReplanNotice(undefined);
        if (plan) confirm(target);
      }}
      picking={!!directorPick} onPickNode={pick => {
        setDirectorPick(() => pick);
        if (pick) showrunner.openCanvas(true);
      }}
      mentionRef={directorMention} onMentionActive={setDirectorMentionActive}
      onOpenNode={target => {
        if (!nodesById.has(target)) return;
        showrunner.openCanvas(true);
        setSelected(target); setNodeTool({ id: target, tool: "parameters" }); setScriptEdit(undefined);
        setDirectorFocus({ id: target });
      }}
      onImportScript={(text, options) => {
        if (options?.seriesMode && text) {
          setSeriesImportDraft({ openId: Date.now(), script: text });
        } else {
          setSeriesImportDraft(undefined);
          setForm(current => text ? { ...current, script: text } : current);
        }
        setScriptPlanning(true);
      }} />}
    {showrunner && <ShowrunnerDialog open={planning} onClose={() => setScriptPlanning(false)}
      request={form} onChange={setForm} pending={preview.isPending} running={running} seriesDraft={seriesImportDraft}
      error={preview.error?.message} replacing={draft.request?.manual}
      onCreateEpisodes={showrunner.createEpisodes} seriesPending={showrunner.seriesPending} seriesError={showrunner.seriesError}
      seriesDestination={<p>{series ? `分集将添加到「${series.title}」` : "分集将创建一个新系列"}</p>}
      onSubmit={request => {
        const previous = draft.request;
        const selectedProducts = request.products ?? defaultProducts;
        const previousProducts = previous?.products ?? defaultProducts;
        if (previous?.shotMode === "storyboard" && previous.episodeId === request.episodeId &&
            previousProducts.length === selectedProducts.length && previousProducts.every(product => selectedProducts.includes(product))) {
          request = { ...previous, ...request, shotLayoutBasis: previous.shotLayoutBasis ?? plan?.storyboardBasis };
        }
        preview.mutate({ request }, { onSuccess: () => { setScriptPlanning(false); showrunner.openCanvas(false); } });
      }} />}
  </>;

  if (!visible) return <>{directorTools}</>;
  if (editing) return <>{directorTools}{renderTimeline()}</>;
  if (previs) {
    const shotNode = layoutNode ? plan?.edges.find(edge => edge.to === layoutNode.id && nodesById.get(edge.from)?.artifact === "shot.list")?.from : undefined;
    const layoutResult = layoutNode && (liveResults?.[layoutNode.id] ?? draft.results[layoutNode.id]);
    const shotsResult = shotNode ? (liveResults?.[shotNode] ?? draft.results[shotNode]) : undefined;
    const shotOptions = (shotsResult?.value as { shots?: { shotId?: string; description?: string }[] } | undefined)?.shots;
    const savedSession = layoutNode && draft.previsSessions?.[layoutNode.id];
    const layouts = layoutResult?.status === "ready" ? previsLayouts(layoutResult) : savedSession?.layouts ?? [];
    const streamed = layoutNode && previsEvents?.runId === draft.runId ? previsEvents?.nodes[layoutNode.id] : undefined;
    const creatingLayout = running && !!layoutNode && (execution.target === layoutNode.id ||
      runningNodeIds.has(layoutNode.id) || !!streamed || !layouts.length);
    const basis = layoutResult?.status === "ready" ? JSON.stringify(layouts) : savedSession?.basis ?? "[]";
    const layoutEdit = (layoutNode ? draft.edits[layoutNode.id] : undefined) ?? {};
    const updateLayoutModel = (patch: Partial<NodeEdit>) => {
      if (layoutNode) updateEdit(layoutNode.id, entry => ({ ...entry, ...patch }));
    };
    const canvasReferences = canvasPicker ? board.items.flatMap(item => {
      if (item.id === canvasPicker.nodeId) return [];
      const image = canvasImage(item.id);
      return image && /^\/v1\/workflow-media\/[a-f0-9]{32}\.png$/.test(image) ? [{ item, image }] : [];
    }) : [];
    return <>
      {directorTools}
      <PrevisPage key={layoutNode?.id} title={title} code={code} node={layoutNode?.title} backHref={canvasHref}
        workspaceId={id} series={series} assetSource={series && { seriesKey: series.key, episode: code }}
        references={[
          ...(plan?.nodes.flatMap(entry => {
            const data = (liveResults?.[entry.id] ?? draft.results[entry.id])?.value as { primaryImage?: string } | undefined;
            const image = entry.artifact === "scene.image" && (data?.primaryImage ?? canvasImage(entry.id));
            return image ? [{ url: image, label: entry.title }] : [];
          }) ?? []),
          ...uploadedImages(layoutEdit).map((image, index) => ({ url: "/v1/workflow-media/" + image, label: `节点参考图 ${index + 1}` })),
        ]}
        initialShot={previs.shotId ?? undefined}
        nodes={layoutNodes} nodeId={layoutNode?.id} onSelectNode={id => replaceWorkspaceLocation(withOpenDirector(workspacePrevisHref(canvasHref, id)))}
        onBack={() => {
          if (window.history.state?.workspaceFrom === canvasHref) window.history.back();
          else replaceWorkspaceLocation(withOpenDirector(canvasHref));
        }}
        basis={basis} layouts={layouts} session={savedSession?.basis === basis ? savedSession : undefined}
        generating={creatingLayout} live={streamed} stage={run.data?.stage}
        shotOptions={shotOptions} running={running}
        hasShotInput={!!(layoutNode && (shotNode && draft.edits[layoutNode.id]?.inputMode !== "manual" ||
          draft.edits[layoutNode.id]?.sourceText?.trim() || draft.edits[layoutNode.id]?.referenceImage))}
        inputs={layoutNode && inputPanel(layoutNode)}
        modelPickers={layoutNode && renderModelPickers(layoutNode, layoutEdit, ["model", "visionModel"])}
        modelParameters={layoutNode && <>
          {renderModelTuning(layoutNode, layoutEdit, ["model", "visionModel"])}
          {layoutEdit.model && <label className="engine-field">模型专用指令
            <textarea rows={3} maxLength={5000} className="engine-prompt" disabled={isNodeBusy(layoutNode.id)}
              value={layoutEdit.prompt ?? layoutNode.params.prompt ?? ""}
              onChange={event => updateLayoutModel({ prompt: event.target.value })} />
          </label>}
        </>}
        adding={preview.isPending}
        error={start.error?.message || layoutResult?.error || preview.error?.message || run.error?.message || run.data?.error || assetWarning || storageError}
        onGenerate={onGenerated => { if (layoutNode) generatePrevis(layoutNode.id, onGenerated); }}
        onAddNode={() => {
          const request = draft.request;
          if (request?.shotMode === "storyboard" && !request.manual && !layoutNodes.length) {
            const products = new Set([...(request.products ?? defaultProducts), "previs.layouts"]);
            preview.mutate({ request: { ...request, products: Array.from(products) } });
            return;
          }
          const shotList = plan?.nodes.find(entry => entry.artifact === "shot.list");
          createNode("previs.layouts", { x: Math.max(80, ...(plan?.nodes.map(entry => entry.position.x + 400) ?? [])), y: shotList?.position.y ?? 90 });
        }}
        updateSession={change => {
          if (!layoutNode) return;
          setDraft(previous => {
            if (!previous.plan?.nodes.some(node => node.id === layoutNode.id && node.artifact === "previs.layouts")) return previous;
            const current = previous.previsSessions?.[layoutNode.id];
            const next = change(current?.basis === basis ? current : undefined);
            const sessions = { ...previous.previsSessions };
            if (next) sessions[layoutNode.id] = next;
            else delete sessions[layoutNode.id];
            if (JSON.stringify(current?.edits ?? {}) === JSON.stringify(next?.edits ?? {})) return { ...previous, previsSessions: sessions };
            const affected = new Set<string>();
            for (const edge of plan?.edges ?? []) {
              if (edge.from !== layoutNode.id || previous.edits[edge.to]?.referenceVideo) continue;
              const consumer = nodesById.get(edge.to);
              const shotId = consumer?.shotIdentity?.id ?? shotOptions?.[(consumer?.params.shotNumber ?? 1) - 1]?.shotId;
              if (shotId && JSON.stringify(current?.edits[shotId]) === JSON.stringify(next?.edits[shotId])) continue;
              for (const downstream of affectedNodes(plan!, edge.to)) affected.add(downstream);
            }
            return { ...previous, previsSessions: sessions,
              results: markResults(previous.results, affected) };
          });
        }} />
      {referenceLibrary}
      {webSearchDialog}
      {canvasPicker && <Modal open onOpenChange={open => { if (!open) setCanvasPicker(undefined); }}
        title="从画布选择参考图" className="series-library-dialog">
        <div className="series-library-body">
          {canvasPicker.error && <p className="form-error" role="alert">{canvasPicker.error}</p>}
          {canvasReferences.length ? <ul className="series-library-grid">
            {canvasReferences.map(({ item, image }) => <li className="series-library-card" key={item.id}>
              <div className="series-library-image"><img src={image} alt="" loading="lazy" /></div>
              <div className="series-library-card-details">
                <Button type="button" onClick={() => chooseCanvasImage(item.id)}>{item.title}</Button>
              </div>
            </li>)}
          </ul> : <p className="series-library-empty">当前画布还没有可选的图片产物。</p>}
        </div>
      </Modal>}
      {runDialog}
    </>;
  }

  const modelChoices = choicesFor(node?.artifact ?? "");
  const activeTool = nodeTool?.id === selected ? nodeTool?.tool : undefined;
  const downloadUrl = item?.media?.video || item?.media?.image || item?.workflowAudio;
  const isCharacterReference = node?.artifact === "character.anchor_set";
  const characterDownloadUrl = isCharacterReference && result?.status === "ready" ? downloadUrl : undefined;
  const continuity = node?.artifact === "continuity.report" ? result?.value as { pairs?: ContinuityPair[]; aroundShotId?: string } : undefined;
  const characterReference = isCharacterReference && (!edit.seriesAssetId || edit.seriesRevision !== undefined)
    ? result?.value as CharacterReference | undefined : undefined;
  const registerableCharacter = series && result?.status === "ready" && characterReference?.image && characterReference.sheet?.name
    ? characterReference : undefined;
  const referencePrompt = referenceVisionProducts[node?.artifact ?? ""]
    ? (result?.value as { referencePrompt?: ReferencePromptDetails } | undefined)?.referencePrompt : undefined;
  const referencePromptTitle = referencePrompt && `提示词优化 · ${referencePrompt.mode === "text" ? "文字" : "图文"} · ${
    modelChoices.visionModel.find(choice => choice.id === referencePrompt.model)?.title ?? referencePrompt.model}`;
  const referencePromptText = referencePrompt && <>
    {referencePrompt.fallbackReason && <small>{referencePrompt.fallbackReason}，已按文字优化。</small>}
    <p style={{ whiteSpace: "pre-wrap" }}>
      {referencePrompt.optimizedPrompt || referencePrompt.details || "没有可补充的细节，已按原提示词出图。"}
    </p>
  </>;
  const visualReview = (result?.value as { visualReview?: VisualReview } | undefined)?.visualReview;
  const referenceLayouts = node?.artifact === "previs.layouts" ? previsLayouts(result).filter(layout => layout.referenceLayout) : [];
  const sceneReference = node?.artifact === "scene.image" ? result?.value as { primaryImage?: string; topView?: string } | undefined : undefined;
  const frameCharacters = node?.artifact === "shot.image" ? (result?.value as {
    seriesCharacters?: { assetId: string; name: string; label: string }[];
  })?.seriesCharacters : undefined;
  const resultPreview = item && result?.status === "ready" && <div className="engine-result">
    {continuity?.pairs?.length ? <ol className="workflow-result-rows engine-continuity-pairs">
      {continuity.pairs.map(pair => <li key={pair.shotIds.join("/")}>
        <div className="workflow-result-row-heading">
          <strong>第 {pair.shotNumbers[0]} → {pair.shotNumbers[1]} 镜</strong><span>{checkLabels[pair.status]}</span>
        </div>
        <p>{pair.reason}</p>
        {!!pair.evidence.length && <div className="engine-continuity-evidence">
          {pair.evidence.map(sample => <figure key={sample.label}>
            <a href={sample.image} target="_blank" rel="noreferrer"><img src={sample.image} alt={sample.label} loading="lazy" /></a>
            <figcaption>{sample.label} · {sample.seconds} 秒</figcaption>
          </figure>)}
        </div>}
        {pair.issues.map(issue => <div key={issue.shotId + issue.expected.propId + issue.kind} className="engine-continuity-issue">
          <p>第 {issue.shotNumber} 镜 · {issueLabels[issue.kind]}。预期 {issue.expected.character}{handNames[issue.expected.hand]}持{issue.expected.prop}，{issue.kind === "plan" ? "分镜写为" : "画面显示"} {issue.actual.character}{handNames[issue.actual.hand]}持{issue.actual.prop}。</p>
          {(issue.canApply || issue.targetNodeId) && node && <Button type="button" variant="ghost" disabled={structureBusy}
            onClick={() => repairContinuity(node.id, issue)}>{issue.canApply ? "修正开场持物并重跑" : "前往返工节点"}</Button>}
        </div>)}
      </li>)}
    </ol> : editableScript === undefined && <WorkflowProductPreview item={item} result={result} mediaOnCanvas />}
    {downloadUrl && !isCharacterReference && <a className="engine-result-download" href={downloadUrl} download><Download size={13} />下载产物</a>}
    {sceneReference?.topView && <div className="engine-reference-uploads">
      {sceneReference.primaryImage && <a className="engine-result-download" href={sceneReference.primaryImage} download><Download size={13} />原图 A</a>}
      <a className="engine-result-download" href={sceneReference.topView} download><Download size={13} />俯视图 B</a>
    </div>}
    {!!frameCharacters?.length && <small>系列定妆 · {frameCharacters.map(actor => `${actor.name}（${actor.label}）`).join("、")}</small>}
    {referencePrompt && (isCharacterReference ? <div className="engine-reference-prompt">
      <strong>{referencePromptTitle}</strong>{referencePromptText}
    </div> : <details>
      <summary>{referencePromptTitle}</summary>{referencePromptText}
    </details>)}
    {(!!referencePrompt?.evidence?.length || !!referencePrompt?.optimizedPrompt) && <details>
      <summary>视觉证据</summary>
      <p style={{ whiteSpace: "pre-wrap" }}>{referencePrompt.details}</p>
      {!!referencePrompt.evidence?.length && <ul>{referencePrompt.evidence.map(row => <li key={row.image}>图片 {row.image} · {row.details}</li>)}</ul>}
    </details>}
    {!referencePrompt && (() => {
      const variants = (result.value as { creativeVariants?: string[] } | undefined)?.creativeVariants;
      return !!variants?.length && <details><summary>创意提示词变体</summary>
        <ol>{variants.map((variant, index) => <li key={index}>{variant}</li>)}</ol>
      </details>;
    })()}
    {visualReview && <details open={visualReview.verdict !== "pass"}>
      <summary>VLM · {visualReviewLabels[visualReview.verdict]} · {modelChoices.visionModel.find(model => model.id === visualReview.model)?.title ?? visualReview.model}</summary>
      {visualReview.error && <p>{visualReview.error}</p>}
      {!!visualReview.samples?.length && <small>核对样本 · {visualReview.samples.join("、")}</small>}
      {!!visualReview.findings.length && <ul>
        {visualReview.findings.map(({ sample, problem, suggestion }, index) =>
          <li key={index}><strong>{sample}</strong> · {problem}{suggestion ? "。修改建议：" + suggestion : ""}</li>)}
      </ul>}
      {visualReview.samplingIssues?.map(issue => <p key={issue}>{issue}</p>)}
    </details>}
    {!!referenceLayouts.length && <small>VLM 已从参考图提取近似布局 · {referenceLayouts.length} 镜</small>}
    {result.evidence && <small title={result.evidence.implementations?.join(" → ") || result.evidence.provider}>
      {result.evidence.model}{result.cacheHit ? " · 已复用" : ""}
    </small>}
  </div>;

  const productSelect = <ProductMenu options={availableProducts} value={node?.artifact} onChange={chooseProduct}
    disabled={structureBusy || !availableProducts.some(product => !product.unavailable && product.id !== node?.artifact)} />;
  const productPicker = pendingEngine && selected && activeTool && <section key={selected}
    className="engine-inspector engine-inspector--product-only nodrag nopan nowheel" aria-label="选择引擎产物"
    onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
    {productSelect}
    {preview.error && <p className="form-error" role="alert">{preview.error.message}</p>}
  </section>;
  const inspectorPanel = node && item && activeTool && <section key={node.id}
      className="engine-inspector nodrag nopan nowheel" aria-label="引擎节点详情"
      onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
      <div className="engine-panel-tabs" role="group" aria-label="节点设置">
        {([{ key: "prompt", title: "输入", icon: TextCursorInput, available: hasNodeInput(node, plan) },
        { key: "parameters", title: "模型参数", icon: SlidersHorizontal,
          available: !!(modelFields.length || fixedModel || parameters.length || resultPreview || result?.error) }] as const)
          .map(({ key, title, icon: Icon, available }) => <button type="button" key={key} disabled={!available}
            aria-pressed={activeTool === key} onClick={() => setNodeTool({ id: node.id, tool: key })}><Icon size={16} />{title}</button>)}
        <button type="button" className="engine-collapse-panel" aria-label="收起节点设置" onClick={() => setNodeTool(undefined)}><ChevronUp size={16} /></button>
      </div>
      <div className="engine-panel-body">
      <div className="engine-inspector-fields">
        {(result?.lastAttempt || result?.error) && <p className="form-error" role="alert">{result.lastAttempt || result.error}</p>}
        {(registerableCharacter || characterDownloadUrl) &&
          <div className="engine-reference-controls">
            <div className="engine-reference-uploads">
              {registerableCharacter && <Button type="button" disabled={selectedBusy} onClick={() => saveCharacter.mutate({
                nodeId: node.id, reference: registerableCharacter,
              })}><UsersRound size={14} />{registerableCharacter.sourceAssetId ? "另存为新造型" : "登记为角色定妆"}</Button>}
              {characterDownloadUrl && <Button asChild variant="ghost">
                <a href={characterDownloadUrl} download><Download size={14} />下载产物</a>
              </Button>}
              {registerableCharacter?.sourceAssetId && <Button type="button" variant="ghost" disabled={selectedBusy}
                onClick={() => saveCharacter.mutate({
                  nodeId: node.id, reference: registerableCharacter, continueEditing: true,
                })}>另存并继续改</Button>}
            </div>
            {registerableCharacter && saveCharacter.variables?.reference.image === registerableCharacter.image && (saveCharacter.isSuccess
              ? <small role="status">已入库 · {saveCharacter.data.asset.label}</small>
              : saveCharacter.error && <p className="form-error" role="alert">{saveCharacter.error.message}</p>)}
          </div>}
        {activeTool === "prompt" && editableScript !== undefined && <label className="engine-field">剧本
          <textarea rows={3} maxLength={12000} disabled={selectedBusy}
            value={scriptEdit ?? editableScript} onChange={event => setScriptEdit(event.target.value)} />
        </label>}
        {activeTool === "prompt" && inputPanel(node, editableScript === undefined)}
        {activeTool === "prompt" && node.engine === "image" && <div className="engine-section">
          <span className="engine-section-title">视觉圣经</span>
          <div className="engine-visual-selects">
            <label className="engine-field">画风
              <select value={edit.stylePreset ?? (node.params as Record<string, string | undefined>)?.stylePreset ?? ""} disabled={selectedBusy}
                onChange={event => setControl("stylePreset", event.target.value)}>
                <option value="">跟随项目</option>
                {visualStyleOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </label>
            <label className="engine-field">灯光
              <select value={edit.lighting ?? (node.params as Record<string, string | undefined>)?.lighting ?? ""} disabled={selectedBusy}
                onChange={event => setControl("lighting", event.target.value)}>
                <option value="">跟随项目</option>
                {visualLightingOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </label>
            <label className="engine-field">色彩
              <select value={edit.colorPreset ?? (node.params as Record<string, string | undefined>)?.colorPreset ?? ""} disabled={selectedBusy}
                onChange={event => setControl("colorPreset", event.target.value)}>
                <option value="">跟随项目</option>
                {visualColorOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </label>
          </div>
        </div>}
        {activeTool === "prompt" && splitShots && splitShots.length > 1 && splitShots.length <= maxShot &&
          <Button type="button" variant="ghost" disabled={structureBusy} onClick={() => splitPrevis(node, splitShots)}>
            拆分为逐镜白模
          </Button>}
        {activeTool === "prompt" && canPrompt && <details>
          <summary>{node.engine === "image" ? "附加画风" : "模型专用指令"}</summary>
          <textarea className="engine-prompt" aria-label="附加提示词" placeholder="输入额外的生成要求…"
          rows={3} maxLength={5000} disabled={selectedBusy} value={edit.prompt ?? node.params.prompt ?? ""}
          onChange={event => setControl("prompt", event.target.value)} />
        </details>}
        {activeTool === "parameters" && <div className="engine-section">
          <span className="engine-section-title">模型</span>
          <div className="engine-model-settings">
            {node.artifact === "shot.video" && modelFields.includes("imageService") && !edit.videoModel?.startsWith(registryVideoPrefix) &&
              renderModelPicker(node, edit, "imageService")}
            {renderModelTuning(node, edit, modelFields)}
          </div>
        </div>}
        {activeTool === "parameters" && !!parameters.length && <div className="engine-section">
          <span className="engine-section-title">参数</span>
          <div className="engine-parameter-fields">
          {pairedImageSize && <div className="engine-image-numbers">
            <div className="engine-image-number" role="group" aria-label="宽 × 高（像素）">
              <span>宽 × 高（px）</span>
              <div className="engine-image-dimensions">
                {numberInput("width")}<span aria-hidden="true">×</span>{numberInput("height")}
              </div>
            </div>
            {(["steps", "seed"] as const).filter(key => parameters.includes(key)).map(key =>
              <label className="engine-image-number" key={key}>{numberControls[key][0]}{numberInput(key)}</label>)}
          </div>}
          {parameters.map(field => {
            if (pairedImageSize && ["width", "height", "steps", "seed"].includes(field)) return null;
            if (field === "videoResolution") return <label key={field} className="engine-field engine-field--wide">输出视频分辨率
              <select value={outputResolution(edit.videoResolution)} disabled={selectedBusy}
                onChange={event => setControl("videoResolution", event.target.value)}>
                {Object.keys(catalog.videoOutputResolutions).map(tier => <option key={tier} value={tier}>{tier}</option>)}
              </select>
            </label>;
            if (field in numberControls) {
              const key = field as keyof typeof numberControls;
              return <label key={field} className="engine-field">{numberControls[key][0]}{numberInput(key)}</label>;
            }
            const key = field as keyof typeof textControls;
            return <label key={field} className={key === "negativePrompt"
              ? "engine-field engine-field--wide engine-negative-prompt" : "engine-field engine-field--wide"}>{textControls[key]}
                <textarea rows={1} placeholder={key === "negativePrompt" ? "输入不希望出现的内容" : undefined}
                maxLength={key === "negativePrompt" || key === "instruction" ? 5000 : 100} value={edit[key] ?? ""} disabled={selectedBusy}
                onChange={event => setControl(key, event.target.value || undefined)} />
            </label>;
          })}
          </div>
        </div>}
        {activeTool === "parameters" && resultPreview && (parameters.length > 0 && !isCharacterReference && node.artifact !== "continuity.report"
          ? <details><summary>产物信息</summary>{resultPreview}</details> : resultPreview)}
      </div>
      {activeTool === "prompt" && editableScript !== undefined && scriptEdit !== undefined && draft.request &&
        <Button type="button" variant="primary" className="engine-save-script"
          disabled={selectedBusy} onClick={() => {
            if (draft.request) preview.mutate({ request: { ...draft.request, script: scriptEdit,
              shotLayoutBasis: draft.request.shotLayoutBasis ?? plan?.storyboardBasis }, select: node.id });
          }}>保存剧本</Button>}
      </div>
      <div className="engine-input-footer">
        {productSelect}
        {renderModelPickers(node, edit, modelFields, fixedModel)}
      </div>
    </section>;

  return <>
    {directorTools}
    <header className="workspace-header">
      <div className="workspace-drag-fill" onPointerDown={startWindowDrag} aria-hidden="true" />
      {canvasHeading}
    </header>
    {!!plan?.nodes.length && <NavigationAction>
      <button type="button" role="switch" aria-checked={autoRun}
        className={autoRun ? "engine-autorun-toggle is-active" : "engine-autorun-toggle"}
        title="开启后运行节点、扩展画布及非高风险编排将跳过确认弹窗直接执行"
        onClick={() => toggleAutoRun(!autoRun)}>
        {autoRun ? "免确认 · 开" : "免确认"}
      </button>
      <Button type="button" variant="primary" className="app-nav-primary"
        title={plan.awaitingStoryboard ? "生成镜头表" : "运行计划"} disabled={structureBusy}
        onClick={() => confirm(plan.awaitingStoryboard ? plan.nodes.find(entry => entry.artifact === "shot.list")?.id : undefined)}>
        <Play size={14} aria-hidden="true" />{running ? "运行中" : "运行"}
      </Button>
    </NavigationAction>}
    <ProductionCanvas key={board.id} board={board} selected={selected}
      selectedDetail={productPicker || inspectorPanel}
      onRenameArtifact={(nodeId, type, name) => setDraft(previous => {
        if (!type || !previous.plan?.nodes.some(node => node.id === nodeId && node.artifact === type)) return previous;
        return { ...previous, artifactNames: { ...previous.artifactNames,
          [nodeId]: { ...previous.artifactNames?.[nodeId], [type]: name } } };
      }, true)}
      history={history} historyDisabled={structureBusy}
      runningNodeIds={runningNodeIds}
      engineActions={id => {
        const entry = nodesById.get(id);
        const nodeBusy = exclusiveRunning || start.isPending || preview.isPending || upload.isPending || saveCharacter.isPending || needsPlanRefresh ||
          occupiedNodes.has(id) || hasNodeRuns && plan?.shotMode === "storyboard" && entry?.artifact === "shot.list";
        return {
          onDelete: structureBusy ? undefined : () => { preview.reset(); setDeleteTarget(id); },
          onRun: !entry || nodeBusy || (id === selected && scriptEdit !== undefined) ? undefined : () => confirm(id, false, true),
          onViewDocument: entry && (() => setDocumentId(id)),
          onOpenTimeline: entry?.artifact === "episode.master" ? () => {
            start.reset();
            openWorkspaceLocation(withOpenDirector(workspaceEditingHref(canvasHref, id)));
          } : undefined,
          previsHref: entry?.artifact === "previs.layouts"
            ? workspacePrevisHref(canvasHref, id, previsRenderedMedia(draft.previsSessions?.[id])?.shotId) : undefined,
        };
      }}
      onSelect={id => {
        const reference = showrunner?.open && directorNodes.find(node => node.id === id);
        if (reference) {
          if (directorPick) {
            setDirectorPick(undefined);
            directorPick(reference);
            setSelected(reference.id);
            return;
          }
          if (directorMention.current?.pickNode(reference)) {
            setSelected(reference.id);
            return;
          }
        }
        if (canvasPicker && id) {
          chooseCanvasImage(id);
          return;
        }
        setCanvasPicker(undefined);
        setSelected(id);
        if (id !== selected) setScriptEdit(undefined);
        const entry = id ? nodesById.get(id) : undefined;
        setNodeTool(current => entry
          ? current?.id === entry.id ? current : { id: entry.id, tool: hasNodeInput(entry, plan) ? "prompt" : "parameters" }
          : id && draft.pendingEngines?.[id] ? { id, tool: "prompt" } : undefined);
      }}
      getFitPadding={fitPadding} connectionError={connectionError}
      onConnectCards={connectNodes} onRemoveLinks={removeEngineLinks} readOnly allowLinkRemoval={!structureBusy}
      allowConnections={!running && !preview.isPending}
      onCreateAt={(position, anchor) => openAdd(position, anchor)}
      onMoveNode={(id, position) => updatePendingEngine(id, { position })}
      createdNodeId={createdNodeId}
      fitRevision={storyboardNotice ? plan?.hash : undefined}
      focusRequest={directorFocus} pickingReference={(!!directorPick || directorMentionActive) && !!showrunner?.open}
      onAddDownstream={(id, position, anchor) => openAdd(position, anchor, id)}
      emptyHint="双击空白处新建引擎节点" />
    {!!plan?.nodes.length && ((continuityFollowup && nodesById.has(continuityFollowup.report)) || running && controlRunId) && <div className="engine-actions studio-glass" role="group" aria-label="计划工具">
      {continuityFollowup && nodesById.has(continuityFollowup.report) && <Button type="button"
        disabled={structureBusy} onClick={recheckContinuity}>复核第 {continuityFollowup.number} 镜衔接</Button>}
      {running && controlRunId && <div className="engine-run-controls"
        aria-label={selectedRun ? `${nodesById.get(selectedRun.nodeId)?.title ?? "节点"}的运行控制` : "计划运行控制"}>
        {hasNodeRuns && selectedRun && <small>{nodesById.get(selectedRun.nodeId)?.title}</small>}
        <Button type="button" onClick={() => controls.mutate({ runId: controlRunId, action: paused ? "resume" : "pause" })}
          disabled={controls.isPending || controlState === "cancelled"}>
          {paused ? "继续" : "暂停"}
        </Button>
        <Button type="button" onClick={() => controls.mutate({ runId: controlRunId, action: "cancel" })}
          disabled={controls.isPending || controlState === "cancelled"}>
          {controlState === "cancelled" ? "正在停止…" : "停止"}
        </Button>
      </div>}
    </div>}
    <div className="engine-notices" aria-live="polite">
      {Object.entries(draft.interruptedRuns ?? {}).map(([runId, recovery]) => <div className="board-notice" key={runId}>
        <span>{recovery.scope.target ? plan?.nodes.find(entry => entry.id === recovery.scope.target)?.title || "节点任务" : "全图任务"}已中断。</span>
        <Button type="button" variant="ghost" disabled={running || !plan || needsPlanRefresh} onClick={() => {
          start.reset();
          setExecution({ ...recovery.scope, recoverFrom: runId });
          setRunConfirmOpen(true);
        }}>确认续跑</Button>
        <Button type="button" variant="ghost" onClick={() => setDraft(previous => {
          const interruptedRuns = { ...previous.interruptedRuns };
          delete interruptedRuns[runId];
          return { ...previous, interruptedRuns };
        })}>忽略</Button>
      </div>)}
      {(storageError || run.error || run.data?.error || controls.error || assetWarning || nodeRunError) && <p className="board-notice" role="alert">
        {storageError || run.error?.message || run.data?.error || controls.error?.message || nodeRunError || assetWarning}
      </p>}
      {!planning && !runConfirmOpen && !picker && !nodeToDelete && preview.error && <p className="board-notice" role="alert">{preview.error.message}</p>}
      {needsPlanRefresh && preview.error && draft.request && <Button type="button" onClick={() => refreshPlan({ request: draft.request!, refresh: true })}>重试更新画布</Button>}
      {storyboardNotice && <div className="board-notice" role="status">
        <span>{storyboardNotice}</span>
        {replanNotice && replanNotice.planHash === plan?.hash && !running && (
          <Button type="button" variant="ghost" onClick={() => {
            const target = replanNotice.target;
            setReplanNotice(undefined);
            confirm(target);
          }}>继续运行后续节点</Button>
        )}
      </div>}
      {showCreationBlock && (running || preview.isPending) && <p className="board-notice" role="status">
        {running ? "当前计划正在运行，结束后可新建节点。" : "画布正在更新，请稍后再试。"}
      </p>}
      {failed && !running && <Button type="button" onClick={() => {
        setSelected(failed.id); setNodeTool({ id: failed.id, tool: "parameters" }); setScriptEdit(undefined);
      }}>定位待处理节点</Button>}
    </div>
    {picker && <EnginePicker key={`${picker.anchor.x}:${picker.anchor.y}:${picker.from ?? ""}`} anchor={picker.anchor}
      source={upstream?.title} engines={pickerOptions}
      onClose={() => setPicker(undefined)} onCreate={engine => createPendingEngine(engine, { position: picker.position, from: upstream?.id })} />}
    {referenceLibrary}
    {webSearchDialog}
    {documentItem && <WorkflowTextEditor key={documentItem.id} item={documentItem} result={documentResult}
      onClose={() => setDocumentId(undefined)} disabled={isNodeBusy(documentItem.id)}
        source={documentItem.engineId === "text" && !documentItem.media && plan && draft.request &&
          (documentResult?.status === "ready" || documentItem.document?.trim()) ? {
          plan: draft.request, confirmedHash: plan.hash, nodeId: documentItem.id, seriesKey: series?.key,
          revisionId: documentResult?.textRevision, base: documentResult?.value ?? documentItem.document,
          runIds: [...new Set([...(documentResult?.runId ? [documentResult.runId] : []), ...(draft.runHistory ?? [])])],
        } : undefined}
        onReset={draft.edits[documentItem.id]?.textRevision && documentItem.document === undefined
          ? () => updateEdit(documentItem.id, edit => ({ ...edit, textRevision: undefined })) : undefined}
        onSave={edited => { if (plan) saveText(documentItem.id, documentResult ?? {
          status: "ready", type: documentItem.artifactType,
        }, plan, edited); }} />}
    {nodeToDelete && <Modal open onOpenChange={open => {
      if (!open && !preview.isPending) { preview.reset(); setDeleteTarget(undefined); }
    }} title="删除节点" description={`删除「${nodeToDelete.title}」及其节点配置。相关连线会重新计算。`}>
      <div className="run-form">
        {preview.error && <p className="form-error" role="alert">{preview.error.message}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={preview.isPending}
            onClick={() => { preview.reset(); setDeleteTarget(undefined); }}>取消</Button>
          <Button type="button" variant="primary" disabled={structureBusy} onClick={deleteNode}>
            {preview.isPending ? "正在删除…" : "确认删除"}
          </Button>
        </div>
      </div>
    </Modal>}
    {runDialog}
  </>;
}
