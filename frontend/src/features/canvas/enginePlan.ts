import { readJson } from "../../shared/api/client";
import type { Board, BoardEdge, Position } from "../../shared/workspace";

export type VisualBible = { stylePreset?: string; lighting?: string; colorPreset?: string };

export type EnginePlanRequest = {
  script: string; episodeId: string; style: string; pace: string; shotCount?: number; voice: boolean; products?: string[];
  visualBible?: VisualBible; workspaceRoot?: string;
  shotMode?: "storyboard"; shotLayout?: ShotIdentity[]; shotLayoutBasis?: string; preserveScript?: boolean;
  scriptMode?: "auto" | "direct" | "review" | "revise";
  productionSeconds?: number;
  productionSceneTarget?: number;
  productionShotTarget?: number;
  productionScenes?: Array<{ id: string; index?: number; heading: string; text: string; characters?: string[] }>;
  manual?: boolean; additions?: Array<{ id: string; artifact: string; position: Position; shotNumber?: number; shotId?: string }>;
  links?: Array<{ from: string; to: string }>;
  excludedLinks?: Array<{ from: string; to: string }>;
  excludedNodes?: string[];
  productOverrides?: Record<string, { artifact: string; shotNumber?: number; shotId?: string }>;
};

export type EpisodeScript = { title: string; script: string; sceneCount: number };

type PropIdentity = { propId: string; prop: string };
type ShotIdentity = { id: string; sceneId: string; signature: string; props?: PropIdentity[]; characters?: string[] };
export type EngineNode = {
  id: string; engine: string; artifact: string; title: string; scope: string; target: string;
  position: Position; params: { prompt?: string; text?: string; shotNumber?: number };
  source?: string; seconds?: number; scene?: number; shotIdentity?: ShotIdentity; prop?: PropIdentity;
};

export type EnginePlan = {
  version: string; hash: string; nodes: EngineNode[]; edges: BoardEdge[]; shotCount: number; sceneCount: number; characters: string[];
  shotMode?: "storyboard"; shotLayout?: ShotIdentity[]; awaitingStoryboard?: boolean; storyboardBasis?: string;
  scriptDecision?: { mode: "direct" | "review" | "revise"; reason: string };
};

export const defaultProducts = ["script.final", "character.sheet", "character.anchor_set", "scene.library", "scene.image", "prop.image", "shot.list",
  "shot.image", "shot.video", "episode.master", "review.verdict"];
const storyboardProducts = ["script.final", "character.sheet", "scene.library", "shot.list"];

export function initialEnginePlanRequest(episodeId: string, preset?: Board["engineWorkflow"]): EnginePlanRequest {
  return { script: "", episodeId, style: "", pace: "steady", voice: false,
    products: preset === "storyboard" ? storyboardProducts
      : preset === "visual" ? [...storyboardProducts, "scene.image", "shot.image"] : undefined,
  };
}

export function previewEnginePlan(request: EnginePlanRequest) {
  return readJson<EnginePlan>("/v1/engine-plan", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
  });
}

export function previewEpisodeScripts(script: string, episodeCount?: number) {
  return readJson<{ episodes: EpisodeScript[] }>("/v1/director/episodes/preview", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Director": "1" },
    body: JSON.stringify({ script, episodeCount }),
  });
}

export { enginePlanStorageKey } from "../../shared/workspaceStorage";
