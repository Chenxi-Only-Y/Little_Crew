import { workflowFrameCard, workflowRoleCard, workflowStoryCard } from "../../features/canvas/nodeWorkflow";
import { firstFrameDesigner, scriptPlanner } from "../../features/canvas/workflowContracts";
import type { Board } from "../../shared/workspace";

// Place branches in rows so the screenplay and video chains are readable at a glance.
export function episodeNodeTemplate(ownedFrames = true): Pick<Board, "nodeWorkflow" | "items" | "edges" | "sections"> {
  const job = (id: string, role: string, x: number, y: number, output?: string, title?: string) =>
    workflowRoleCard(role, id, { x, y }, title, output);
  const firstFrame = (id: string, y: number, sample: string, shotNumber: number) => {
    const number = String(shotNumber).padStart(2, "0");
    return ownedFrames ? { ...job(id, firstFrameDesigner, 2440, y, "shot.image"),
      title: `首帧设计师 · 镜头 ${number}`, workflowFrame: sample, workflowShotNumber: shotNumber }
      : workflowFrameCard(id, { x: 2440, y }, `首帧 ${number}`, sample);
  };
  // 双维审读（剧情结构 + 文风）已合并成一个「剧本策划」节点；
  // 旧的两节点画法随旧项目一起删除（2026-11-23）。
  const reviews = [job("planning", scriptPlanner, 555, 105)];
  const items = [
    workflowStoryCard("story", { x: 30, y: 265 },
      "[场1] 末班站台\n列车驶进站台。林夏把信递给周远。\n林夏：「你终于到了。」\n周远：「我们上车再说。」\n两人走进车厢。"),
    job("draft", "screenwriter", 295, 265, "script.draft", "编剧 · 草稿"),
    ...reviews,
    job("script", "screenwriter", 820, 265, "script.final", "编剧 · 定稿"),
    job("direction", "producer", 1090, 100, "episode.plan", "制片主任 · 拍摄方案"),
    job("art", "production_designer", 1360, 100),
    job("scenes", "scene_designer", 1620, 100),
    job("characters", "character_designer", 1620, 265),
    job("lights", "gaffer", 1890, 100),
    job("shots", "storyboard_artist", 2160, 265),
    job("previs", "previs", 2440, 100),
    job("schedule", "producer", 2440, 225, "production.schedule", "制片主任 · 排期"),
    job("dialogue", "audio_engineer", 1360, 540, "shot.voice", "音频师 · 配音"),
    job("music", "audio_engineer", 2440, 395, "shot.music", "音频师 · 配乐"),
    firstFrame("frame:a", 570, "demo:a", 1),
    firstFrame("frame:b", 815, "demo:b", 2),
    job("camera:a", "camera_operator", 2730, 570, "shot.video", "摄影师 · 镜头 01"),
    job("camera:b", "camera_operator", 2730, 815, "shot.video", "摄影师 · 镜头 02"),
    job("continuity", "continuity_supervisor", 2730, 225),
    job("cover", "cover_designer", 2730, 100),
    job("master", "post_production", 3040, 570, "episode.master"),
    job("review", "review_board", 3340, 265),
    job("legal", "compliance_officer", 3340, 570),
  ];
  const paths = [
    ["story", "draft"], ["draft", "script"], ...reviews.flatMap(node => [["draft", node.id], [node.id, "script"]]),
    ["script", "direction"], ["script", "art"], ["direction", "art"], ["script", "scenes"], ["art", "scenes"],
    ["script", "characters"], ["scenes", "lights"], ["script", "lights"], ["direction", "lights"],
    ["script", "shots"], ["scenes", "shots"], ["characters", "shots"], ["lights", "shots"], ["direction", "shots"], ["art", "shots"],
    ["shots", "previs"], ["shots", "schedule"], ["script", "dialogue"], ["shots", "music"],
    ["frame:a", "camera:a"], ["frame:b", "camera:b"], ["frame:a", "continuity"], ["frame:b", "continuity"],
    ["characters", "continuity"], ["shots", "continuity"], ["frame:a", "cover"], ["frame:b", "cover"],
    ["camera:a", "master"], ["camera:b", "master"], ["music", "master"], ["master", "review"],
    ["shots", "review"], ["continuity", "review"], ["master", "legal"],
  ];
  if (ownedFrames) paths.push(["shots", "frame:a"], ["shots", "frame:b"], ["previs", "frame:a"], ["previs", "frame:b"]);
  return {
    nodeWorkflow: true, items, edges: paths.map(([from, to]) => ({ from, to, editable: true })),
    sections: [
      { title: "剧本", itemIds: ["story", "draft", ...reviews.map(node => node.id), "script"] },
      { title: "规划与美术", itemIds: ["direction", "art", "scenes", "characters", "lights"] },
      { title: "分镜与拍摄", itemIds: ["shots", "previs", "schedule", "frame:a", "frame:b", "camera:a", "camera:b"] },
      { title: "音画与交付", itemIds: ["dialogue", "music", "continuity", "cover", "master", "review", "legal"] },
    ],
  };
}
