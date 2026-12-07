import { projectsStorageKey } from "../../shared/workspaceStorage";
import type { WorkflowTemplate } from "./workflowTemplates";

export type ProjectEpisode = {
  id: string; code: string; title: string; template?: WorkflowTemplate; runId?: string; script?: string; outputKey?: string;
};
export type SeriesProject = { id: string; title: string; style?: string; workspaceRoot?: string; episodes: ProjectEpisode[] };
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
  return { projects, project: updated, adjacent: episodes[index] ?? episodes[index - 1] };
}

export function nextEpisodeCode(episodes: ProjectEpisode[] = []) {
  const numbers = new Set(episodes.flatMap(({ code }) => {
    const digits = /^E?(\d+)$/i.exec(code)?.[1];
    return digits ? [BigInt(digits)] : [];
  }));
  let largest = 0n;
  for (const number of numbers) if (number > largest) largest = number;
  const format = (number: bigint) => `E${String(number).padStart(2, "0")}`;
  const next = format(largest + 1n);
  if (next.length <= 32) return next;

  let available = 1n;
  while (numbers.has(available)) available++;
  return format(available);
}
