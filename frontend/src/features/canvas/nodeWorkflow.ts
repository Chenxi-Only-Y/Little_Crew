import type { NodeWorkflowRequest, NodeWorkflowResult, PrevisEdit, PrevisLayout, WorkflowParams } from "../../shared/api/client";
import type { Board, BoardItem, Position } from "../../shared/workspace";
import roleParams from "../../../../contracts/role_params.json";
import { dependencyLabel } from "../crew/dependencies";
import { roleItem, roles } from "../crew/roles";
import { artifactCard, type CardConfig, type PrevisSession } from "./graphDraft";
import { firstFrameDesigner, workflowContracts, workflowPorts } from "./workflowContracts";

export type RoleParamField = {
  label: string;
  control: "text" | "number" | "switch" | "select";
  default?: unknown;
  min?: number;
  max?: number;
  step?: number;
  advanced?: boolean;
  help?: string;
  options?: string[];
  runtime?: { kind: string; key: string };
};

//: 职业级参数 schema（与后端 `contracts/role_params.json` 是同一份文件）。
export function roleParamFields(roleId?: string): Record<string, RoleParamField> {
  const group = roleId ? (roleParams.roles as Record<string, { group: string }>)[roleId]?.group : undefined;
  const fields = group ? (roleParams.groups as Record<string, { fields: Record<string, RoleParamField> }>)[group]?.fields : undefined;
  return fields ?? {};
}

//: 职业级默认值：只取 `workflow.params` 落点且默认值有意义的字段。
//: 节点运行时会把它们合并进 `params`，节点面板里显式设置的值优先。
export function roleParamDefaults(roleId?: string): WorkflowParams {
  const out: WorkflowParams = {};
  for (const field of Object.values(roleParamFields(roleId))) {
    const runtime = field.runtime;
    if (!runtime || runtime.kind !== "workflow.params") continue;
    if (field.default === null || field.default === undefined || field.default === "") continue;
    if (typeof field.default !== "string" && typeof field.default !== "number") continue;
    out[runtime.key] = field.default;
  }
  return out;
}

export { workflowContracts } from "./workflowContracts";
export const workflowRoleOutputs = Object.fromEntries(Object.entries(workflowContracts).map(([id, value]) => [id, value.outputs]));

export const workflowRoles = roles.filter(role => workflowContracts[role.id]).map(role => {
  const spec = workflowContracts[role.id];
  return { ...role, requires: spec.required, optionalInputs: spec.optional, produces: spec.outputs, manyInputs: spec.many,
    llmConfigurable: spec.model };
});

export const placeableWorkflowRoles = workflowRoles;

export function workflowRoleCard(roleId: string, id: string, position: Position, title?: string, output?: string): BoardItem {
  const role = workflowRoles.find(entry => entry.id === roleId)!;
  const artifactType = output ?? workflowRoleOutputs[roleId][0];
  const ports = workflowPorts(roleId, artifactType);
  return { ...roleItem(role, position), id, title: title ?? (artifactType === "shot.list" ? role.title + " · 镜头表" : role.title),
    label: dependencyLabel(artifactType), artifactType, requiredInputs: ports?.required, optionalInputs: ports?.optional,
    manyInputs: ports?.many };
}

export function workflowScriptCard(id: string, position: Position, title = "终稿剧本", document = ""): BoardItem {
  return { ...artifactCard(id, "script.final", position), title, document };
}

export function workflowStoryCard(id: string, position: Position, document = ""): BoardItem {
  return { ...artifactCard(id, "source.novel", position), document };
}

export function workflowFrameCard(id: string, position: Position, title = "首帧素材", workflowFrame?: string): BoardItem {
  return { ...artifactCard(id, "shot.image", position), title, workflowFrame };
}

export function cameraWorkflowExample(): Pick<Board, "items" | "edges" | "nodeWorkflow"> {
  return {
    nodeWorkflow: true,
    items: [
      workflowFrameCard("frame:a", { x: 40, y: 140 }, "首帧 A", "demo:a"),
      workflowFrameCard("frame:b", { x: 40, y: 400 }, "首帧 B", "demo:b"),
      workflowRoleCard("camera_operator", "crew:camera_operator:a", { x: 390, y: 140 }, "摄影师 A"),
      workflowRoleCard("camera_operator", "crew:camera_operator:b", { x: 390, y: 400 }, "摄影师 B"),
    ],
    edges: [
      { from: "frame:a", to: "crew:camera_operator:a", editable: true },
      { from: "frame:b", to: "crew:camera_operator:b", editable: true },
    ],
  };
}

export function workflowFrameUrl(frame?: string) {
  if (frame === "demo:a") return "/demo/shot-01.jpg";
  if (frame === "demo:b") return "/demo/shot-02.jpg";
  return frame ? "/v1/workflow-media/" + encodeURIComponent(frame) : undefined;
}

export function workflowClip(result?: NodeWorkflowResult["nodes"][string]) {
  return result?.type === "shot.video" || result?.type === "episode.master"
    ? result.value as { video: string; seconds: number; fps: number; shotNumber?: number;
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
  return JSON.stringify(edit ?? {});
}

export function previsMedia(session?: PrevisSession, shotId = session?.selected ?? session?.layouts[0]?.shotId) {
  if (!session || !shotId) return;
  const preview = session.previews[shotId];
  return preview?.revision === previsRevision(session.edits[shotId]) ? preview.media : undefined;
}

export function workflowExample(): Pick<Board, "items" | "edges" | "nodeWorkflow"> {
  return {
    nodeWorkflow: true,
    items: [
      workflowScriptCard("script:a", { x: 35, y: 140 }, "剧本 A", "[场1] 夜班站台\n列车进站，少女在站台等最后一班车。\n[场2] 候车厅\n大厅灯亮着，旅客收起行李。"),
      workflowScriptCard("script:b", { x: 35, y: 360 }, "剧本 B", "[场1] 清晨屋顶\n两人在天台互相递交信件。\n[场2] 暗巷\n远处传来脚步声，门缓缓关上。"),
      workflowRoleCard("scene_designer", "crew:scene_designer:a", { x: 350, y: 153 }, "场景设计师 A"),
      workflowRoleCard("scene_designer", "crew:scene_designer:b", { x: 350, y: 373 }, "场景设计师 B"),
      workflowRoleCard("storyboard_artist", "crew:storyboard_artist:a", { x: 650, y: 153 }, "分镜师 A"),
      workflowRoleCard("storyboard_artist", "crew:storyboard_artist:b", { x: 650, y: 373 }, "分镜师 B", "shot.breakdown"),
    ],
    edges: [
      { from: "script:a", to: "crew:scene_designer:a", editable: true },
      { from: "script:b", to: "crew:scene_designer:b", editable: true },
      { from: "script:a", to: "crew:storyboard_artist:a", editable: true },
      { from: "script:b", to: "crew:storyboard_artist:b", editable: true },
      { from: "crew:scene_designer:a", to: "crew:storyboard_artist:a", editable: true },
      { from: "crew:scene_designer:b", to: "crew:storyboard_artist:b", editable: true },
    ],
  };
}

function workflowNodeParams(item: BoardItem, config?: CardConfig) {
  if (!item.roleId) return;
  const params = config?.workflowParams;
  const defaults = roleParamDefaults(item.roleId);
  const edited = params && item.roleId === firstFrameDesigner
    ? Object.fromEntries(Object.entries(params).filter(([key]) => key !== "model" && key !== "temperature")) : params;
  const merged = { ...defaults, ...(edited || {}) };
  if (!Object.keys(merged).length) return undefined;
  return item.workflowShotNumber === undefined ? merged
    : { ...merged, shotNumber: merged.shotNumber ?? item.workflowShotNumber };
}

export function nodeWorkflowRequest(board: Board, configs: Record<string, CardConfig>): NodeWorkflowRequest {
  return {
    nodes: board.items.map(item => ({
      id: item.id, output: item.artifactType!, role: item.roleId,
      text: !item.roleId && (item.artifactType === "script.final" || item.artifactType === "source.novel") ? item.document ?? "" : undefined,
      frame: item.artifactType === "shot.image" ? item.workflowFrame : undefined,
      scene: item.kind === "crew" && item.roleId !== "camera_operator" ? configs[item.id]?.workflowScene : undefined,
      seconds: item.roleId === "camera_operator" ? configs[item.id]?.workflowSeconds : undefined,
      fps: item.roleId === "camera_operator" ? configs[item.id]?.workflowFps : undefined,
      params: workflowNodeParams(item, configs[item.id]),
    })),
    edges: board.edges.map(({ from, to }) => ({ from, to })),
  };
}

function fingerprintRequest(request: NodeWorkflowRequest): NodeWorkflowRequest {
  // The separate first-frame node produces the same artifact as the old shot-list-backed
  // storyboard variant. Existing results can keep their fingerprints after the split.
  return { ...request, nodes: request.nodes.map(node => node.role === firstFrameDesigner
    ? { ...node, role: "storyboard_artist" } : node) };
}

export const nodeWorkflowFingerprint = (request: NodeWorkflowRequest) => JSON.stringify(fingerprintRequest(request));

export function nodeWorkflowSignatures(request: NodeWorkflowRequest): Record<string, string> {
  const upstream = new Map(request.nodes.map(node => [node.id, [] as string[]]));
  for (const edge of request.edges) upstream.get(edge.to)?.push(edge.from);
  const nodes = fingerprintRequest(request).nodes.sort((a, b) => a.id.localeCompare(b.id));
  const edges = request.edges;
  return Object.fromEntries(nodes.map(node => {
    const dependencies = new Set([node.id]);
    for (const id of dependencies) {
      for (const source of upstream.get(id) ?? []) dependencies.add(source);
    }
    return [node.id, JSON.stringify({
      nodes: nodes.filter(entry => dependencies.has(entry.id)),
      edges: edges.filter(edge => dependencies.has(edge.to)),
    })];
  }));
}
