import type { Board, BoardItem } from "../../shared/workspace";
import type { CrewRole } from "./roles";

export type DependencyDirection = "input" | "output" | "both";
export type InputDependency = { type: string; optional?: boolean; status: "linked" | "waiting" | "available" | "missing" };

const labels: Record<string, string> = {
  "source.novel": "原始故事", "script.final": "终稿剧本", "script.draft": "剧本草稿", "script.critique": "剧本审读",
  "script.planning": "剧本策划意见",
  "scene.library": "场景设定", "scene.image": "场景参考图", "prop.image": "道具参考图", "character.anchor_set": "角色参考", "character.sheet": "角色设定", "art.bible": "美术设定",
  "shot.list": "镜头表", "shot.breakdown": "分镜细化", "shot.image": "镜头首帧", "shot.video": "镜头视频",
  "shot.voice": "对白音轨", "shot.music": "音乐音轨", "episode.master": "单集成片", "episode.plan": "单集计划",
  "dialogue.plan": "对白计划",
  "lighting.plan": "灯光方案", "previs.layouts": "预演布局", "post.plan": "后期方案", "production.schedule": "制作排期",
  "review.precompose": "合成前检查", "review.verdict": "审片意见", "continuity.report": "连续性报告", "continuity.sheet": "场记表", "qc.report": "质检报告",
  "cover.image": "封面图", "compliance.report": "合规报告", "style.guard": "文风约束",
  "episode.brief": "本集简报", "delivery.evidence": "交付证据", "delivery.meta": "交付元数据",
  "camera.parameters": "相机参数", "outfits.selection": "造型版本", "shot.ir": "镜头施工单",
  "render.gate.report": "硬规则门禁报告", "vision.gate.report": "视觉闸报告",
};
export const dependencyLabel = (type: string) => labels[type] || type;

//: 产物说明（一两句话，说清"它会产出什么/给谁用"）—— 下拉里只放名字，
//: 选中后在下方展示说明，避免只看到"音频师方案"这种看不出内容的词。
const hints: Record<string, string> = {
  "dialogue.plan": "逐句的时间与情绪方案，供「对白音轨」合成使用。",
  "shot.voice": "TTS 合成出的对白音轨，可接入「后期统筹 · 成片」。",
  "shot.music": "配乐 BGM 音轨，可接入「后期统筹 · 成片」。",
  "episode.plan": "本集拍摄方案：基调、节奏、每场镜头预算。",
  "production.schedule": "按每镜耗时估算的排期与成本。",
  "script.draft": "剧本草稿：场次、动作、对白。",
  "script.final": "定稿剧本，后续所有岗位的输入。",
  "script.planning": "结构与文风审读合成的一份策划意见。",
  "art.bible": "整体视觉风格与色彩基调。",
  "scene.library": "每场戏的空间、材质、道具设定。",
  "scene.image": "逐场参考图，可供下游镜头使用。",
  "character.sheet": "角色外貌、服装、造型设定。",
  "character.anchor_set": "角色参考图（锁人物一致性）。",
  "shot.list": "本集镜头表：景别、动作、运镜、时长。",
  "shot.image": "单镜首帧图，供摄影师生成视频。",
  "shot.video": "单镜视频片段，供后期合成。",
  "lighting.plan": "光位、明暗与光色方案。",
  "previs.layouts": "白模预演布局（机位/构图/站位）。",
  "episode.master": "最终成片（终端产物，没有下游）。",
  "cover.image": "封面图（交付物）。",
  "review.verdict": "审片结论（最终裁定）。",
  "continuity.report": "连续性检查报告（留档）。",
  "compliance.report": "版权/署名/交付标识核对（留档）。",
  "post.plan": "剪辑节奏、音画衔接与合成方案。",
  "delivery.evidence": "交付证据链（终端汇总）。",
};
export const artifactHint = (type: string) => hints[type] || "";

export function itemOutputs(item: BoardItem, roles: CrewRole[]): string[] {
  if (item.artifactType) return [item.artifactType];
  if (item.kind === "scene") return ["scene.library"];
  if (item.kind === "film") return ["episode.master"];
  if (item.kind === "shot") {
    // 2026-11-24 第一批合并：封面设计师并入后期统筹，它的封面节点不再是
    // "shot" 卡片（item.artifactType 已能直接给出 cover.image）。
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
