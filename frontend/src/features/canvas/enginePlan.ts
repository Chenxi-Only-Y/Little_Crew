import catalog from "../../../../contracts/engines.json" with { type: "json" };
import { readJson } from "../../shared/api/client";
import type { Board, BoardEdge, Position } from "../../shared/workspace";

export type VisualBible = { stylePreset?: string; lighting?: string; colorPreset?: string };

export type SceneBinding = {
  id: string; occurrenceId: string; location: string; version: number; time: string; weather: string;
};

export type EnginePlanRequest = {
  script: string; episodeId: string; style: string; pace: string; shotCount?: number; voice: boolean; products?: string[];
  visualBible?: VisualBible; workspaceRoot?: string;
  shotMode?: "storyboard"; shotLayout?: ShotIdentity[]; shotLayoutBasis?: string; preserveScript?: boolean;
  scriptMode?: "auto" | "direct" | "review" | "revise";
  videoInput?: "auto" | "text" | "smart"; videoModel?: string; pairShots?: boolean;
  productionSeconds?: number;
  sharedBrief?: string;
  productionCarry?: {
    episode: string; planHash: string; end: string; script: string; facts: string; holdings: string;
    cast: string; places: string; light: string; hash: string; props?: PropIdentity[];
  };
  episodeArc?: { previous: string; next: string };
  frameDefaults?: { imageService?: string; visionModel?: string; comfyInput?: "layout" };
  productionSceneTarget?: number;
  productionShotTarget?: number;
  productionScenes?: Array<{ id: string; index?: number; heading: string; text: string; characters?: string[] }>;
  characterRoster?: string[];
  sceneContinuity?: boolean;
  sceneOrigin?: string;
  sceneVersions?: Record<string, number>;
  sceneOverrides?: Record<string, Pick<SceneBinding, "id" | "version" | "time" | "weather">>;
  manual?: boolean; additions?: Array<{ id: string; artifact: string; position: Position; freeCreation?: true; durationSec?: number; shotNumber?: number; shotId?: string }>;
  links?: Array<{ from: string; to: string }>;
  excludedLinks?: Array<{ from: string; to: string }>;
  excludedNodes?: string[];
  productOverrides?: Record<string, { artifact: string; freeCreation?: true; shotNumber?: number; shotId?: string }>;
};

export type EpisodeScript = { title: string; script: string; sceneCount: number };

type PropIdentity = { propId: string; prop: string };
type ShotIdentity = { id: string; sceneId: string; signature: string; durationSec?: number; pairBefore?: string; props?: PropIdentity[]; characters?: string[] };
export type EngineNode = {
  videoStrategy?: { method: "text" | "frame"; need: string; reason: string; acceptsMotion: boolean; notice?: string; splitSec?: number };
  freeCreation?: true;
  pairedShot?: ShotIdentity;
  savedSeconds?: number;
  pairReason?: string;
  soloReason?: string;
  visualBible?: VisualBible;
  id: string; engine: string; artifact: string; title: string; scope: string; target: string;
  position: Position; params: { prompt?: string; text?: string; shotNumber?: number; videoInput?: "auto" | "text"; videoModel?: string };
  source?: string; seconds?: number; scene?: number; sceneBinding?: SceneBinding; shotIdentity?: ShotIdentity; prop?: PropIdentity;
};

export type EnginePlan = {
  episodeId: string;
  version: string; hash: string; nodes: EngineNode[]; edges: BoardEdge[]; shotCount: number; sceneCount: number; characters: string[];
  shotMode?: "storyboard"; shotLayout?: ShotIdentity[]; awaitingStoryboard?: boolean; storyboardBasis?: string;
  sceneBindings?: SceneBinding[];
  scriptDecision?: { mode: "direct" | "review" | "revise"; reason: string };
};

export const defaultProducts: string[] = [...catalog.defaultProducts, ...catalog.storyboardDefaultExtras];
export function plannedProducts(request?: EnginePlanRequest) {
  return request?.products ?? (request?.videoInput === "text"
    ? defaultProducts.filter(product => product !== "shot.image") : defaultProducts);
}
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
