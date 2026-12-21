import { canvasLayoutKey, directorThreadStorageKey, enginePlanStorageKey, projectsStorageKey } from "../../shared/workspaceStorage";
import { readProjects, type SeriesProject } from "./projects";

type BoardArchive = { plan?: object; layout?: object; sessionId?: string };
type Archive = { version: 1; projects: SeriesProject[]; boards: Record<string, BoardArchive> };
const idPattern = /^[A-Za-z0-9_-]{1,72}$/;
const episodeCodePattern = /^[\p{L}\p{N}_-]{1,32}$/u;
const scratchBoard = "workspace-empty";
export const archiveSizeLimit = 12 * 1024 * 1024;

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function item(value: unknown): value is Record<string, unknown> & { id: string; title: string } {
  return object(value) && typeof value.id === "string" && idPattern.test(value.id) &&
    typeof value.title === "string" && value.title.length > 0 && value.title.length <= 250;
}

function saved(key: string): Record<string, unknown> | undefined {
  try {
    const record = JSON.parse(localStorage.getItem(key) ?? "null");
    return object(record) ? record : undefined;
  } catch { return undefined; }
}

export function exportWorkspace(): string {
  const projects = readProjects();
  const ids = new Set([scratchBoard, ...projects.flatMap(project => project.episodes.map(episode => episode.id))]);
  const boards = Object.fromEntries([...ids].flatMap(id => {
    const plan = saved(enginePlanStorageKey(id));
    const layout = saved(canvasLayoutKey(id));
    const sessionId = saved(directorThreadStorageKey(id))?.sessionId;
    if (!plan && !layout && !sessionId) return [];
    return [[id, { plan, layout, sessionId: typeof sessionId === "string" && idPattern.test(sessionId) ? sessionId : undefined }]];
  }));
  return JSON.stringify({ version: 1, projects, boards } satisfies Archive);
}

function parseArchive(text: string): Archive {
  let raw: unknown;
  try { raw = JSON.parse(text); } catch { throw new Error("文件里的工作台备份无法读取。"); }
  if (!object(raw) || raw.version !== 1 || !Array.isArray(raw.projects) || !object(raw.boards)) {
    throw new Error("请选择小剧组导出的工作台备份。");
  }
  const projectIds = new Set<string>();
  const boardIds = new Set([scratchBoard]);
  for (const project of raw.projects) {
    if (!item(project) || !Array.isArray(project.episodes) || projectIds.has(project.id) ||
        (project.style !== undefined && typeof project.style !== "string") ||
        (project.workspaceRoot !== undefined && typeof project.workspaceRoot !== "string") ||
        (project.workspaceLayout !== undefined && project.workspaceLayout !== "work")) {
      throw new Error("备份内有无效或重复的项目。");
    }
    projectIds.add(project.id);
    const seasons = new Set<string>();
    if (project.seasons !== undefined) {
      if (!Array.isArray(project.seasons) || !project.seasons.length) throw new Error("作品缺少季信息。");
      for (const season of project.seasons) {
        if (!item(season) || !/^S\d{2,8}$/.test(season.id) || seasons.has(season.id))
          throw new Error("备份内有无效或重复的季。");
        seasons.add(season.id);
      }
      if (!seasons.has("S01")) throw new Error("作品缺少第一季。");
    }
    const codes = new Set<string>();
    for (const episode of project.episodes) {
      if (!object(episode) || typeof episode.code !== "string" ||
          (!episodeCodePattern.test(episode.code) && !idPattern.test(episode.code)) ||
          !item(episode) || boardIds.has(episode.id)) throw new Error("备份内有无效或重复的分集。");
      boardIds.add(episode.id);
      const season = episode.seasonId ?? "S01";
      if (typeof season !== "string" || (season !== "S01" && (!seasons.has(season) || !episode.code.startsWith(season + "-"))) ||
          codes.has(episode.code.toLowerCase())) throw new Error("备份内的集号重复或所属季无效。");
      codes.add(episode.code.toLowerCase());
    }
  }
  for (const [id, board] of Object.entries(raw.boards)) {
    if (!boardIds.has(id) || !object(board) || (board.plan !== undefined && !object(board.plan)) ||
        (board.layout !== undefined && !object(board.layout)) ||
        (board.sessionId !== undefined && (typeof board.sessionId !== "string" || !idPattern.test(board.sessionId)))) {
      throw new Error("备份中的画布记录无法读取。");
    }
    if (object(board.plan) && (!object(board.plan.edits) || !object(board.plan.results) ||
        (board.plan.plan !== undefined && (!object(board.plan.plan) || !Array.isArray(board.plan.plan.nodes) ||
          !Array.isArray(board.plan.plan.edges))))) throw new Error("备份中的画布结构无法读取。");
  }
  return raw as Archive;
}

export function importWorkspace(text: string) {
  const archive = parseArchive(text);
  const current = readProjects();
  const ids = new Set(current.map(project => project.id));
  const boardIds = new Set(current.flatMap(project => project.episodes.map(episode => episode.id)));
  const incoming = archive.projects.filter(project => !ids.has(project.id) && project.episodes.every(episode => !boardIds.has(episode.id)));
  const changes = new Map<string, string>();
  if (incoming.length) changes.set(projectsStorageKey, JSON.stringify([...current, ...incoming]));
  let boardCount = 0;
  for (const id of [scratchBoard, ...incoming.flatMap(project => project.episodes.map(episode => episode.id))]) {
    const record = archive.boards[id];
    if (!record) continue;
    const entries = [
      [enginePlanStorageKey(id), record.plan],
      [canvasLayoutKey(id), record.layout],
      [directorThreadStorageKey(id), record.sessionId ? { sessionId: record.sessionId } : undefined],
    ] as const;
    if (entries.some(([key]) => localStorage.getItem(key) !== null)) continue;
    for (const [key, value] of entries) {
      if (value) changes.set(key, JSON.stringify(value));
    }
    boardCount += 1;
  }
  const applied = new Map<string, string | null>();
  try {
    for (const [key, value] of changes) {
      const previous = localStorage.getItem(key);
      localStorage.setItem(key, value);
      applied.set(key, previous);
    }
  } catch {
    for (const [key, previous] of [...applied].reverse()) {
      if (previous === null) localStorage.removeItem(key);
      else localStorage.setItem(key, previous);
    }
    throw new Error("工作台存储空间不足。请释放空间后再导入。");
  }
  return { imported: incoming.length, skipped: archive.projects.length - incoming.length, boards: boardCount };
}
