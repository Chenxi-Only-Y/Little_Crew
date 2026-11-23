export type RoleLlmSettings = { model?: string; prompt?: string; temperature?: number; timeout?: number; retries?: number };
export type ImageServiceChoice = { id: `http-image:${string}`; title: string };

export type RunState = "pending" | "running" | "succeeded" | "failed" | "unknown";

export interface Run {
  runId: string;
  state: RunState;
  stage?: string;
  error?: string;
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

export type NewEpisode = {
  episodeId: string;
  script: string;
  out: string;
  video: boolean;
  crewAdd: string[];
  crewLlm?: Record<string, RoleLlmSettings>;
  seriesKey?: string;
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

export async function generateCanvasImage(shotId: string, prompt: string, model: string, settings: { width: number; height: number; steps: number; seed: number; negativePrompt: string }) {
  const result = await readJson<{ rendered: boolean; image?: string; reason?: string }>("/v1/shot", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ render: true, saveImage: true, shotId, prompt, model, ...settings }),
  });
  if (!result.rendered || !result.image) throw new Error(result.reason || "渲染没有返回图片");
  return result.image;
}
