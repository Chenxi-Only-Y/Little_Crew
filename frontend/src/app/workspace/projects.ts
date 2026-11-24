import type { WorkflowTemplate } from "./workflowTemplates";

export type ProjectEpisode = {
  id: string; code: string; title: string; template?: WorkflowTemplate; runId?: string; script?: string; outputKey?: string;
};
export type SeriesProject = { id: string; title: string; episodes: ProjectEpisode[] };
// 键带版本号：2026-11-23 删掉旧画布/旧职位后，旧数据**不迁移**，
// 直接把版本从 1 抬到 2 —— 旧浏览器数据自然失效，不留下半新半旧的项目。
const storageKey = "lc-workspace-projects:2";
const hiddenDemoKey = "lc-workspace-hidden-demos:2";

export function readHiddenDemoEpisodes(): string[] {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(hiddenDemoKey) || "[]");
    return Array.isArray(ids) ? ids.filter(id => typeof id === "string") : [];
  } catch { return []; }
}

export function hideDemoEpisodes(episodeIds: string[]) {
  const ids = [...new Set([...readHiddenDemoEpisodes(), ...episodeIds])];
  localStorage.setItem(hiddenDemoKey, JSON.stringify(ids));
  return ids;
}

export function readProjects(): SeriesProject[] {
  try {
    const projects: unknown = JSON.parse(localStorage.getItem(storageKey) || "[]");
    return Array.isArray(projects) ? projects : [];
  } catch { return []; }
}

export function saveProjects(projects: SeriesProject[]) {
  localStorage.setItem(storageKey, JSON.stringify(projects));
}

export function deleteSavedProject(projectId: string) {
  const stored = readProjects();
  const project = stored.find(entry => entry.id === projectId);
  if (!project) return;

  const projects = stored.filter(entry => entry.id !== projectId);
  saveProjects(projects);
  return { projects, project };
}

export function deleteSavedEpisode(projectId: string, episodeId: string) {
  const stored = readProjects();
  const project = stored.find(entry => entry.id === projectId);
  const index = project?.episodes.findIndex(episode => episode.id === episodeId) ?? -1;
  if (!project || index < 0) return;

  const episodes = project.episodes.filter(episode => episode.id !== episodeId);
  const updated = { ...project, episodes };
  const projects = stored.map(entry => entry.id === projectId ? updated : entry);
  saveProjects(projects);
  return { projects, project: updated, adjacent: episodes[index] ?? episodes[index - 1] };
}

export function nextEpisodeCode(episodes: ProjectEpisode[] = []) {
  const codes = new Set(episodes.map(episode => episode.code.toUpperCase()));
  const format = (number: number) => `E${String(number).padStart(2, "0")}`;
  let number = 1;
  while (codes.has(format(number))) number++;
  return format(number);
}
