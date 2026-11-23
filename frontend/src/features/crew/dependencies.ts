import type { Board, BoardItem } from "../../shared/workspace";
import type { CrewRole } from "./roles";

export type DependencyDirection = "input" | "output" | "both";
export type InputDependency = { type: string; optional?: boolean; status: "linked" | "waiting" | "available" | "missing" };

const labels: Record<string, string> = {
  "source.novel": "原始故事", "script.final": "终稿剧本", "script.draft": "剧本草稿", "script.critique": "剧本审读",
  "script.planning": "剧本策划意见",
  "scene.library": "场景设定", "scene.image": "场景概念图", "character.anchor_set": "角色参考", "character.sheet": "角色设定", "art.bible": "美术设定",
  "shot.list": "镜头表", "shot.breakdown": "分镜细化", "shot.image": "镜头首帧", "shot.video": "镜头视频",
  "shot.voice": "对白音轨", "shot.music": "音乐音轨", "episode.master": "单集成片", "episode.plan": "单集计划",
  "dialogue.plan": "对白剪辑方案",
  "lighting.plan": "灯光方案", "previs.layouts": "预演布局", "post.plan": "后期方案", "production.schedule": "制作排期",
  "review.verdict": "审片意见", "continuity.report": "连续性报告", "continuity.sheet": "场记表", "qc.report": "质检报告",
  "cover.image": "封面图", "compliance.report": "合规报告", "style.guard": "文风约束",
  "episode.brief": "本集简报", "delivery.evidence": "交付证据", "delivery.meta": "交付元数据",
  "camera.parameters": "相机参数", "outfits.selection": "造型版本", "shot.ir": "镜头施工单",
  "render.gate.report": "硬规则门禁报告", "vision.gate.report": "视觉闸报告",
};
export const dependencyLabel = (type: string) => labels[type] || type;

export function itemOutputs(item: BoardItem, roles: CrewRole[]): string[] {
  if (item.artifactType) return [item.artifactType];
  if (item.kind === "scene") return ["scene.library"];
  if (item.kind === "film") return ["episode.master"];
  if (item.kind === "shot") {
    if (item.ownerId === "crew:cover_designer") return ["cover.image"];
    if (item.ownerId === "crew:character_designer") return ["character.anchor_set"];
    return item.media?.video ? ["shot.video"] : ["shot.image"];
  }
  return roles.find(role => role.id === item.roleId)?.produces || [];
}

export function itemInputs(item: BoardItem, role?: CrewRole) {
  const required = item.requiredInputs ?? role?.requires ?? [];
  const optional = (item.optionalInputs ?? role?.optionalInputs ?? []).filter(type => !required.includes(type));
  return [...required.map(type => ({ type, optional: false })), ...optional.map(type => ({ type, optional: true }))];
}

export function roleDependencies(board: Board, roles: CrewRole[], selected?: BoardItem) {
  if (selected?.kind !== "crew") return;
  const role = roles.find(role => role.id === selected.roleId);
  if (!role) return;
  const accepted = itemInputs(selected, role);
  const inbound = board.edges.filter(edge => edge.to === selected.id && !edge.mode);
  const upstreamIds = new Set(inbound.map(edge => edge.from));
  const downstreamIds = new Set(board.edges.filter(edge => edge.from === selected.id).map(edge => edge.to));
  const highlights: Record<string, DependencyDirection> = {};
  const available = new Set<string>();
  const linked = new Set<string>();
  const ready = new Set<string>();
  for (const item of board.items) {
    if (item.id === selected.id) continue;
    const outputs = itemOutputs(item, roles);
    const matching = item.kind === "crew" && !board.nodeWorkflow ? [] : accepted.filter(({ type }) => outputs.includes(type)).map(({ type }) => type);
    for (const type of matching) {
      available.add(type);
      if (inbound.some(edge => edge.from === item.id && (!edge.label || edge.label === type))) {
        linked.add(type);
        if (item.status === "ready") ready.add(type);
      }
    }
    // Imported graphs may specify the exact artifact passed by the edge.
    const input = upstreamIds.has(item.id) || matching.length > 0;
    const output = downstreamIds.has(item.id) || item.ownerId === selected.id;
    if (input || output) highlights[item.id] = input && output ? "both" : input ? "input" : "output";
  }
  const inputs: InputDependency[] = accepted.map(({ type, optional }) => ({
    type, optional, status: ready.has(type) ? "linked" : linked.has(type) ? "waiting" : available.has(type) ? "available" : "missing",
  }));
  return { inputs, outputs: role.produces || [], highlights };
}
