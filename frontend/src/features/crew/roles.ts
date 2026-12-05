import type { BoardItem, Position } from "../../shared/workspace";

export interface CrewRole {
  id: string; title: string; department: string; summary: string;
  requires?: string[]; optionalInputs?: string[]; manyInputs?: string[]; produces?: string[]; llmConfigurable?: boolean;
}

export type TextModel = { id: string; title: string; provider?: string; menuTitle?: string; configured: boolean };

export const producerTitle = "制片主任";

// 离线兜底名册（`/v1/crew` 不可用时用）。**必须与后端 14 职位一致**；
// 旧项目的 `dramaturge` / `story_editor` 已随旧画布一起删除（2026-11-23）。
// 2026-11-24 第一批职业合并（17 → 14）：白模预演师并入分镜师、
// 封面设计师并入后期统筹、场记并入审片（质检仍由审片承担）。
const fallbackRoles: CrewRole[] = [
  { id: "screenwriter", title: "编剧", department: "剧本", summary: "把故事写成可拍的剧本，整理场次、动作和对白。" },
  { id: "script_planner", title: "剧本策划", department: "剧本", summary: "检查草稿的剧情结构和文风，汇总成一份策划意见交给编剧定稿。" },
  { id: "producer", title: producerTitle, department: "制片", summary: "定本集拍摄方案（基调/节奏/每场镜头预算）与拍摄排期。" },
  { id: "production_designer", title: "美术指导", department: "美术", summary: "确定整体视觉风格和色彩，统一角色与场景的美术基调。" },
  { id: "scene_designer", title: "场景设计师", department: "美术", summary: "为每场戏设计空间、材质和道具，整理场景设定。" },
  { id: "character_designer", title: "角色设计师", department: "美术", summary: "设计角色的外貌、服装和造型，整理设定与参考图。" },
  { id: "storyboard_artist", title: "分镜师", department: "制作", summary: "用一张镜头表规划本集各镜的景别、动作、运镜和时长；白模预演（原白模预演师）也由它负责。" },
  { id: "first_frame_designer", title: "首帧设计师", department: "画面", summary: "从本集镜头表选取一镜，生成或采用该镜的首帧。" },
  { id: "camera_operator", title: "摄影师", department: "画面", summary: "根据镜头首帧和运镜要求生成视频片段。" },
  { id: "gaffer", title: "灯光师", department: "画面", summary: "为场景和镜头安排光位、明暗和光色。" },
  { id: "audio_engineer", title: "音频师", department: "声音", summary: "整理台词与配音时间，并按情绪和镜头节奏配乐。" },
  { id: "post_production", title: "后期统筹", department: "制作", summary: "规划剪辑节奏、音画衔接和成片合成；封面（原封面设计师）也由它负责。" },
  { id: "compliance_officer", title: "版权与合规", department: "制作", summary: "核对素材授权、署名和交付标识，记录合规问题。" },
  { id: "review_board", title: "审片", department: "验收", summary: "检查镜头表的节奏和叙事覆盖，标出需要返工的镜头；单镜质检与跨镜连贯性（原场记）也由它负责。" },
];

// Offline catalog snapshot of the default backend roster.
const groups: Record<string, [string, string, string]> = {
  producer: ["制片组", "script.final", "episode.plan production.schedule"],
  screenwriter: ["编剧组", "source.novel", "script.draft script.final"],
  script_planner: ["编剧组", "script.draft", "script.planning"],
  production_designer: ["美术组", "script.final", "art.bible"],
  scene_designer: ["美术组", "script.final", "scene.library scene.image"],
  character_designer: ["美术组", "script.final", "character.anchor_set character.sheet"],
  storyboard_artist: ["摄影组", "script.final character.anchor_set scene.library", "shot.list shot.breakdown previs.layouts"],
  first_frame_designer: ["摄影组", "shot.list", "shot.image"],
  gaffer: ["摄影组", "scene.library", "lighting.plan"],
  camera_operator: ["摄影组", "shot.image", "shot.video"],
  audio_engineer: ["录音组", "script.final", "shot.voice shot.music"],
  post_production: ["剪辑组", "shot.list script.final", "post.plan episode.master cover.image"],
  compliance_officer: ["剪辑组", "episode.master", "compliance.report"],
  review_board: ["验收组", "shot.list shot.image shot.video", "review.verdict continuity.report"],
};

const textRoles = new Set(["screenwriter", "script_planner", "producer", "production_designer",
  "scene_designer", "storyboard_artist", "gaffer", "review_board"]);

const catalogSnapshot: CrewRole[] = Object.entries(groups).map(([id, [department, requires, produces]]) => {
  const role = fallbackRoles.find(role => role.id === id)!;
  return { ...role, department, llmConfigurable: textRoles.has(role.id), requires: requires.split(" "), produces: produces.split(" ") };
});
export const roles = catalogSnapshot;

// These inputs enter as runtime context in EpisodeRunner rather than through AgentSpec.requires.
const runtimeInputs: Record<string, string[]> = {
  director: ["episode.brief"],
  storyboard_artist: ["episode.plan", "art.bible", "lighting.plan"],
  first_frame_designer: ["shot.ir", "previs.layouts"],
  // 封面已并入后期统筹（生成模式要用角色/美术设定做参考图）。
  post_production: ["character.anchor_set", "art.bible"],
};

// The actual episode review consumes the shot list and the compliance handler
// reads image paths and registered delivery metadata rather than a video port.
const runtimeRequiredInputs: Record<string, string[]> = {
  review_board: ["shot.list"],
  compliance_officer: ["shot.image", "delivery.meta"],
};

export function episodeCanvasRoles(catalog: CrewRole[] = roles) {
  const provided = new Map(catalog.map(role => [role.id, role]));
  const ordered = roles.map(fallback => ({ ...fallback, ...provided.get(fallback.id),
    ...(fallback.id === "producer" ? { title: producerTitle, requires: fallback.requires } : {}),
    department: fallback.department, summary: fallback.summary }));
  const additional = catalog.filter(role => role.id !== "showrunner" && !Object.hasOwn(groups, role.id));
  return [...ordered, ...additional].map<CrewRole>(role => ({ ...role,
    requires: runtimeRequiredInputs[role.id] ?? role.requires,
    optionalInputs: [...new Set([...(role.optionalInputs || []), ...(runtimeInputs[role.id] || [])])],
  }));
}

export function roleItem(role: CrewRole, position: Position): BoardItem {
  return { id: `crew:${role.id}`, roleId: role.id, title: role.title, label: role.department,
    position, kind: "crew", status: "waiting", description: role.summary };
}

const attachedOperations: Record<string, ReadonlyArray<{ title: string; detail: string; artifact?: { type: string; label: string } }>> = {
  screenwriter: [{ title: "剧本返工与定稿", detail: "根据剧本策划的结构和文风意见修改，再交出终稿。" }],
  storyboard_artist: [
    { title: "镜头表定稿", detail: "根据审片意见处理选镜和局部返工，交出定稿镜头表。" },
    { title: "白模预演", detail: "白模预演师已并入分镜师：按镜头判断机位与站位，交 Blender 出白模。",
      artifact: { type: "previs.layouts", label: "白模布局" } },
  ],
  first_frame_designer: [{ title: "镜头首帧", detail: "从镜头表选择指定镜头，结合资产和预演生成首帧。",
    artifact: { type: "shot.image", label: "镜头首帧" } }],
  scene_designer: [{ title: "逐场终稿概念图", detail: "启用时，后台使用场景库与选定镜头为场次出图。",
    artifact: { type: "scene.image", label: "场景参考图 · 渲染" } }],
  post_production: [{ title: "封面（选帧/生成）", detail: "封面设计师已并入后期统筹：从候选镜头选帧，或按设定生成海报。",
    artifact: { type: "cover.image", label: "封面图" } }],
  review_board: [{ title: "单镜质检 + 跨镜连贯性", detail: "场记并入审片：视觉闸启用时优先调用审片看图，并做跨镜连贯性审计；结果进质检/连续性报告。" }],
};

export function roleOperations(roleId?: string) {
  return roleId ? attachedOperations[roleId] : undefined;
}
