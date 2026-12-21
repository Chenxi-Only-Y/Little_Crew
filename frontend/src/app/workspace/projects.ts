import { projectsStorageKey } from "../../shared/workspaceStorage";
import type { WorkflowTemplate } from "./workflowTemplates";
import { nextInSeason, type Season } from "./seasons";

export type ProjectEpisode = {
  id: string; code: string; title: string; seasonId?: string; template?: WorkflowTemplate; runId?: string; script?: string; outputKey?: string;
};
export type SeriesProject = { id: string; title: string; seasons?: Season[]; style?: string; workspaceRoot?: string;
  workspaceLayout?: "work"; episodes: ProjectEpisode[] };
export function readProjects(): SeriesProject[] {
  try {
    const projects: unknown = JSON.parse(localStorage.getItem(projectsStorageKey) || "[]");
    return Array.isArray(projects) ? projects : [];
  } catch { return []; }
}

export function saveProjects(projects: SeriesProject[]) {
  localStorage.setItem(projectsStorageKey, JSON.stringify(projects));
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
  const seasonId = project.episodes[index].seasonId ?? "S01";
  const same = episodes.filter(entry => (entry.seasonId ?? "S01") === seasonId);
  const position = project.episodes.slice(0, index).filter(entry => (entry.seasonId ?? "S01") === seasonId).length;
  return { projects, project: updated, adjacent: same[position] ?? same[position-1] ?? episodes[index] ?? episodes[index-1] };
}

export function nextEpisodeCode(episodes: ProjectEpisode[] = []) {
  return nextInSeason(episodes, "S01");
}
