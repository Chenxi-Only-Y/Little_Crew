import type { BoardItem, Position } from "../../shared/workspace";
import { workflowContracts } from "../canvas/workflowContracts";

export interface CrewRole {
  id: string; title: string; department: string; summary: string;
  requires?: string[]; optionalInputs?: string[]; manyInputs?: string[]; produces?: string[]; llmConfigurable?: boolean; executionChannel?: boolean;
}

export type TextModel = { id: string; title: string; configured: boolean };

export const directorAssistantTitle = "导演助理";

export function currentRoleTitle(roleId: string | undefined, title: string): string {
  if (roleId === "director" && /^导演(?: \d{2,})?$/.test(title)) {
    return directorAssistantTitle + title.slice("导演".length);
  }
  return title;
}

const fallbackRoles: CrewRole[] = [
  { id: "screenwriter", title: "编剧", department: "剧本", summary: "把故事写成可拍的剧本，整理场次、动作和对白。" },
  { id: "dramaturge", title: "剧本顾问", department: "剧本", summary: "检查剧情结构和场次衔接，提出剧本修改意见。" },
  { id: "story_editor", title: "文学策划", department: "剧本", summary: "梳理叙述口吻和对白风格，为定稿提供文风要求。" },
  { id: "script_planner", title: "剧本策划", department: "剧本", summary: "检查草稿的剧情结构和文风，汇总成一份策划意见交给编剧定稿。" },
  { id: "director", title: directorAssistantTitle, department: "制作", summary: "根据终稿剧本拟定每场的镜头预算、节奏和拍摄重点。" },
  { id: "production_designer", title: "美术指导", department: "美术", summary: "确定整体视觉风格和色彩，统一角色与场景的美术基调。" },
  { id: "scene_designer", title: "场景设计师", department: "美术", summary: "为每场戏设计空间、材质和道具，整理场景设定。" },
  { id: "character_designer", title: "角色设计师", department: "美术", summary: "设计角色的外貌、服装和造型，整理设定与参考图。" },
  { id: "continuity_supervisor", title: "场记", department: "美术", summary: "检查单镜画面的问题，以及跨镜头的人物和道具是否连贯。" },
  { id: "storyboard_artist", title: "分镜师", department: "制作", summary: "用一张镜头表规划本集各镜的景别、动作、运镜和时长。" },
  { id: "first_frame_designer", title: "首帧设计师", department: "画面", summary: "从本集镜头表选取一镜，生成或采用该镜的首帧。" },
  { id: "camera_operator", title: "摄影师", department: "画面", summary: "根据镜头首帧和运镜要求生成视频片段。" },
  { id: "previs", title: "白模预演师", department: "画面", summary: "用简化的三维场景预演机位、构图和人物站位。" },
  { id: "gaffer", title: "灯光师", department: "画面", summary: "为场景和镜头安排光位、明暗和光色。" },
  { id: "dialogue_editor", title: "对白剪辑", department: "声音", summary: "整理台词和配音时间，让对白与镜头对齐。" },
  { id: "composer", title: "作曲", department: "声音", summary: "根据剧情情绪和镜头节奏安排背景音乐。" },
  { id: "post_production", title: "后期统筹", department: "制作", summary: "规划剪辑节奏、音画衔接和成片合成。" },
  { id: "line_producer", title: "制片主任", department: "制作", summary: "安排镜头的制作顺序、时间和所需资源。" },
  { id: "compliance_officer", title: "版权与合规", department: "制作", summary: "核对素材授权、署名和交付标识，记录合规问题。" },
  { id: "review_board", title: "审片", department: "验收", summary: "检查镜头表的节奏和叙事覆盖，标出需要返工的镜头。" },
  { id: "cover_designer", title: "封面设计师", department: "验收", summary: "从候选镜头挑选封面，按需生成封面图。" },
];

// Offline catalog snapshot of the default backend roster.
const groups: Record<string, [string, string, string]> = {
  director: ["导演组", "script.final", "episode.plan"],
  screenwriter: ["编剧组", "source.novel", "script.draft script.final"],
  dramaturge: ["编剧组", "script.draft", "script.critique"],
  story_editor: ["编剧组", "script.draft", "style.guard"],
  script_planner: ["编剧组", "script.draft", "script.planning"],
  production_designer: ["美术组", "script.final", "art.bible"],
  scene_designer: ["美术组", "script.final", "scene.library"],
  character_designer: ["美术组", "script.final", "character.anchor_set character.sheet"],
  continuity_supervisor: ["美术组", "character.anchor_set shot.image", "continuity.report continuity.sheet qc.report"],
  previs: ["摄影组", "shot.list script.final", "previs.layouts"],
  storyboard_artist: ["摄影组", "script.final character.anchor_set scene.library", "shot.list shot.breakdown"],
  first_frame_designer: ["摄影组", "shot.list", "shot.image"],
  gaffer: ["摄影组", "scene.library", "lighting.plan"],
  camera_operator: ["摄影组", "shot.image", "shot.video"],
  dialogue_editor: ["录音组", "script.final", "shot.voice"],
  composer: ["录音组", "shot.list", "shot.music"],
  post_production: ["剪辑组", "shot.list script.final", "post.plan"],
  line_producer: ["剪辑组", "shot.list", "production.schedule"],
  compliance_officer: ["剪辑组", "episode.master", "compliance.report"],
  review_board: ["审片组", "shot.list", "review.verdict"],
  cover_designer: ["审片组", "shot.image", "cover.image"],
};

const textRoles = new Set(["screenwriter", "dramaturge", "story_editor", "script_planner", "director", "production_designer",
  "scene_designer", "storyboard_artist", "previs", "gaffer", "line_producer", "review_board"]);

const catalogSnapshot: CrewRole[] = Object.entries(groups).map(([id, [department, requires, produces]]) => {
  const role = fallbackRoles.find(role => role.id === id)!;
  return { ...role, department, llmConfigurable: textRoles.has(role.id), requires: requires.split(" "), produces: produces.split(" ") };
});
export const roles = catalogSnapshot.filter(role => !workflowContracts[role.id]?.legacyRole);
export const legacyReviewRoles = catalogSnapshot.filter(role => workflowContracts[role.id]?.legacyRole);

const channels: CrewRole[] = [
  { id: "workflow_script_finalize", title: "剧本定稿", department: "执行通道", executionChannel: true,
    requires: ["script.draft"], optionalInputs: ["script.planning", "script.critique", "style.guard"], produces: ["script.final"],
    summary: "使用审读意见和文风约束完成剧本返工，对应单集剧本闭环。" },
  { id: "workflow_shot_finalize", title: "镜头表定稿", department: "执行通道", executionChannel: true,
    requires: ["shot.list"], optionalInputs: ["review.verdict"], produces: ["shot.list"],
    summary: "汇总选镜和审片意见，按条件局部返工，交出后续使用的镜头表版本。" },
  { id: "workflow_ir", title: "镜头施工单（IR）", department: "执行通道", executionChannel: true,
    requires: ["shot.list"], optionalInputs: ["art.bible", "scene.library", "character.anchor_set", "camera.parameters", "outfits.selection"],
    produces: ["shot.ir"], summary: "给每个镜头注入场景卡、角色锚点、相机参数与造型版本，生成统一施工单。" },
  { id: "workflow_render", title: "首帧渲染", department: "执行通道", executionChannel: true,
    requires: ["shot.ir"], optionalInputs: ["previs.layouts"],
    produces: ["shot.image"], summary: "用本地或云端渲染通道生成首帧，按需使用预演布局。" },
  { id: "workflow_hard_gate", title: "硬规则门禁", department: "执行通道", executionChannel: true,
    requires: ["shot.image", "shot.ir"], produces: ["render.gate.report"],
    summary: "检查分辨率、镜头覆盖、配额和产物约束。" },
  { id: "workflow_vision_gate", title: "视觉闸", department: "执行通道", executionChannel: true,
    requires: ["shot.image", "render.gate.report"], optionalInputs: ["qc.report"], produces: ["vision.gate.report"],
    summary: "检查画面崩坏和主体等问题，并记录通过或返工结果。" },
  { id: "workflow_concepts", title: "逐场概念图生成", department: "执行通道", executionChannel: true,
    requires: ["scene.library"], optionalInputs: ["shot.list"], produces: ["scene.image"], summary: "按需生成选定场次的终稿概念图。" },
  { id: "workflow_assembly", title: "成片合成", department: "执行通道", executionChannel: true,
    optionalInputs: ["shot.image", "shot.video", "shot.voice", "shot.music"], produces: ["episode.master"],
    summary: "使用首帧或镜头视频做画面，按需要加入对白和音乐。" },
  { id: "workflow_delivery_meta", title: "交付标识与登记", department: "执行通道", executionChannel: true,
    optionalInputs: ["episode.master", "shot.image"], produces: ["delivery.meta"],
    summary: "登记本次交付的素材、模型、署名和标识信息，交给合规检查。" },
  { id: "workflow_delivery", title: "交付归档", department: "执行通道", executionChannel: true,
    optionalInputs: ["episode.master", "cover.image", "compliance.report", "review.verdict", "continuity.report", "production.schedule",
      "vision.gate.report", "qc.report", "render.gate.report", "post.plan", "delivery.meta"],
    produces: ["delivery.evidence"], summary: "归集成片、封面、审片、合规和制作记录。" },
];

// These inputs enter as runtime context in EpisodeRunner rather than through AgentSpec.requires.
const runtimeInputs: Record<string, string[]> = {
  director: ["episode.brief"],
  storyboard_artist: ["episode.plan", "art.bible", "lighting.plan"],
  first_frame_designer: ["shot.ir", "previs.layouts"],
  cover_designer: ["character.anchor_set", "art.bible"],
};

// The actual episode review consumes the shot list and the compliance handler
// reads image paths and registered delivery metadata rather than a video port.
const runtimeRequiredInputs: Record<string, string[]> = {
  review_board: ["shot.list"],
  compliance_officer: ["shot.image", "delivery.meta"],
};

export function episodeCanvasRoles(catalog: CrewRole[] = roles, legacy = false) {
  const provided = new Map(catalog.map(role => [role.id, role]));
  const ordered = (legacy ? [...roles, ...legacyReviewRoles] : roles).map(fallback => ({ ...fallback, ...provided.get(fallback.id),
    ...(fallback.id === "director" ? { title: directorAssistantTitle, requires: fallback.requires } : {}),
    department: fallback.department, summary: fallback.summary }));
  const additional = catalog.filter(role => role.id !== "showrunner" && !Object.hasOwn(groups, role.id));
  const members = [...ordered, ...additional].map<CrewRole>(role => ({ ...role,
    requires: runtimeRequiredInputs[role.id] ?? role.requires,
    optionalInputs: [...new Set([...(role.optionalInputs || []), ...(runtimeInputs[role.id] || [])])],
  }));
  return [...members, ...channels];
}

export function roleItem(role: CrewRole, position: Position): BoardItem {
  return { id: `crew:${role.id}`, roleId: role.id, title: role.title, label: role.department,
    position, kind: "crew", status: "waiting", description: role.summary, executionChannel: role.executionChannel };
}

const attachedOperations: Record<string, ReadonlyArray<{ title: string; detail: string; artifact?: { type: string; label: string } }>> = {
  screenwriter: [{ title: "剧本返工与定稿", detail: "根据剧本策划的结构和文风意见修改，再交出终稿。" }],
  storyboard_artist: [
    { title: "镜头表定稿", detail: "根据审片意见处理选镜和局部返工，交出定稿镜头表。" },
  ],
  first_frame_designer: [{ title: "镜头首帧", detail: "从镜头表选择指定镜头，结合资产和预演生成首帧。",
    artifact: { type: "shot.image", label: "镜头首帧" } }],
  scene_designer: [{ title: "逐场终稿概念图", detail: "启用时，后台使用场景库与选定镜头为场次出图。",
    artifact: { type: "scene.image", label: "场景概念图 · 渲染" } }],
  continuity_supervisor: [{ title: "单镜视觉质检", detail: "视觉闸启用时优先调用场记看图，结果进入质检报告。" }],
};

export function roleOperations(roleId?: string) {
  return roleId ? attachedOperations[roleId] : undefined;
}
