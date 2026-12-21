import { readJson, type SeriesProfile } from "../../shared/api/client";
import { enginePlanStorageKey, type EnginePlanRequest } from "./enginePlan";

export type StorySource = { id: string; code: string; season: string; title: string; script: string; theme?: string };
export type StoryEvent = { pending?: boolean; kind: string; actor: string; fact: string; start: string; end: string; payoff: string };
export type StoryDetails = { goal: string; turn: string; relations: string; endingState: string };
export type StoryEpisode = Omit<StorySource, "script"> & {
  approved: boolean; detail: StoryDetails; previous?: StoryDetails;
  index: { cast: string[]; places: string[]; scenes: number; length: number;
    segments: { start: number; end: number; excerpt: string }[] };
};
export type WorkFacts = { theme: string; world: string; cast: string; visual: string; sound: string; ending: string };
export type StoryEdge = { id:string; mode:string; subject:string; relation:string; object:string;
  holder:string; start:string; end:string; causes:string[]; pending?:boolean };
export type StoryBook = {
  graph?:StoryEdge[];
  version: number; globalInfo: WorkFacts; episodes: StoryEpisode[]; events: StoryEvent[];
  seasons: Record<string,string>; styleId: string; voiceIds: string[];
  proposals: Record<string,{ end: string; holdings?: string; light?: string; planHash: string }>;
  history: { version: number; episodes: string[] }[];
};
export type Impact = { id: string; code: string; season: string; products: string[] };
export type StoryResponse = { book: StoryBook; warnings?: string[]; impact?: Impact[]; profiles?: SeriesProfile[] };
export type StoryEntry = { id: string; code: string; seasonId?: string; title?: string; script?: string };

export function storySource(entry: StoryEntry, current?: EnginePlanRequest): StorySource {
  const saved = current ?? JSON.parse(localStorage.getItem(enginePlanStorageKey(entry.id)) ?? "null")?.request;
  const script = saved?.script ?? entry.script ?? "";
  return { id: entry.id, code: entry.code, title: entry.title ?? "", season: entry.seasonId ?? "S01", script,
    theme: saved?.sharedBrief ? entry.title : undefined };
}

export function storyRequest<T = StoryResponse>(seriesKey: string, action: string, fields: object = {}, signal?: AbortSignal) {
  return readJson<T>("/v1/story-bible", { method: "POST", signal,
    headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" },
    body: JSON.stringify({ ...fields, seriesKey, action }) });
}

export function passages(sources: StorySource[]) {
  return sources.flatMap(item => {
    const text = item.script.trim();
    const parts = [];
    for (let i = 0; i < text.length;) {
      let end = Math.min(text.length, i + 10000);
      if (end < text.length) {
        const split = Math.max(text.lastIndexOf("\n", end - 1), text.lastIndexOf("。", end - 1));
        if (split - i > 7000) end = split + 1;
        else if (/[\uD800-\uDBFF]/.test(text[end - 1])) end--;
      }
      parts.push({ code: item.code, start: i, end, text: text.slice(i, end) });
      i = end;
    }
    return parts;
  });
}

type Analysis = { graph?:StoryEdge[]; globalInfo: WorkFacts; seasonGoal: string; episodes: (Partial<StoryDetails> & { code: string })[]; events: StoryEvent[] };

export async function analyzeSeason(seriesKey: string, model: string, sources: StorySource[], signal: AbortSignal,
  progress: (message: string) => void) {
  const parts = passages(sources);
  const summaries = [];
  for (const [i, part] of parts.entries()) {
    progress(`正在阅读 ${part.code} · ${i+1}/${parts.length}`);
    const result = await storyRequest<{summary: string}>(seriesKey, "analyze",
      { model, confirmModelUse: true, unit: "passage", source: part.text }, signal);
    if (!result.summary?.trim()) throw new Error(`${part.code} 未返回可用摘要，已停止。`);
    summaries.push({ code: part.code, start: part.start, end: part.end, summary: result.summary });
  }
  progress("正在核对主线、人物和伏笔");
  return storyRequest<Analysis>(seriesKey, "analyze", {
    model, confirmModelUse: true, unit: "work", source: JSON.stringify(summaries),
  }, signal);
}
