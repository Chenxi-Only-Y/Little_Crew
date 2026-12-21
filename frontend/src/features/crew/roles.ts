export interface CrewRole {
  id: string; title: string; department: string; summary: string;
  requires?: string[]; optionalInputs?: string[]; manyInputs?: string[]; produces?: string[]; llmConfigurable?: boolean;
}

export type TextModel = { id: string; title: string; provider?: string; menuTitle?: string; configured: boolean };

export const producerTitle = "制片主任";

// 离线名册与后端职位契约同步。
const fallbackRoles: CrewRole[] = [
  { id: "screenwriter", title: "编剧", department: "剧本", summary: "把故事写成可拍的剧本，整理场次、动作和对白。" },
  { id: "script_planner", title: "剧本策划", department: "剧本", summary: "检查草稿的剧情结构和文风，汇总成一份策划意见交给编剧定稿。" },
  { id: "producer", title: producerTitle, department: "制片", summary: "定本集拍摄方案（基调/节奏/每场镜头预算）与拍摄排期。" },
  { id: "production_designer", title: "美术指导", department: "美术", summary: "确定整体视觉风格和色彩，统一角色与场景的美术基调。" },
  { id: "scene_designer", title: "场景设计师", department: "美术", summary: "为每场戏设计空间、材质和道具，整理场景设定。" },
  { id: "character_designer", title: "角色设计师", department: "美术", summary: "设计角色的外貌、服装和造型，整理设定与参考图。" },
  { id: "prop_designer", title: "道具设计师", department: "美术", summary: "为剧情中的独立道具确定造型、材质和使用状态，交付可复用的参考图。" },
  { id: "storyboard_artist", title: "分镜师", department: "制作", summary: "用镜头表规划景别、动作、运镜和时长。" },
  { id: "previs", title: "白模预演师", department: "画面", summary: "按镜头表建立白模场景、演员走位与摄影机轨迹。" },
  { id: "first_frame_designer", title: "首帧设计师", department: "画面", summary: "从本集镜头表选取一镜，生成或采用该镜的首帧。" },
  { id: "camera_operator", title: "摄影师", department: "画面", summary: "根据镜头表与提示词生成视频，也可使用首帧或参考素材。" },
  { id: "gaffer", title: "灯光师", department: "画面", summary: "为场景和镜头安排光位、明暗和光色。" },
  { id: "dialogue_editor", title: "对白剪辑师", department: "声音", summary: "安排台词、停顿和配音时序，交付对白音轨。" },
  { id: "composer", title: "作曲师", department: "声音", summary: "根据镜头节奏和情绪制作配乐。" },
  { id: "post_production", title: "后期统筹", department: "制作", summary: "规划剪辑节奏、音画衔接和调色，交付后期方案。" },
  { id: "film_editor", title: "剪辑师", department: "制作", summary: "将镜头与音轨按时间线合成为成片。" },
  { id: "cover_designer", title: "封面设计师", department: "制作", summary: "挑选或生成封面图。" },
  { id: "continuity_supervisor", title: "场记", department: "验收", summary: "检查跨镜连续性并记录问题。" },
  { id: "technical_reviewer", title: "合成前检查员", department: "验收", summary: "独立检查待合成的镜头文件及其版本。" },
  { id: "compliance_officer", title: "版权与合规", department: "制作", summary: "核对素材授权、署名和交付标识，记录合规问题。" },
  { id: "review_board", title: "审片", department: "验收", summary: "检查画面与叙事质量，给出审片结论和返工意见。" },
];

// Offline catalog snapshot of the default backend roster.
const groups: Record<string, [string, string, string]> = {
  producer: ["制片组", "script.final", "episode.plan production.schedule"],
  screenwriter: ["编剧组", "source.novel", "script.draft script.final"],
  script_planner: ["编剧组", "script.draft", "script.planning"],
  production_designer: ["美术组", "script.final", "art.bible"],
  scene_designer: ["美术组", "script.final", "scene.library scene.image"],
  character_designer: ["美术组", "script.final", "character.anchor_set character.sheet"],
  prop_designer: ["美术组", "script.final", "prop.image"],
  storyboard_artist: ["摄影组", "script.final", "shot.list shot.breakdown"],
  previs: ["摄影组", "shot.list", "previs.layouts"],
  first_frame_designer: ["摄影组", "shot.list", "shot.image"],
  gaffer: ["摄影组", "scene.library", "lighting.plan"],
  camera_operator: ["摄影组", "", "shot.video"],
  dialogue_editor: ["录音组", "script.final", "shot.voice"],
  composer: ["录音组", "shot.list", "shot.music"],
  post_production: ["剪辑组", "shot.list script.final", "post.plan"],
  film_editor: ["剪辑组", "shot.video", "episode.master"],
  cover_designer: ["验收组", "shot.image", "cover.image"],
  continuity_supervisor: ["美术组", "", "continuity.report"],
  technical_reviewer: ["验收组", "shot.video", "review.precompose"],
  compliance_officer: ["剪辑组", "episode.master", "compliance.report"],
  review_board: ["验收组", "", "review.verdict"],
};

const textRoles = new Set(["screenwriter", "script_planner", "producer", "production_designer",
  "scene_designer", "storyboard_artist", "previs", "gaffer", "post_production", "review_board"]);

const catalogSnapshot: CrewRole[] = Object.entries(groups).map(([id, [department, requires, produces]]) => {
  const role = fallbackRoles.find(role => role.id === id)!;
  return { ...role, department, llmConfigurable: textRoles.has(role.id), requires: requires.split(" ").filter(Boolean), produces: produces.split(" ") };
});
export const roles = catalogSnapshot;
