import { roleItem, roles } from "../../features/crew/roles";
import type { Board } from "../../shared/workspace";
import { artifactCard } from "../../features/canvas/graphDraft";
import { completeEpisodeGraph } from "./episodeWorkflow";
import { cameraWorkflowExample, workflowExample, workflowRoleCard, workflowScriptCard } from "../../features/canvas/nodeWorkflow";
import { episodeNodeTemplate } from "./episodeNodeTemplate";

export const workflowTemplates = [
  { id: "blank-nodes", title: "空白画布", description: "从零开始，双击画布添加职业。" },
  { id: "node-workflow", title: "节点工作流 · 试用", description: "两条独立分支，同职业可以并列，按连线执行。" },
  { id: "camera-workflow", title: "摄影工作流 · 本地视频", description: "两份首帧接入独立的摄影师节点，各自生成一段视频。" },
  { id: "scene-storyboard-nodes", title: "场景与分镜", description: "从终稿剧本展开场景和角色设定，汇入分镜师。" },
  { id: "shotlist-review-nodes", title: "分镜与审片", description: "由分镜师交出镜头表，再由审片检查分镜。" },
  { id: "crew-node-episode-planning", title: "完整单集 · 19 职业", description: "剧本策划检查结构与文风。一张镜头表供多个首帧设计师取镜。" },
] as const;

export type WorkflowTemplate = typeof workflowTemplates[number]["id"] | "blank" | "crew-episode" | "complete-episode" |
  "shot-review" | "scene-storyboard" | "shotlist-review" | "crew-node-episode" | "crew-node-episode-frames";

const templateRole = (id: string, x: number, y: number) => roleItem(roles.find(role => role.id === id)!, { x, y });

export function templateGraph(id?: WorkflowTemplate): Pick<Board, "items" | "edges" | "sections" | "nodeWorkflow"> {
  if (id === "node-workflow") return workflowExample();
  if (id === "camera-workflow") return cameraWorkflowExample();
  if (id === "crew-node-episode") return episodeNodeTemplate(false, false);
  if (id === "crew-node-episode-frames") return episodeNodeTemplate(true, false);
  if (id === "crew-node-episode-planning") return episodeNodeTemplate();
  if (id === "blank-nodes") return { items: [], edges: [], nodeWorkflow: true };
  if (id === "scene-storyboard-nodes" || id === "shotlist-review-nodes") {
    const scenePreset = id === "scene-storyboard-nodes";
    const script = workflowScriptCard("script", { x: 40, y: 185 });
    const board = workflowRoleCard("storyboard_artist", "shots", { x: scenePreset ? 610 : 340, y: 185 });
    const stages = scenePreset
      ? [workflowRoleCard("scene_designer", "scenes", { x: 325, y: 70 }),
        workflowRoleCard("character_designer", "characters", { x: 325, y: 290 })]
      : [workflowRoleCard("review_board", "review", { x: 640, y: 185 })];
    const paths = scenePreset
      ? [["script", "scenes"], ["script", "characters"], ["script", "shots"], ["scenes", "shots"], ["characters", "shots"]]
      : [["script", "shots"], ["shots", "review"]];
    return { nodeWorkflow: true, items: [script, board, ...stages], edges: paths.map(([from, to]) => ({ from, to, editable: true })) };
  }
  if (id === "crew-episode") return completeEpisodeGraph();
  if (id === "complete-episode") return completeEpisodeGraph(true);
  if (id === "scene-storyboard") return {
    items: [templateRole("screenwriter", 30, 210), templateRole("scene_designer", 485, 75),
      templateRole("character_designer", 485, 345), templateRole("storyboard_artist", 980, 210),
      artifactCard("product:template-script", "script.final", { x: 245, y: 190 }, "crew:screenwriter"),
      artifactCard("product:template-scenes", "scene.library", { x: 720, y: 65 }, "crew:scene_designer"),
      artifactCard("product:template-characters", "character.anchor_set", { x: 700, y: 335 }, "crew:character_designer"),
      { ...artifactCard("product:template-character-sheet", "character.sheet", { x: 700, y: 335 }, "crew:character_designer"),
        groupWith: "product:template-characters" },
      { ...artifactCard("product:template-scene-image", "scene.image", { x: 720, y: 65 }, "crew:scene_designer"),
        groupWith: "product:template-scenes" }],
    edges: [
      { from: "crew:screenwriter", to: "product:template-script", label: "script.final" },
      { from: "crew:scene_designer", to: "product:template-scenes", label: "scene.library" },
      { from: "crew:character_designer", to: "product:template-characters", label: "character.anchor_set" },
      { from: "crew:character_designer", to: "product:template-character-sheet", label: "character.sheet" },
      { from: "crew:scene_designer", to: "product:template-scene-image", label: "scene.image" },
      { from: "product:template-script", to: "crew:scene_designer", label: "script.final", editable: true },
      { from: "product:template-script", to: "crew:character_designer", label: "script.final", editable: true },
      { from: "product:template-script", to: "crew:storyboard_artist", label: "script.final", editable: true },
      { from: "product:template-scenes", to: "crew:storyboard_artist", label: "scene.library", editable: true },
      { from: "product:template-characters", to: "crew:storyboard_artist", label: "character.anchor_set", editable: true },
    ],
  };
  if (id === "shotlist-review") return {
    items: [artifactCard("product:template-script", "script.final", { x: 30, y: 175 }),
      templateRole("storyboard_artist", 250, 195),
      artifactCard("product:template-shot-list", "shot.list", { x: 465, y: 175 }, "crew:storyboard_artist"),
      templateRole("review_board", 685, 195),
      artifactCard("product:template-review", "review.verdict", { x: 900, y: 175 }, "crew:review_board")],
    edges: [
      { from: "product:template-script", to: "crew:storyboard_artist", label: "script.final", editable: true },
      { from: "crew:storyboard_artist", to: "product:template-shot-list", label: "shot.list" },
      { from: "product:template-shot-list", to: "crew:review_board", label: "shot.list", editable: true },
      { from: "crew:review_board", to: "product:template-review", label: "review.verdict" },
    ],
  };
  if (id === "shot-review") return {
    items: [templateRole("storyboard_artist", 40, 195), {
      id: "product:template-first-frame", ownerId: "crew:storyboard_artist", kind: "shot", title: "镜头首帧 01",
      label: "镜头首帧", artifactType: "shot.image", status: "waiting", position: { x: 305, y: 145 },
    }, { ...templateRole("review_board", 650, 195), requiredInputs: ["shot.image"], optionalInputs: ["shot.video"] }],
    edges: [
      { from: "crew:storyboard_artist", to: "product:template-first-frame", label: "镜头首帧" },
      { from: "product:template-first-frame", to: "crew:review_board", label: "shot.image", editable: true },
    ],
  };
  return { items: [], edges: [] };
}
