import { artifactCard } from "../../features/canvas/graphDraft";
import { episodeCanvasRoles, roleItem } from "../../features/crew/roles";
import type { Board, BoardEdge, BoardItem } from "../../shared/workspace";

type StepPlacement = [roleId: string, x: number, y: number];
const steps: StepPlacement[] = [
  ["screenwriter", 230, 378], ["dramaturge", 660, 150], ["story_editor", 660, 595],
  ["workflow_script_finalize", 1070, 378],
  ["director", 1530, 110], ["production_designer", 1530, 250], ["scene_designer", 1530, 399],
  ["character_designer", 1530, 610], ["dialogue_editor", 1530, 826], ["gaffer", 1950, 282],
  ["storyboard_artist", 2350, 405],
  ["workflow_concepts", 2780, -185], ["previs", 2780, 77], ["line_producer", 2780, 243],
  ["workflow_ir", 3010, 450], ["composer", 2780, 823], ["post_production", 2780, 984],
  ["workflow_render", 3460, 450],
  ["continuity_supervisor", 3920, 8], ["workflow_hard_gate", 3920, 247],
  ["camera_operator", 3920, 494], ["cover_designer", 3920, 818],
  ["review_board", 4365, 8], ["workflow_vision_gate", 4365, 270],
  ["workflow_assembly", 4825, 553], ["compliance_officer", 5370, 395], ["workflow_delivery", 5800, 679],
];

const workflowPositions: Record<string, [x: number, y: number]> = {
  review_board: [2780, 12], workflow_shot_finalize: [3020, 382],
  previs: [3495, 35], line_producer: [3495, 175], workflow_ir: [3470, 505],
  workflow_render: [3910, 460],
  continuity_supervisor: [4445, 27], workflow_hard_gate: [4445, 247],
  camera_operator: [4445, 495], cover_designer: [4445, 815], workflow_concepts: [4445, -374],
  dialogue_editor: [3495, 1114], composer: [3945, 1114], post_production: [4445, 1114],
  workflow_assembly: [4965, 570], workflow_delivery_meta: [5490, 428],
  compliance_officer: [5920, 335], workflow_delivery: [6360, 650],
};

export function completeEpisodeGraph(legacy = false): Pick<Board, "items" | "edges" | "sections"> {
  const catalog = episodeCanvasRoles(undefined, legacy);
  const placements = legacy ? steps : [
    ...steps.filter(([id]) => !["workflow_vision_gate", "dramaturge", "story_editor", "workflow_render"].includes(id)),
    ["script_planner", 660, 120] as StepPlacement,
    ["first_frame_designer", ...workflowPositions.workflow_render] as StepPlacement,
    ["workflow_shot_finalize", ...workflowPositions.workflow_shot_finalize] as StepPlacement,
    ["workflow_delivery_meta", ...workflowPositions.workflow_delivery_meta] as StepPlacement,
  ];
  const items = placements.map(([id, fallbackX, fallbackY]) => {
    const [x, y] = (!legacy && workflowPositions[id]) || [fallbackX, fallbackY];
    return roleItem(catalog.find(role => role.id === id)!, { x, y });
  });
  const stageInputs: Record<string, Pick<BoardItem, "requiredInputs" | "optionalInputs">> = {
    director: { requiredInputs: ["script.final"] },
    ...(legacy ? {
      review_board: { requiredInputs: ["shot.image"], optionalInputs: ["shot.video"] },
      compliance_officer: { requiredInputs: ["episode.master"] },
      workflow_assembly: { optionalInputs: ["shot.image", "shot.video", "shot.voice", "shot.music", "post.plan"] },
    } : {}),
  };
  for (const item of items) {
    Object.assign(item, stageInputs[item.roleId || ""]);
    if (legacy) continue;
    if (item.roleId === "continuity_supervisor") item.description = "视觉闸启用时优先在这里做单镜质检，场记另做跨镜连续性检查。";
    if (item.roleId === "review_board") item.description = "渲染前审文本镜头表，提供可用于局部分镜返工的意见。";
    if (item.roleId === "post_production") item.description = "按终稿和选定镜头生成后期方案，随运行报告留档。";
  }
  const edges: BoardEdge[] = [];

  function handoff(type: string, x: number, y: number, owner: string | undefined, consumers: string[],
    options: { reviewConsumers?: string[]; key?: string; title?: string; groupWith?: string; artifactStage?: "final" } = {}) {
    const id = `product:complete:${options.key ?? type}`;
    const card = artifactCard(id, type, { x, y }, owner ? `crew:${owner}` : undefined);
    if (type === "shot.image") card.title = "镜头首帧";
    if (type === "scene.image") card.title = "逐场终稿概念图";
    if (options.title) card.title = options.title;
    card.groupWith = options.groupWith;
    card.artifactStage = options.artifactStage;
    items.push(card);
    if (card.ownerId) edges.push({ from: card.ownerId, to: id, label: type });
    edges.push(...consumers.map(role => ({ from: id, to: `crew:${role}`, label: type, editable: true })));
    edges.push(...(options.reviewConsumers || []).map(role => ({ from: id, to: `crew:${role}`, label: "审核后继续", editable: true, mode: "after-review" as const })));
  }

  handoff("source.novel", 18, 355, undefined, ["screenwriter"]);
  handoff("script.draft", 446, 356, "screenwriter", [...(legacy ? ["dramaturge", "story_editor"] : ["script_planner"]), "workflow_script_finalize"]);
  if (legacy) {
    handoff("script.critique", 863, 125, "dramaturge", ["workflow_script_finalize"]);
    handoff("style.guard", 863, 570, "story_editor", ["workflow_script_finalize"]);
  } else {
    handoff("script.planning", 863, 100, "script_planner", ["workflow_script_finalize"]);
  }
  handoff("script.final", 1287, 355, "workflow_script_finalize", ["director", "production_designer", "scene_designer",
    "character_designer", "storyboard_artist", "previs", "dialogue_editor", "post_production"]);
  handoff("episode.brief", 1300, 36, undefined, ["director"], { groupWith: "crew:director" });
  handoff("episode.plan", 1740, 80, "director", ["storyboard_artist"]);
  handoff("art.bible", 1740, 226, "production_designer", legacy ? ["workflow_ir"] : ["storyboard_artist", "workflow_ir"]);
  handoff("scene.library", 1740, 375, "scene_designer", ["gaffer", "storyboard_artist", "workflow_ir", "workflow_concepts"]);
  handoff("scene.image", 1740, 375, "scene_designer", [],
    { key: "scene.reference", title: "场景参考图", groupWith: "product:complete:scene.library" });
  handoff("character.anchor_set", 1740, 600, "character_designer", ["storyboard_artist", "workflow_ir", "continuity_supervisor"]);
  handoff("character.sheet", 1740, 600, "character_designer", [], { groupWith: "product:complete:character.anchor_set" });
  handoff("lighting.plan", 2150, 263, "gaffer", ["storyboard_artist"]);
  const frameDesigner = legacy ? "workflow_render" : "first_frame_designer";
  const shotConsumers = ["previs", "line_producer", "workflow_ir", "composer", "post_production", "workflow_concepts",
    ...(legacy ? [] : [frameDesigner])];
  handoff("shot.list", 2560, 380, "storyboard_artist", legacy ? shotConsumers : ["review_board", "workflow_shot_finalize"],
    legacy ? {} : { title: "镜头表 · 初稿" });
  if (!legacy) handoff("shot.list", 3230, 352, "workflow_shot_finalize", shotConsumers,
    { key: "shot.list.final", title: "定稿镜头表", artifactStage: "final" });

  handoff("scene.image", legacy ? 2990 : 4660, legacy ? -217 : -404, "workflow_concepts", [],
    { artifactStage: "final" });
  handoff("previs.layouts", legacy ? 2990 : 3710, legacy ? 58 : 12, "previs", [frameDesigner]);
  handoff("production.schedule", legacy ? 2990 : 3710, legacy ? 222 : 152, "line_producer", ["workflow_delivery"]);
  handoff("camera.parameters", legacy ? 2780 : 3250, 570, undefined, ["workflow_ir"]);
  handoff("outfits.selection", legacy ? 2780 : 3250, 690, undefined, ["workflow_ir"]);
  handoff("shot.ir", legacy ? 3222 : 3680, 425, "workflow_ir", [frameDesigner, "workflow_hard_gate"]);
  handoff("shot.image", legacy ? 3672 : 4120, 389, frameDesigner, ["workflow_hard_gate", "camera_operator",
    "continuity_supervisor", "cover_designer", "workflow_assembly",
    ...(legacy ? ["workflow_vision_gate", "review_board"] : ["workflow_delivery_meta", "compliance_officer"])]);
  handoff("qc.report", legacy ? 4130 : 4660, -20, "continuity_supervisor", [legacy ? "workflow_vision_gate" : "workflow_delivery"]);
  handoff("continuity.report", legacy ? 4130 : 4660, 103, "continuity_supervisor", ["workflow_delivery"],
    { groupWith: "product:complete:qc.report" });
  handoff("render.gate.report", legacy ? 4130 : 4660, 223, "workflow_hard_gate", [legacy ? "workflow_vision_gate" : "workflow_delivery"]);
  if (legacy) handoff("vision.gate.report", 4580, 245, "workflow_vision_gate", ["workflow_delivery"], { reviewConsumers: ["workflow_assembly"] });
  handoff("shot.video", legacy ? 4130 : 4660, 430, "camera_operator", legacy ? ["review_board", "workflow_assembly"] : ["workflow_assembly"]);
  handoff("review.verdict", legacy ? 4580 : 3000, -16, "review_board", legacy ? ["workflow_delivery"] : ["workflow_shot_finalize", "workflow_delivery"]);
  handoff("cover.image", legacy ? 4130 : 4660, 744, "cover_designer", ["workflow_delivery"]);
  handoff("shot.voice", legacy ? 1740 : 3710, legacy ? 801 : 1089, "dialogue_editor", ["workflow_assembly"]);
  handoff("shot.music", legacy ? 2990 : 4160, legacy ? 797 : 1089, "composer", ["workflow_assembly"]);
  handoff("post.plan", legacy ? 2990 : 4660, legacy ? 957 : 1089, "post_production", [legacy ? "workflow_assembly" : "workflow_delivery"]);
  handoff("episode.master", legacy ? 5050 : 5180, 490, "workflow_assembly", [legacy ? "compliance_officer" : "workflow_delivery_meta", "workflow_delivery"]);
  if (!legacy) handoff("delivery.meta", 5700, 400, "workflow_delivery_meta", ["compliance_officer", "workflow_delivery"]);
  handoff("compliance.report", legacy ? 5580 : 6135, legacy ? 370 : 307, "compliance_officer", ["workflow_delivery"]);
  handoff("delivery.evidence", legacy ? 6022 : 6575, 654, "workflow_delivery", []);

  const sections = [
    { title: "剧本", start: 0, end: 1500 },
    { title: "规划与资产", start: 1500, end: 2300 },
    { title: "分镜与施工", start: 2300, end: legacy ? 3450 : 3890 },
    { title: "渲染与验收", start: legacy ? 3450 : 3890, end: legacy ? 4820 : 4960 },
    { title: "合成与交付", start: legacy ? 4820 : 4960, end: Infinity },
  ].map(({ title, start, end }) => ({ title, itemIds: items.filter(item => item.position.x >= start && item.position.x < end).map(item => item.id) }));

  return { items, edges, sections };
}
