import type { Board } from "../../shared/workspace";

// 兼容已经保存的项目模板。
export type WorkflowTemplate = "engine" | "engine-storyboard" | "engine-visual" |
  "blank" | "blank-nodes" | "node-workflow" | "camera-workflow" | "scene-storyboard-nodes" |
  "shotlist-review-nodes" | "crew-node-episode-planning" | "shot-review" | "scene-storyboard" | "shotlist-review";

export function enginePreset(template?: WorkflowTemplate): NonNullable<Board["engineWorkflow"]> {
  switch (template) {
    case "engine-visual":
      return "visual";
    case "engine-storyboard":
    case "scene-storyboard":
    case "scene-storyboard-nodes":
    case "shotlist-review":
    case "shotlist-review-nodes":
    case "shot-review":
      return "storyboard";
    default:
      return "episode";
  }
}
