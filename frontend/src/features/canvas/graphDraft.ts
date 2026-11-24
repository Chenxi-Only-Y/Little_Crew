import { useRef, useState } from "react";
import type { Viewport } from "@xyflow/react";
import type { Media } from "../../shared/media/MediaPreview";
import type { Board, BoardEdge, BoardItem, Position } from "../../shared/workspace";
import type { NodeWorkflowResult, PrevisEdit, PrevisLayout, PrevisMedia, WorkflowParams } from "../../shared/api/client";
import { roleOperations, type CrewRole } from "../crew/roles";
import type { RoleLlmSettings } from "../../shared/api/client";
import { dependencyLabel, itemInputs, itemOutputs } from "../crew/dependencies";
import { storyboardArtist, workflowOutputForInput, workflowPorts, workflowShotList } from "./workflowContracts";

export const imageFormats = {
  "16:9": { width: 1024, height: 576 },
  "1:1": { width: 768, height: 768 },
  "9:16": { width: 576, height: 1024 },
} as const;
export type ImageFormat = keyof typeof imageFormats;
export type ImageModel = "z-image-turbo" | `http-image:${string}`;
export type ImageSettings = {
  negativePrompt?: string;
  steps?: number;
  seed?: number;
  width?: number;
  height?: number;
};
export type ProductVersion = {
  id: string; prompt: string; media: Media; createdAt?: string; model?: ImageModel; seed?: number; format?: ImageFormat;
  settings?: Required<ImageSettings>;
};
export type CardConfig = {
  title?: string;
  prompt?: string;
  independent?: boolean;
  image?: ImageSettings;
  llm?: RoleLlmSettings & { enabled?: boolean };
  format?: ImageFormat;
  model?: ImageModel;
  versions?: ProductVersion[];
  selectedVersion?: string;
  document?: string;
  documentRevision?: string;
  reviewedDraft?: { id: string; revision: string };
  workflowScene?: number;
  workflowOutput?: string;
  workflowFrame?: string;
  workflowSeconds?: number;
  workflowFps?: number;
  workflowParams?: WorkflowParams;
  previs?: PrevisSession;
};
export type PrevisSession = {
  basis: string;
  layouts: PrevisLayout[];
  selected?: string;
  edits: Record<string, PrevisEdit>;
  previews: Record<string, { revision: string; media: PrevisMedia }>;
};
export type CanvasDraft = {
  items: BoardItem[];
  links: BoardEdge[];
  configs: Record<string, CardConfig>;
  removedPresetLinks?: BoardEdge[];
  removedItems?: string[];
  uploads?: Record<string, NonNullable<BoardItem["upload"]>>;
  groupLinks?: Record<string, string>;
  workflowRun?: { request: string; result: NodeWorkflowResult; nodeRequests?: Record<string, string> };
};

// 同上：旧草稿（可能含已删除的职位 id）不再读取。
const storageKey = "lc-workspace-drafts:2";
const empty: CanvasDraft = { items: [], links: [], configs: {} };

type CanvasLayout = { positions: Record<string, Position>; viewport?: Viewport };
export const canvasLayoutKey = (boardId: string) => `little-crew:canvas:2:${boardId}`;

export function readCanvasLayout(boardId: string): CanvasLayout {
  try {
    const saved = JSON.parse(localStorage.getItem(canvasLayoutKey(boardId)) || "{}") as Partial<CanvasLayout>;
    return { positions: saved.positions || {}, viewport: saved.viewport };
  } catch {
    return { positions: {} };
  }
}

export function useCanvasDraft(boardId: string) {
  const [drafts, setDrafts] = useState<Record<string, CanvasDraft>>(() => {
    try { return JSON.parse(localStorage.getItem(storageKey) || "{}") || {}; }
    catch { return {}; }
  });
  const latest = useRef(drafts);
  const deleted = useRef(new Set<string>());
  const [storageError, setStorageError] = useState("");
  function save(next: Record<string, CanvasDraft>) {
    latest.current = next;
    setDrafts(next);
    try { localStorage.setItem(storageKey, JSON.stringify(next)); setStorageError(""); }
    catch { setStorageError("当前浏览器无法保存画布草稿。"); }
  }
  function update(id: string, change: (draft: CanvasDraft) => CanvasDraft) {
    if (deleted.current.has(id)) return;
    save({ ...latest.current, [id]: change(latest.current[id] || empty) });
  }
  function remove(ids: string[]) {
    ids.forEach(id => deleted.current.add(id));
    if (!ids.some(id => Object.hasOwn(latest.current, id))) return;
    const next = { ...latest.current };
    ids.forEach(id => delete next[id]);
    save(next);
  }
  return { draft: drafts[boardId] || empty, update, remove, storageError };
}

export function resolveImageSettings(config: CardConfig, owner: CardConfig) {
  const format = config.format || owner.format || "16:9";

  const preset = imageFormats[format];
  return {
    format, model: config.model || owner.model || "z-image-turbo" as const,
    negativePrompt: config.image?.negativePrompt ?? owner.image?.negativePrompt ?? "",
    width: config.image?.width ?? (config.format ? undefined : owner.image?.width) ?? preset.width,
    height: config.image?.height ?? (config.format ? undefined : owner.image?.height) ?? preset.height,
    steps: config.image?.steps ?? owner.image?.steps ?? 8,
    seed: config.image?.seed ?? owner.image?.seed,
  };
}

export function productKind(roleId?: string): "scene" | "shot" | undefined {
  if (roleId === "scene_designer") return "scene";
  if (roleId && ["character_designer", "cover_designer", "first_frame_designer"].includes(roleId)) return "shot";
}

export function roleArtifactTypes(role?: CrewRole): string[] {
  const imageType = role?.id === "scene_designer" ? "scene.image" : role?.id === "cover_designer" ? "cover.image"
    : role?.id === "character_designer" ? "character.anchor_set" : productKind(role?.id) === "shot" ? "shot.image" : undefined;
  const attached = roleOperations(role?.id)?.flatMap(step => step.artifact ? [step.artifact.type] : []) || [];
  return [...new Set([...(imageType ? [imageType] : []), ...(role?.produces || []), ...attached])];
}

export function productVersions(item: BoardItem, config?: CardConfig): ProductVersion[] {
  const original = item.media ? [{ id: "original", prompt: "", media: item.media }] : [];
  return [...original, ...(config?.versions || [])];
}

export function selectedProductVersion(item: BoardItem, config?: CardConfig) {
  const versions = productVersions(item, config);
  return versions.find(version => version.id === config?.selectedVersion) || versions[0];
}

export function connectionError(board: Board, roles: CrewRole[], from: string, to: string, mode?: BoardEdge["mode"]) {
  if (from === to) return "不能连接到自己";
  const source = board.items.find(item => item.id === from);
  const target = board.items.find(item => item.id === to);
  if (!source || !target) return "找不到要连接的卡片";
  if (board.edges.some(edge => edge.from === from && edge.to === to)) return "这两张卡已经相连";
  if (source.kind === "crew" && !board.nodeWorkflow) return "先从职业新建产物卡，再由产物连接下游";

  if (board.nodeWorkflow) {
    const type = source.artifactType;
    const ports = workflowPorts(target.roleId, target.artifactType);
    if (!type || !ports || ![...ports.required, ...ports.optional].includes(type)) return "当前产物模式没有匹配的输入";
    if (!ports.many?.includes(type) &&
        board.edges.some(edge => edge.to === to && board.items.some(item => item.id === edge.from && item.artifactType === type)))
      return "该输入已接入一份产物";
  } else if (mode) {
    if (!itemOutputs(source, roles).some(type => reviewOutputs.has(type))) return "需要审核结果产物";
  } else if (target.kind === "crew") {
    const inputs = itemInputs(target, roles.find(role => role.id === target.roleId));
    if (!itemOutputs(source, roles).some(type => inputs.some(input => input.type === type))) {
      return "此卡片没有匹配的输入和输出";
    }
  } else if (!(source.kind === "scene" && target.kind === "shot") && !(source.kind === "shot" && target.kind === "film")) {
    return "场景参考可接镜头，镜头可接成片";
  }

  const pending = [to];
  const visited = new Set<string>();
  while (pending.length) {
    const id = pending.pop()!;
    if (id === from) return "这条线会形成循环";
    if (visited.has(id)) continue;
    visited.add(id);
    for (const edge of board.edges) if (edge.from === id) pending.push(edge.to);
  }
  return "";
}

export function downstreamOptions(board: Board, roles: CrewRole[], from: string) {
  const connected = new Set(board.edges.filter(edge => edge.from === from).map(edge => edge.to));
  return {
    linked: board.items.filter(item => connected.has(item.id)),
    targets: board.items.filter(item => !connectionError(board, roles, from, item.id)),
    roles: roles.filter(role => board.nodeWorkflow
      ? role.id !== storyboardArtist || !workflowShotList(board.items)
      : !board.items.some(item => item.roleId === role.id)).map(role => {
      const input = board.items.find(item => item.id === from)?.artifactType;
      const artifactType = board.nodeWorkflow ? workflowOutputForInput(role.id, input) : undefined;
      const candidate = { ...candidateRole(role), artifactType };
      return { role, artifactType, reason: connectionError({ ...board, items: [...board.items, candidate] }, roles, from, candidate.id) };
    }),
  };
}

const reviewOutputs = new Set(["review.verdict", "qc.report", "compliance.report", "continuity.report", "script.critique",
  "render.gate.report", "vision.gate.report"]);

export function candidateRole(role: CrewRole): BoardItem {
  return { id: `candidate:${role.id}`, roleId: role.id, title: role.title, kind: "crew",
    label: role.department, status: "waiting", position: { x: 0, y: 0 } };
}

export function artifactCard(id: string, type: string, position: Position, ownerId?: string): BoardItem {
  const kind = type === "episode.master" ? "film" : type === "scene.image" ? "scene"
    : /^(shot\.(image|video)|cover\.image|character\.anchor_set)$/.test(type) ? "shot" : "data";
  return { id, artifactType: type, title: dependencyLabel(type), label: dependencyLabel(type), position, ownerId, kind, status: "waiting" };
}

export function planInsertion(board: Board, roles: CrewRole[], edge: BoardEdge, card: BoardItem) {
  if (!edge.editable || edge.mode) return "请选择可编辑的产物连线";
  const source = board.items.find(item => item.id === edge.from);
  if (!source) return "找不到起点";
  if (board.nodeWorkflow && card.roleId) {
    if (card.roleId === storyboardArtist && workflowShotList(board.items)) return "本集已有一张镜头表";
    const compatible = workflowOutputForInput(card.roleId, source.artifactType);
    if (!compatible) return "需要可接收上游产物的职业";
    card = { ...card, artifactType: compatible, label: dependencyLabel(compatible) };
  }
  const items = [...board.items, card];
  const issue = connectionError({ ...board, items }, roles, edge.from, card.id);
  if (issue) return "需要可接收上游输出的职业";
  const inbound: BoardEdge = { from: edge.from, to: card.id, editable: true };
  if (board.nodeWorkflow) {
    const outputs = roles.find(role => role.id === card.roleId)?.produces ?? [];
    const originalType = source.artifactType;
    const withoutOriginal = board.edges.filter(link => link.from !== edge.from || link.to !== edge.to);
    for (const type of [...outputs].sort((a, b) => Number(b === originalType) - Number(a === originalType))) {
      const replace = type === originalType;
      const output = { ...card, artifactType: type, label: dependencyLabel(type) };
      if (connectionError({ ...board, items: [...board.items, output] }, roles, edge.from, card.id)) continue;
      const graph = { ...board, items: [...board.items, output], edges: [...(replace ? withoutOriginal : board.edges), inbound] };
      if (!connectionError(graph, roles, card.id, edge.to)) return {
        kind: replace ? "replace" as const : "supplement" as const,
        output, links: [inbound, { from: card.id, to: edge.to, editable: true }],
      };
    }
    return { kind: "branch" as const, output: card, links: [inbound] };
  }
  const outputs = itemOutputs(card, roles);
  if (!outputs.length) return "该职业没有已声明的输出";
  const originalType = itemOutputs(source, roles)[0];
  const candidates = outputs.map(type => {
    const output = artifactCard(`output:${card.id}:${type}`, type, { x: card.position.x + 210, y: card.position.y }, card.id);
    const produces: BoardEdge = { from: card.id, to: output.id, label: type };
    const draft = { ...board, items: [...items, output], edges: [...board.edges, inbound, produces] };
    return { type, output, produces, accepts: !connectionError(draft, roles, output.id, edge.to),
      canGate: reviewOutputs.has(type) && !connectionError(draft, roles, output.id, edge.to, "after-review") };
  });
  const replacement = candidates.find(candidate => candidate.accepts && candidate.type === originalType);
  const supplement = candidates.find(candidate => candidate.accepts);
  const review = candidates.find(candidate => candidate.canGate);
  const chosen = replacement ?? supplement ?? review ?? candidates[0];
  const kind = replacement ? "replace" : supplement ? "supplement" : review ? "review" : "branch";
  const links: BoardEdge[] = [inbound, chosen.produces];
  if (kind !== "branch") links.push({ from: chosen.output.id, to: edge.to, editable: true,
    ...(kind === "review" ? { mode: "after-review", label: "审核后继续" } : { label: chosen.type }) });
  return { output: chosen.output, links, kind } as const;
}
