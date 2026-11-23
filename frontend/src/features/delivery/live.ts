import { useQuery } from "@tanstack/react-query";
import { artifactUrl, readJson, type BudgetReport, type ConceptReport, type PipelineGraph, type Run } from "../../shared/api/client";

type DeliveredSceneLibrary = { throughLine?: string; scenes: Array<{ sceneId: string; [key: string]: unknown }> };

export function useDelivery(runId?: string, ready?: boolean) {
  return useQuery({
    queryKey: ["delivery", runId],
    enabled: !!runId && !!ready,
    retry: false,
    queryFn: async () => {
      const listing = await readJson<{ files: Array<{ name: string }> }>(`/v1/runs/${encodeURIComponent(runId!)}/artifacts`);
      const names = new Set(listing.files.map(file => file.name));
      function optional<T>(file: string) {
        return names.has(file) ? readJson<T>(artifactUrl(runId!, file)).catch(() => undefined) : Promise.resolve(undefined);
      }
      const [graph, concepts, budget, sceneLibrary] = await Promise.all([
        optional<PipelineGraph>("pipeline.graph.json"),
        optional<ConceptReport>("scene_concepts.json"),
        optional<BudgetReport>("series_budget.json"),
        optional<DeliveredSceneLibrary>("scene.library.json"),
      ]);
      return {
        graph, concepts, budget, sceneLibrary,
        film: names.has("episode.master.mp4") ? artifactUrl(runId!, "episode.master.mp4") : undefined,
        cover: names.has("cover.png") ? artifactUrl(runId!, "cover.png") : undefined,
      };
    },
  });
}

export function displayRun(run: Run) {
  return run.result?.title || run.result?.episodeId || `运行 ${run.runId.slice(0, 8)}`;
}
