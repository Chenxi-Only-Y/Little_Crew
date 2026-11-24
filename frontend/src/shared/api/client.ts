export type RoleLlmSettings = { model?: string; prompt?: string; temperature?: number; timeout?: number; retries?: number };
export type ImageServiceChoice = { id: `http-image:${string}`; title: string };

export type RunState = "pending" | "running" | "succeeded" | "failed" | "unknown";

export interface Run {
  runId: string;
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
export type PrevisEdit = { shot?: Partial<PrevisCamera>; subjects?: PrevisSubject[] };
export type PrevisLayout = {
  shotId: string; shot: PrevisCamera; subjects: PrevisSubject[]; reason?: string;
  set?: { label: string; x: number; z: number; w: number; d: number; h: number }[];
};
export type PrevisMedia = { shotId: string; image: string; video: string; frames: number; warnings: string[] };
export type NodeWorkflowRequest = {
  nodes: Array<{ id: string; output: string; role?: string; text?: string; scene?: number; frame?: string; seconds?: number;
    fps?: number; params?: WorkflowParams; previsEdits?: Record<string, PrevisEdit> }>;
  edges: Array<{ from: string; to: string }>;
};

export type NodeWorkflowResult = {
  nodes: Record<string, { status: "ready" | "failed" | "blocked"; type?: string; value?: unknown; error?: string }>;
};

export const runNodeWorkflow = (workflow: NodeWorkflowRequest, target?: string, downstream?: boolean) => readJson<NodeWorkflowResult>("/v1/workflow", {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...workflow, target, downstream }),
});

export function renderPrevisPreview(layout: PrevisLayout) {
  return readJson<PrevisMedia>("/v1/previs/preview", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Previs": "1" },
    body: JSON.stringify({ layout }),
  });
}

export async function uploadWorkflowFrame(file: File) {
  if (!file.size || file.size > 6 * 1024 * 1024) throw new Error("请选择不超过 6 MB 的图片。");
  const image = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
    reader.onerror = () => reject(new Error("无法读取首帧。"));
    reader.readAsDataURL(file);
  });
  return readJson<{ frame: string }>("/v1/workflow-frames", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ image }),
  });
}

export async function readJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.error === "string" ? error.error : `请求失败（HTTP ${response.status}）`);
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
  return readJson<{ ok: boolean; paused: boolean; pauseRequested?: boolean }>(`/v1/runs/${encodeURIComponent(runId)}/pause`, { method: "POST" });
}

export function resumeRun(runId: string) {
  return readJson<{ ok: boolean; paused: boolean; pauseRequested?: boolean }>(`/v1/runs/${encodeURIComponent(runId)}/resume`, { method: "POST" });
}

// 人工打回：仅在 run 已暂停时可用；成功返回同一工作目录里重开的新 runId。
export function reworkRun(runId: string, body: ReworkRequest) {
  return readJson<ReworkResult>(`/v1/runs/${encodeURIComponent(runId)}/rework`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export async function generateCanvasImage(shotId: string, prompt: string, model: string, settings: { width: number; height: number; steps: number; seed: number; negativePrompt: string }) {
  const result = await readJson<{ rendered: boolean; image?: string; reason?: string }>("/v1/shot", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ render: true, saveImage: true, shotId, prompt, model, ...settings }),
  });
  if (!result.rendered || !result.image) throw new Error(result.reason || "渲染没有返回图片");
  return result.image;
}
