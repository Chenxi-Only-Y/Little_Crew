export type RoleLlmSettings = { model?: string; prompt?: string; temperature?: number; timeout?: number; retries?: number };
export type CanvasModelChoice = { id: string; title: string; provider?: string; menuTitle?: string; configured?: boolean; videoModes?: string[]; nativeAudio?: boolean;
  inputModes?: string[]; maxImages?: number; layoutReferences?: number; width?: number; height?: number;
  layoutTrial?: { study: string; strength: number; reviewer: string; seed: string; results: {
    references: number; samples: number; single: number; solo: number; identity: number; place: number; framing: number; action: number;
  }[] };
  directorDefaults?: string[] };
export type ImageServiceChoice = CanvasModelChoice & { id: `http-image:${string}` | `comfyui:${string}` };
export type CanvasImageChoice = CanvasModelChoice & { roles?: string[]; sceneReferenceEdits?: boolean; multipartReferenceEdits?: boolean };
export type CanvasMediaModels = Partial<Record<"videoModel" | "voiceModel" | "musicModel", CanvasModelChoice[]>>;
export const modelCatalogRevisionKey = "lc-model-catalog-revision";
export type CanvasVisionModels = Partial<Record<"referencePrompt" | "sceneReferencePrompt" | "propReferencePrompt" | "review" | "verdict" | "previs" | "editor", CanvasModelChoice[]>>;

export type RunState = "pending" | "running" | "succeeded" | "failed" | "unknown" | "interrupted";

export interface Run {
  runId: string;
  kind?: string;
  state: RunState;
  stage?: string;
  error?: string;
  paused?: boolean;
  pauseRequested?: boolean;
  result?: { title?: string; episodeId?: string; rendered?: number; reason?: string };
}

export interface PipelineGraph {
  nodes: Array<{ id: string; title: string; type: string; department: string; active: boolean;
    status: string; evidence?: string[] }>;
  edges: Array<{ from: string; to: string; artifact: string }>;
}

export interface ConceptReport {
  scenes: Record<string, { heading?: string; status: string; reason?: string }>;
}

export interface BudgetReport {
  enabled?: boolean;
  limitCny?: number | null;
  remainingCny?: number | null;
  spentCny?: number;
  tier3Used?: number;
  tier3SeriesMax?: number | null;
}

export type PlanToggle = "cover" | "visionReview" | "voice" | "lipsync" | "charSheets" | "sceneConcepts";

export type PlanNode = {
  id: string;
  kind: "crew" | "channel" | "source" | "artifact";
  roleId?: string;
  artifactType?: string;
  title: string;
  label: string;
  stage: string;
  status: "planned" | "skipped";
  requiredInputs?: string[];
  optionalInputs?: string[];
  position: { x: number; y: number };
  toggle?: string | null;
};

export type PlanEdge = { from: string; to: string; label?: string; editable?: boolean; optional?: boolean };

export type PlanRun = {
  profile?: string;
  crewAdd?: string[];
  crewRemove?: string[];
  commercial?: boolean;
  options?: Record<string, boolean>;
  active?: string[];
};

export type Plan = {
  kind: "canvas.plan";
  episodeId: string;
  hash: string;
  nodes: PlanNode[];
  edges: PlanEdge[];
  sections: Array<{ title: string; itemIds: string[] }>;
  skips: { stages: string[]; roles: string[] };
  options?: Record<string, unknown>;
  params?: ParamValues;
  paramsApplied?: ParamValues;
  ok?: boolean;
  errors?: string[];
  warnings?: string[];
  toggles?: Record<string, string>;
  run?: PlanRun;
};

export type ParamFieldControl = "text" | "number" | "switch" | "select";

export type ParamField = {
  label: string;
  control: ParamFieldControl;
  default?: unknown;
  min?: number;
  max?: number;
  step?: number;
  advanced?: boolean;
  help?: string;
  runtime?: { kind: string; key: string };
};

export type ParamsGroup = {
  title: string;
  scope: "project" | "role";
  subtitle?: string;
  fields: Record<string, ParamField>;
};

export type ParamsSchema = {
  kind: "role.params";
  version: number;
  groups: Record<string, ParamsGroup>;
  roles: Record<string, { group: string }>;
  presets?: Record<string, { title: string; params: ParamValues }>;
};

export type ParamValues = Record<string, unknown>;

// ---- A/B 对比（2026-11-24）：先比计划，再并排跑两版 ----------------------

export type CompareSideKey = "a" | "b";

export type CompareRequest = {
  script: string;
  episodeId: string;
  planOnly?: boolean;
  paramsA?: ParamValues;
  paramsB?: ParamValues;
  out?: string;
};

export type PlanDiffSide = {
  episodeId?: string;
  hash?: string;
  nodes: number;
  edges: number;
  roles: number;
  skippedStages: string[];
  skippedRoles: string[];
};

export type PlanDiff = {
  identical: boolean;
  a: PlanDiffSide;
  b: PlanDiffSide;
  nodes: { a: number; b: number; delta: number };
  edges: { a: number; b: number; delta: number };
  artifacts: { onlyA: string[]; onlyB: string[] };
  roles: { onlyA: string[]; onlyB: string[] };
  skipped: { onlyA: string[]; onlyB: string[] };
  params: Record<string, { a: unknown; b: unknown }>;
};

export type ComparePlanResponse = {
  kind: "compare.plan";
  groupId: string;
  plans: { a: Plan; b: Plan };
  params: { a: ParamValues; b: ParamValues };
  planDiff: PlanDiff;
};

export type CompareStartResponse = {
  kind: "compare.group";
  groupId: string;
  runs: { a: string; b: string };
  params: { a: ParamValues; b: ParamValues };
  planDiff: PlanDiff;
};

export type CompareSide = {
  runId: string;
  state: string;
  stage?: string;
  error?: string;
  result?: {
    ok?: boolean;
    coverage?: number;
    totalSeconds?: number;
    wallSeconds?: number;
    rendered?: number;
    plannedShots?: number;
    cacheHits?: number;
  };
  artifacts: string[];
};

export type CompareGroup = {
  kind: "compare.group";
  groupId: string;
  createdAt: number;
  episodeId: string;
  params: { a: ParamValues; b: ParamValues };
  planDiff: PlanDiff;
  baseDir: string;
  runs: { a: string; b: string };
  chosen: "" | CompareSideKey;
  sides: { a?: CompareSide; b?: CompareSide };
};

export type PlanRequest = Partial<Record<PlanToggle, boolean>> & {
  script?: string;
  episodeId?: string;
  crewProfile?: string;
  crewAdd?: string[];
  crewRemove?: string[];
  params?: ParamValues;
};

export type PlanResponse = { plan: Plan; warnings: string[] };

export type NewEpisode = {
  episodeId: string;
  script: string;
  out: string;
  video: boolean;
  crewAdd: string[];
  crewLlm?: Record<string, RoleLlmSettings>;
  seriesKey?: string;
  plan?: Plan;
  params?: ParamValues;
};

export type RunGraphNode = {
  id: string;
  type: "position" | "channel";
  title: string;
  agent?: string;
  department?: string;
  stage?: string;
  execution?: string;
  active?: boolean;
  status: "done" | "pending" | "skipped";
  capabilities?: string[];
  produces?: string[];
  requires?: string[];
  evidence?: string[];
};

export type RunGraph = {
  kind?: string;
  episodeId?: string;
  crew?: { preset?: string; hash?: string; commercial?: boolean; active?: string[]; skipped?: string[]; autoAdded?: string[] };
  nodes: RunGraphNode[];
  edges: Array<{ from: string; to: string; artifact: string }>;
  sources?: Array<{ id: string; title: string; artifact: string }>;
  summary: { positions: number; active: number; done: number; pending: number; skipped: number; edges: number; plugins?: number | string[] };
  costs?: unknown;
};

// The backend also reports pause/state alongside the graph; both are optional
// so a graph response that only carries `graph` still works.
export type RunGraphResponse = {
  graph: RunGraph;
  view?: string;
  shots?: Array<{ id: string; title: string }>;
  paused?: boolean;
  pauseRequested?: boolean;
  state?: string;
  stage?: string;
};

export type ReworkRequest = { artifacts?: string[]; roles?: string[]; shots?: string[]; note?: string };

export type ReworkResult = {
  ok: true;
  runId: string;
  previousRunId: string;
  from: string;
  artifacts: string[];
  roles: string[];
  shots?: string[];
  note: string;
  /** 2026-11-24：有检查点时按阶段续跑（只重跑受影响段） */
  resumed?: boolean;
  checkpointStage?: string;
  reusedStages?: string[];
  recomputeStages?: string[];
};

export type WorkflowParams = Record<string, string | number | undefined>;
export type PrevisSubject = { who: string; x: number; z: number; height_cm: number; elevation_m?: number; rotation_deg?: number };
export type PrevisCamera = {
  shot_size: string; camera_movement: string; lens_mm: number;
  azimuth_deg: number; angle_deg: number; duration_sec: number;
};
export type PrevisPlacement = { azimuth_deg: number; distance: number };
export type PrevisProp = {
  label: string; x: number; z: number; w: number; d: number; h: number;
  elevation_m?: number; rotation_deg?: number;
};
export type PrevisEdit = {
  shot?: Partial<PrevisCamera>; subjects?: PrevisSubject[]; set?: PrevisProp[];
  placement?: PrevisPlacement; referenceImage?: string;
};
export type PrevisLayout = {
  referenceLayout?: { model: string; summary: string; objectCount: number };
  sceneBinding?: { id: string; occurrenceId: string; location: string; version: number; time: string; weather: string };
  sharedObjectCount?: number;
  shotId: string; shot: PrevisCamera; subjects: PrevisSubject[]; reason?: string;
  referenceImage?: string;
  set?: PrevisProp[];
  placement?: PrevisPlacement;
  motion?: { tracks: { who: string; heading?: number; color?: [number, number, number] }[]; aimHeight?: number };
};
export type PrevisMedia = { shotId: string; image: string; video: string; frames: number; warnings: string[] };
export type NodeWorkflowRequest = {
  nodes: Array<{ id: string; output: string; role?: string; text?: string; scene?: number; frame?: string; seconds?: number;
    fps?: number; params?: WorkflowParams; previsEdits?: Record<string, PrevisEdit>; textRevision?: string }>;
  edges: Array<{ from: string; to: string }>;
};

type HandoffSource = {
  shotHashes?: Record<string,string>;
  nodeId: string; artifact: string; name: string; status: string; version?: string; contentHash?: string;
  assets?: { seriesAssetId?: string; seriesReferenceIds?: string[];
    sceneBinding?: { id?: string; location?: string; version?: number; time?: string; weather?: string } };
};
type CutObservation = { hand?: string; support?: string };
export type NodeHandoff = HandoffSource & {
  storyWarning?: string;
  story?: { input?: string; documents?: {source:string;location:string}[]; fields: string[]; style?: string; voices: string[] };
  motion?: { observedEnd?: Record<string, CutObservation> };
  coordination?: Array<{ code: string; nodeId: string; reviewer: string; name: string; role: string;
    sceneId?: string; shotId?: string; reason: string; action: string; needsDecision: boolean }>;
  selfCheck?: { status: "checked" | "attention" | "blocked"; detail: string };
  productionFit?: { facts: string[]; advice: string[];
    recommendation?: { kind: "verify" | "preserve" | "coordinate" | "adjust"; basis: string; action: string } };
  runId: string; shotId?: string; inputs: HandoffSource[];
  mode: "execute" | "reuse" | "revision" | "upload";
  decision: "produced" | "needs_revision" | "verify_review" | "waiting_input" | "check_node";
  job?: { taskId?: string; workflow?: string; model?: string; requestHash?: string; output?: string };
  reviews: { kind: string; model?: string; verdict: string; fingerprint: string }[];
};
export type ShotExecutionPlan = {
  cut?: { previousId: string; inherited: string[]; conflicts: string[]; tailCompatible: boolean;
    expected?: Record<string, CutObservation>; openingState?: string };
  shotId: string; purpose?: string; cutReason?: string; fromShotId?: string;
  framing?: string; axis?: string; opening?: string[]; ending?: string[];
  accent?: { kind: string; startSec: number; endSec: number; action: string };
  soundLeadSec?: number; choices?: string[]; warnings?: string[];
};

export type VideoGuidance = {
  route: "note" | "inspect" | "retake" | "storyboard" | "reference" | "audio" | "compare" | "edit";
  index?: number; label: string; startSec?: number; endSec?: number; action: string; instruction?: string;
};
export type NodeWorkflowResult = {
  nodes: Record<string, { status: "ready" | "failed" | "blocked" | "awaiting_confirmation"; type?: string; value?: unknown; error?: string; contentHash?: string; handoff?: NodeHandoff; executionPlans?: ShotExecutionPlan[]; shotHashes?: Record<string,string>; tailFrame?: string; videoGuidance?: VideoGuidance[] }>;
};

export type AssetSource = { seriesKey: string; episode: string };

export const runNodeWorkflow = (workflow: NodeWorkflowRequest, target?: string, downstream?: boolean,
  source?: { boardId: string; episode: string; seriesKey?: string }) => readJson<NodeWorkflowResult>("/v1/workflow", {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...workflow, ...source, target, downstream }),
});

export function sharedSceneGeometry(source: AssetSource, binding: NonNullable<PrevisLayout["sceneBinding"]>, layout?: PrevisLayout) {
  return readJson<{ geometry: { set: PrevisProp[]; placement: PrevisPlacement } | null }>("/v1/previs/scene-geometry", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Previs": "1" },
    body: JSON.stringify({ ...source, binding, layout }),
  });
}

export function renderPrevisPreview(layout: PrevisLayout, source?: AssetSource) {
  return readJson<PrevisMedia>("/v1/previs/preview", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Previs": "1" },
    body: JSON.stringify({ layout, ...source }),
  });
}

export function createPrevisProject(layouts: PrevisLayout[], source?: AssetSource) {
  return readJson<{ path: string; opened: boolean }>("/v1/previs/project", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Previs": "1" },
    body: JSON.stringify({ layouts, ...source }),
  });
}

export const mediaImportMB = { image: 32, video: 256, audio: 96 } as const;
const mediaLabels = { image: "图片", video: "视频", audio: "音频" } as const;

export function mediaSizeError(file: Pick<File, "size">, kind: keyof typeof mediaImportMB) {
  if (!file.size) return `${mediaLabels[kind]}为空，请重新选择文件`;
  const size = file.size / 1024 ** 2;
  const limit = mediaImportMB[kind];
  return size > limit ? `${mediaLabels[kind]}为 ${Math.ceil(size * 10) / 10} MB，单个文件最多支持 ${limit} MB` : "";
}

function uploadMedia<T>(file: File, kind: keyof typeof mediaImportMB, options?: { timeline: true } | { motionReference: MotionReference }) {
  const error = mediaSizeError(file, kind);
  if (error) throw new Error(error);
  const headers: Record<string, string> = { "Content-Type": "application/octet-stream" };
  if (options) headers["X-Little-Crew-Upload"] = JSON.stringify(options);
  const endpoint = { image: "frames", video: "videos", audio: "audio" }[kind];
  return readJson<T>(`/v1/workflow-${endpoint}`, { method: "POST", headers, body: file });
}

export async function uploadWorkflowFrame(file: File) {
  return uploadMedia<{ frame: string }>(file, "image");
}

export type WebReferenceResult = { title: string; url: string; image: string; description: string };
export type WebReferenceKind = "web" | "image";

export function searchWebReferences(query: string, kind: WebReferenceKind, signal?: AbortSignal) {
  return readJson<{ provider: "brave" | "wikimedia"; results: WebReferenceResult[] }>("/v1/reference-search", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query, kind }), signal,
  });
}

export function importWebReference(image: string) {
  return readJson<{ frame: string }>("/v1/reference-search/image", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ image }),
  });
}

export type ReferencePromptDetails = {
  model: string; details: string; mode?: "vision" | "text"; optimizedPrompt?: string; fallbackReason?: string;
  evidence?: Array<{ image: number; details: string }>;
};

export type CharacterReference = {
  image: string;
  sourceAssetId?: string;
  referencePrompt?: ReferencePromptDetails;
  sheet: { name: string; characterId?: string; aliases?: string[]; appearance?: Record<string, string>; promptFragment?: string };
};
export type SeriesCharacter = CharacterReference & {
  id: string; episode: string; label: string; version: number; preferred: boolean; favorite?: boolean;
};

export function listSeriesCharacters(seriesKey: string, includeRemoved = false) {
  return readJson<{ assets: SeriesCharacter[] }>("/v1/series-characters/" + encodeURIComponent(seriesKey) + (includeRemoved ? "/references" : ""));
}

export type AssetKind = "image" | "video" | "audio" | "document";
export type SeriesProfile = {
  id: string; kind: "voice" | "style"; name: string; revision: number;
  values: { voice?: string; voiceModel?: string; instruction?: string; seed?: number;
    stylePreset?: string; lighting?: string; colorPreset?: string };
};
export function saveSeriesProfile(seriesKey: string, saveProfile: Omit<SeriesProfile, "id" | "revision">) {
  return readJson<{ profile: SeriesProfile }>("/v1/series-assets", { method: "POST",
    headers: { "Content-Type": "application/json", "X-Little-Crew-Assets": "1" },
    body: JSON.stringify({ seriesKey, saveProfile }) });
}
export type SeriesAsset = {
  clip?: { start: number; end: number; seconds: number };
  id: string; kind: AssetKind; title: string; type: string; episode: string; createdAt: number;
  url?: string; poster?: string; format?: "blend";
  favorite?: boolean; familyId?: string; revision?: number; variant?: string; sourceAssetId?: string;
  sceneId?: string; sceneVersion?: number;
};
export type AssetEntry = Pick<SeriesAsset, "type" | "title"> & { value: unknown };
export const seriesAssetsKey = (key: string) => ["series-assets", key];
export const seriesCharactersKey = (key: string) => ["series-characters", key];
export const seriesAssetsUrl = (key: string) => "/v1/series-assets/" + encodeURIComponent(key);

export function listSharedMedia(key: string) {
  return readJson<{ assets: SeriesAsset[] }>(seriesAssetsUrl(key) + "/shared");
}

export function listSeriesAssets(key: string) {
  return readJson<{ assets: SeriesAsset[]; characters: SeriesCharacter[]; profiles?: SeriesProfile[]; sceneVersions?: Record<string, number> }>(seriesAssetsUrl(key));
}

export type CatalogUpdate = { seriesKey: string } & (
  { favoriteId: string; favorite: boolean } | { removeId: string } | { renameId: string; title: string }
  | { media: string; title: string; episode: string }
  | { clipId: string; start: number; end: number; episode: string; title: string }
  | { shareId: string } | { removeSharedId: string } | { takeId: string; episode: string }
  | { episode: string; entries: AssetEntry[] }
);
export function updateSeriesAssets(body: CatalogUpdate) {
  return readJson<{ ok: boolean; duplicate?: boolean }>("/v1/series-assets", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Assets": "1" }, body: JSON.stringify(body),
  });
}

type EpisodeFolder = { season: string; episode: string; boardId: string };
export function prepareWorkspace(body: { root: string; season: string; episode?: string } |
    { root: string; workId: string; episodes: EpisodeFolder[] }) {
  return readJson<{ root?: string; shared?: string; episodes?: string[]; season?: string; episode?: string }>("/v1/workspaces/prepare", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" }, body: JSON.stringify(body),
  });
}

export function collectWorkspace(body: { root: string; season: string; episode: string; workId?: string; boardId?: string;
  entries: Array<{ type: string; title?: string; value: unknown }> }) {
  return readJson<{ files: string[] }>("/v1/workspaces/collect", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" }, body: JSON.stringify(body),
  });
}

export function renameWorkspace(body: { root: string; oldSeason: string; newSeason: string;
  oldEpisode?: string; newEpisode?: string } | (EpisodeFolder & { root: string; workId: string; newEpisode: string })) {
  return readJson<{ season: string; episode?: string }>("/v1/workspaces/rename", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" }, body: JSON.stringify(body),
  });
}

export function readTextFile(path: string) {
  return readJson<{ path:string } & import("./documents").DocumentText>("/v1/script-file/read", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" }, body: JSON.stringify({ path }),
  });
}

export function saveSeriesCharacter(seriesKey: string, entry: CharacterReference & { episode: string; label?: string }) {
  return readJson<{ asset: SeriesCharacter }>("/v1/series-characters", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...entry, seriesKey }),
  });
}

export function preferSeriesCharacter(seriesKey: string, preferredId: string) {
  return readJson<{ ok: boolean }>("/v1/series-characters", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ seriesKey, preferredId }),
  });
}

export async function importSeriesMedia(source: AssetSource, file: File, versionOf?: string) {
  // Library videos retain audio. Ordinary visual references are muted.
  const media = file.type.startsWith("video/") ? (await uploadTimelineMedia(file, "video")).video
    : file.type.startsWith("audio/") ? (await uploadTimelineMedia(file, "audio")).audio
    : (await uploadWorkflowFrame(file)).frame;
  if (!media) throw new Error("上传未返回媒体文件。");
  return readJson<{ id: string; revision: number; duplicate: boolean }>("/v1/series-assets", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Assets": "1" },
    body: JSON.stringify({ ...source, media, title: file.name.slice(0, 240), versionOf }),
  });
}

export type MotionReference = {
  startMs: number; endMs: number; beatMs?: number;
  mode: "action" | "performance" | "timing";
};

export async function uploadWorkflowVideo(file: File, motionReference?: MotionReference) {
  return uploadMedia<{ video: string }>(file, "video", motionReference ? { motionReference } : undefined);
}

export async function uploadWorkflowAudio(file: File) {
  return uploadMedia<{ audio: string }>(file, "audio");
}

export function uploadTimelineMedia(file: File, kind: "video"): Promise<{ video: string; seconds: number }>;
export function uploadTimelineMedia(file: File, kind: "audio"): Promise<{ audio: string; seconds: number }>;
export function uploadTimelineMedia(file: File, kind: "video" | "audio"): Promise<{ video?: string; audio?: string; seconds: number }>;
export async function uploadTimelineMedia(file: File, kind: "video" | "audio") {
  return uploadMedia<{ video?: string; audio?: string; seconds: number }>(file, kind, { timeline: true });
}

export class ApiRequestError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiRequestError";
  }
}

export async function readJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiRequestError(response.status, typeof error.error === "string" ? error.error : `请求失败（HTTP ${response.status}）`);
  }
  return response.json() as Promise<T>;
}

export function artifactUrl(runId: string, name: string) {
  const path = name.split("/").map(encodeURIComponent).join("/");
  return `/v1/runs/${encodeURIComponent(runId)}/artifacts/${path}`;
}

export async function submitEpisode(form: NewEpisode) {
  return readJson<{ runId: string }>("/v1/episode", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(form),
  });
}

// 项目参数 schema（P0）：前端按 schema 生成表单，后端按同一份 schema 校验并翻译请求。
export function getParamsSchema() {
  return readJson<ParamsSchema>("/v1/params/schema");
}

// A/B 对比：只比计划（200，不建运行）。
export function startComparePlan(body: CompareRequest) {
  return readJson<ComparePlanResponse>("/v1/compare", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...body, planOnly: true }),
  });
}

// A/B 对比：真跑两版（202，返回 groupId + 两个 runId）。
export function startCompare(body: CompareRequest) {
  return readJson<CompareStartResponse>("/v1/compare", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

// 对比组是内存态：服务重启后 GET 会 404。错误沿用 readJson（error 字段原样抛出）。
export function getCompare(groupId: string) {
  return readJson<CompareGroup>(`/v1/compare/${encodeURIComponent(groupId)}`);
}

export function cancelCompare(groupId: string, side: CompareSideKey) {
  return readJson<{ ok: boolean; cancelled?: boolean; runId?: string }>(`/v1/compare/${encodeURIComponent(groupId)}/cancel`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ side }),
  });
}

export function promoteCompare(groupId: string, side: CompareSideKey) {
  return readJson<{ ok: boolean; chosen: CompareSideKey; runId: string }>(`/v1/compare/${encodeURIComponent(groupId)}/promote`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ side }),
  });
}

// `/v1/plan` returns either `{plan, warnings}` or the plan itself (with its
// warnings inside); accept both so the preview never depends on one wrapper.
export async function buildPlan(body: PlanRequest): Promise<PlanResponse> {
  const response = await readJson<PlanResponse | Plan>("/v1/plan", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const wrapped = response as PlanResponse;
  const plan = (wrapped.plan || response) as Plan;
  return { plan, warnings: wrapped.warnings || plan.warnings || [] };
}

export function runGraph(runId: string) {
  return readJson<RunGraphResponse>(`/v1/runs/${encodeURIComponent(runId)}/graph`);
}

export function pauseRun(runId: string) {
  return readJson<{ ok: boolean; paused: boolean; pauseRequested?: boolean }>(`/v1/runs/${encodeURIComponent(runId)}/pause`, {
    method: "POST", headers: { "Content-Type": "application/json" },
  });
}

export function resumeRun(runId: string) {
  return readJson<{ ok: boolean; paused: boolean; pauseRequested?: boolean }>(`/v1/runs/${encodeURIComponent(runId)}/resume`, {
    method: "POST", headers: { "Content-Type": "application/json" },
  });
}

// 人工打回：仅在 run 已暂停时可用；成功返回同一工作目录里重开的新 runId。
export function reworkRun(runId: string, body: ReworkRequest) {
  return readJson<ReworkResult>(`/v1/runs/${encodeURIComponent(runId)}/rework`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export async function generateCanvasImage(shotId: string, prompt: string, model: string, settings: {
  width: number; height: number; steps: number; seed: number; negativePrompt: string;
}, source?: AssetSource & { assetTitle: string }) {
  const result = await readJson<{ rendered: boolean; image?: string; reason?: string }>("/v1/shot", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ render: true, saveImage: true, shotId, prompt, model, ...settings, ...source }),
  });
  if (!result.rendered || !result.image) throw new Error(result.reason || "渲染没有返回图片");
  return result.image;
}
