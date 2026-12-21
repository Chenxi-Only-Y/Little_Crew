import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, Plus } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { isWorkspaceEditing, openWorkspaceLocation, rememberWorkspaceEpisode, rememberedWorkspaceEpisode,
  replaceWorkspaceLocation, useWorkspaceLocation,
  withOpenDirector, workspaceEditingHref, workspacePrevisHref, type DirectorView } from "../AppNavigation";
import { WorkspaceShell } from "./WorkspaceShell";
import { EngineWorkspace } from "../../features/canvas/EngineWorkspace";
import { retakeEvent } from "../../features/canvas/filmRetake";
import type { DirectorChange } from "../../features/canvas/DirectorDrawer";
import type { CharacterState } from "@aora-bot/react";
import { ComparePage } from "../../features/compare/ComparePage";
import { displayRun, useDelivery } from "../../features/delivery/live";
import { runLabels, useRun, useRuns } from "../../features/runs/useRuns";
import { listSeriesAssets, modelCatalogRevisionKey, pauseRun, prepareWorkspace, readJson, renameWorkspace, resumeRun, type CanvasImageChoice, type CanvasMediaModels,
  type CanvasVisionModels, type ImageServiceChoice } from "../../shared/api/client";
import type { TextModel } from "../../features/crew/roles";
import { Button, Modal, WrappingInput } from "../../shared/ui/primitives";
import { WorkspaceHomeLink } from "../../shared/ui/WorkspaceHeading";
import { ProjectFolder } from "./ProjectFolder";
import { episodeFolder, episodeLabel, firstSeason, nextInSeason, nextSeason, qualifiedCode, seasonOf, seasonsOf, workIndex, type Season } from "./seasons";
import { deleteSavedEpisode, deleteSavedProject,
  readProjects, saveProjects, type ProjectEpisode, type SeriesProject } from "./projects";
import { enginePreset } from "./workflowTemplates";
import { storyRequest, storySource } from "../../features/canvas/storyBook";
import { enginePlanStorageKey, previewEnginePlan, type EnginePlanRequest, type EpisodeScript } from "../../features/canvas/enginePlan";

async function prepareEpisodes(work: SeriesProject, episodes: ProjectEpisode[]) {
  const root = work.workspaceRoot;
  if (!root || !episodes.length) return;
  if (work.workspaceLayout === "work") {
    await prepareWorkspace({ root, workId: work.id, episodes: episodes.map(episodeFolder) });
  } else {
    // Old projects keep their physical paths until the owner selects a work root.
    await Promise.all(episodes.map(e => prepareWorkspace({ root, season: work.title, episode: e.code })));
  }
}

function WorkRootField({ value, change, disabled, error }: {
  value: string; change: (path: string) => void; disabled: boolean; error: (message: string) => void;
}) {
  return <label>作品根目录（选填）<div className="workspace-folder-input">
    <input value={value} disabled={disabled} onChange={e => change(e.target.value)} placeholder="例如 D:\小剧组\《神骸诡录》" />
    <Button type="button" variant="ghost" disabled={disabled} onClick={() => {
      const api = (window as Window & { pywebview?: { api?: { window_action?: (action: string) => Promise<boolean | string> } } })
        .pywebview?.api?.window_action;
      if (!api) { error("请直接填写作品文件夹的完整路径。"); return; }
      void api("choose-folder").then(path => { if (typeof path === "string" && path) change(path); })
        .catch(() => error("无法打开文件夹选择器，请直接填写路径。"));
    }}>选择…</Button>
  </div></label>;
}

function projectStyle(project: SeriesProject | undefined) {
  if (project?.style) return project.style;
  for (const episode of project?.episodes ?? []) {
    try {
      const saved = JSON.parse(localStorage.getItem(enginePlanStorageKey(episode.id)) || "null");
      const style = saved?.request?.style;
      if (typeof style === "string" && style.trim()) return style.trim();
    } catch { /* Keep looking through the existing episodes. */ }
  }
  return "";
}

function episodeHref(project: SeriesProject, episode: ProjectEpisode) {
  return "/workspace?" + new URLSearchParams({ project: project.id, episode: episode.id });
}

export function Workspace({ surfaceHref, visible, director }: {
  surfaceHref: string; visible: boolean;
  director?: { host: HTMLDivElement | null; view: DirectorView; onToggleView: () => void; onClose: () => void;
    onExpression: (state?: CharacterState) => void };
}) {
  const route = new URL(useWorkspaceLocation(), location.origin);
  const workspaceUrl = new URL(surfaceHref, location.origin);
  const isPrevisPage = workspaceUrl.pathname === "/workspace/previs";
  const editingOpen = isWorkspaceEditing(workspaceUrl);
  const editingNodeId = editingOpen ? workspaceUrl.searchParams.get("node") : null;
  const previsNodeId = isPrevisPage ? workspaceUrl.searchParams.get("node") : null;
  const previsShotId = isPrevisPage ? workspaceUrl.searchParams.get("shot") : null;
  const compareId = workspaceUrl.searchParams.get("compare");
  const runId = workspaceUrl.searchParams.get("run") ?? undefined;
  const remembered = rememberedWorkspaceEpisode();
  const projectId = route.searchParams.get("project") ?? workspaceUrl.searchParams.get("project") ?? remembered.project;
  const episodeId = route.searchParams.get("episode") ?? workspaceUrl.searchParams.get("episode") ?? remembered.episode;
  workspaceUrl.pathname = "/workspace";
  if (projectId) workspaceUrl.searchParams.set("project", projectId);
  if (episodeId) workspaceUrl.searchParams.set("episode", episodeId);
  for (const key of ["node", "shot", "showrunner", "editing", "compare", "run", "sample", "back"]) workspaceUrl.searchParams.delete(key);
  const canvasHref = workspaceUrl.pathname + workspaceUrl.search;
  const returnToCanvas = () => {
    if (!director && window.history.state?.workspaceFrom === canvasHref) window.history.back();
    else replaceWorkspaceLocation(withOpenDirector(canvasHref));
  };
  const client = useQueryClient();
  const [showArchivedRuns, setShowArchivedRuns] = useState(false);
  const history = useRuns(showArchivedRuns);
  const recentRuns = history.data?.pages.flatMap(page => page.runs) ?? [];
  const [projects, setProjects] = useState(readProjects);
  const activeProject = projects.find(entry => entry.id === projectId);
  const activeEpisode = activeProject?.episodes.find(episode => episode.id === episodeId) ?? activeProject?.episodes[0];
  const board: ProjectEpisode = activeEpisode ?? { id: "workspace-empty", title: "工作台", code: "" };
  const directorOpen = !!director;
  const directorAnchor = JSON.stringify([board.id, visible, isPrevisPage, editingOpen, compareId]);
  useEffect(() => {
    const reset = () => setOtherCanvas(undefined);
    window.addEventListener(retakeEvent, reset);
    return () => window.removeEventListener(retakeEvent, reset);
  }, []);
  const [otherCanvas, setOtherCanvas] = useState<{ anchor: string; projectId: string; episodeId: string }>();
  useEffect(() => { setOtherCanvas(undefined); }, [directorAnchor, directorOpen]);
  const otherProject = otherCanvas?.anchor === directorAnchor ? projects.find(project => project.id === otherCanvas.projectId) : undefined;
  const otherEpisode = otherProject?.episodes.find(episode => episode.id === otherCanvas?.episodeId);
  const boards = [{ project: activeProject, episode: board, href: canvasHref, onSurface: true }];
  if (directorOpen && otherProject && otherEpisode && otherEpisode.id !== board.id) {
    boards.push({ project: otherProject, episode: otherEpisode, href: episodeHref(otherProject, otherEpisode), onSurface: false });
  }
  const directorBoardId = boards.at(-1)!.episode.id;
  useEffect(() => {
    if (activeProject && activeEpisode) rememberWorkspaceEpisode(activeProject.id, activeEpisode.id);
  }, [activeProject?.id, activeEpisode?.id]);
  const [folderForm, setFolderForm] = useState<"new" | SeriesProject>();
  const [folderSeason, setFolderSeason] = useState<Season>(firstSeason);
  const [firstTitle, setFirstTitle] = useState("");
  const creatingSeason = !!folderForm && (folderForm === "new" || !seasonsOf(folderForm).some(s => s.id === folderSeason.id));
  const [folderName, setFolderName] = useState("");
  const [folderCode, setFolderCode] = useState("");
  const [folderRoot, setFolderRoot] = useState("");
  const [folderBusy, setFolderBusy] = useState(false);
  const [renameTarget, setRenameTarget] = useState<{ project: SeriesProject; episode?: ProjectEpisode; season?: Season }>();
  const [renameTitle, setRenameTitle] = useState("");
  const [renameCode, setRenameCode] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState("");
  const [folderError, setFolderError] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<{ projectId: string; episodeId?: string }>();
  const [deleteError, setDeleteError] = useState("");
  const projectsPopover = useRef<HTMLElement>(null);
  const closeProjects = () => projectsPopover.current?.hidePopover();
  const catalog = useQuery({ queryKey: ["crew-catalog"], queryFn: () => readJson<{
    textModels?: TextModel[]; imageServices?: ImageServiceChoice[];
    canvasImageModels?: CanvasImageChoice[]; canvasMediaModels?: CanvasMediaModels; canvasVisionModels?: CanvasVisionModels;
  }>("/v1/crew", { cache: "no-store" }), retry: false, refetchOnWindowFocus: "always" });
  useEffect(() => {
    const refresh = (event: StorageEvent) => {
      if (event.key === modelCatalogRevisionKey) void client.invalidateQueries({ queryKey: ["crew-catalog"] });
    };
    window.addEventListener("storage", refresh);
    return () => window.removeEventListener("storage", refresh);
  }, [client]);
  const run = useRun(runId);
  const terminal = run.data?.state === "succeeded" || run.data?.state === "failed";
  const delivery = useDelivery(runId, terminal && run.data?.kind !== "engine-workflow");
  const controlRun = useMutation({
    mutationFn: (pause: boolean) => pause ? pauseRun(runId!) : resumeRun(runId!),
    onSuccess: () => { void client.invalidateQueries({ queryKey: ["run", runId] }); },
  });

  const openProjectEpisode = (project: SeriesProject, episode: ProjectEpisode) => {
    setOtherCanvas(undefined);
    const href = episodeHref(project, episode);
    replaceWorkspaceLocation(withOpenDirector(isPrevisPage ? workspacePrevisHref(href) : editingOpen ? workspaceEditingHref(href) : href));
  };
  const chooseRun = (id: string) => {
    closeProjects();
    openWorkspaceLocation(withOpenDirector(canvasHref + (canvasHref.includes("?") ? "&" : "?") + "run=" + encodeURIComponent(id)));
  };
  const createFromShowrunner = useMutation({
    mutationFn: async ({ projectId: existingId, seasonId = firstSeason.id, request: input, episodes: split, production }: {
      projectId?: string; seasonId?: string;
      request: EnginePlanRequest; episodes?: EpisodeScript[]; production?: Pick<DirectorChange, "episodePlans" | "reuseBoard" | "edits"> & { title: string };
    }) => {
      const restored = readProjects().find(project => project.id === existingId);
      if (existingId && !restored) throw new Error("这个系列项目已移除。");
      if (!seasonsOf(restored).some(s => s.id === seasonId)) throw new Error("本季已变化，请刷新后再编排。");
      const title = production?.title || split?.[0]?.title || input.script.trim().split(/\r?\n/, 1)[0]
        .replace(/^\[场\d+\]\s*|^#+\s+/, "").trim().slice(0, 60) || "新系列";
      const inheritedStyle = projectStyle(restored);
      const style = input.style.trim() || inheritedStyle;
      const workspaceRoot = restored ? restored.workspaceRoot : input.workspaceRoot?.trim() || undefined;
      const sceneVersions = restored ? (await listSeriesAssets(restored.id)).sceneVersions : undefined;
      const allocated = [...restored?.episodes ?? []];
      const batch = production?.episodePlans;
      const reuse = production?.reuseBoard;
      const blank = reuse && restored?.episodes.find(e => e.id === reuse && seasonOf(restored, e).id === seasonId);
      const original = reuse ? localStorage.getItem(enginePlanStorageKey(reuse)) : null;
      if (reuse) {
        const saved = JSON.parse(original ?? "null");
        if (!blank || !batch || saved?.plan?.nodes?.length || saved?.request?.script?.trim() ||
            saved?.runId || Object.keys(saved?.results ?? {}).length) throw new Error("首集已有内容，请刷新分集计划。");
      }
      const sources = batch?.map(item => ({ title: item.title, script: item.request.script })) ??
        split ?? [{ title: production?.title || "", script: input.script }];
      const entries = sources.map((source, index) => {
        const first = !index && blank;
        const number = nextInSeason(allocated, seasonId);
        const code = first ? first.code : qualifiedCode(seasonId, number);
        const spec = batch?.[index]?.request ?? input;
        if (production && code !== spec.episodeId) throw new Error("集号已变更，请重新生成制作提案。");
        const id = first ? first.id : crypto.randomUUID();
        const request = batch ? spec : { ...input, episodeId: code, style, script: source.script, workspaceRoot: undefined,
          sceneContinuity: true, sceneVersions: input.sceneVersions ?? sceneVersions, ...(split ? { sceneOverrides: undefined } : {}) };
        const episode: ProjectEpisode = first ? { ...first, title: source.title, script: source.script } : { id, code, seasonId, title: source.title || `第 ${Number(number.slice(1))} 集`,
          template: "engine", script: source.script, outputKey: `${code}-${id}` };
        if (!first) allocated.push(episode);
        return { episode, request };
      });
      const plans = await Promise.all(entries.map(({ request }) => previewEnginePlan(request)));
      const current = readProjects();
      const destination = current.find(project => project.id === existingId);
      if (existingId && !destination) throw new Error("这个系列项目已移除。");
      if (batch?.some((item, index) => item.hash !== plans[index].hash)) throw new Error("分集计划已变化，请重新确认。");
      if (reuse && (!destination?.episodes.some(e => e.id === reuse && e.code === entries[0].episode.code) ||
          localStorage.getItem(enginePlanStorageKey(reuse)) !== original)) throw new Error("首集已变化，请刷新后重试。");
      const created = entries.map(({ episode }) => episode).filter(episode => episode.id !== reuse);
      const usedCodes = new Set(destination?.episodes.map(episode => episode.code.toLowerCase()));
      if (created.some(episode => usedCodes.has(episode.code.toLowerCase()))) {
        throw new Error("集号已变更，请重新生成计划。");
      }
      if (destination && !seasonsOf(destination).some(s => s.id === seasonId)) throw new Error("本季已变化，请刷新后再编排。");
      const project: SeriesProject = destination ? { ...destination,
        style: destination.style || inheritedStyle || style, episodes: [...destination.episodes.map(e => e.id === reuse ? entries[0].episode : e), ...created] }
        : { id: crypto.randomUUID(), title, seasons: [firstSeason], workspaceRoot, workspaceLayout: "work", style, episodes: created };
      await prepareEpisodes(project, entries.map(({ episode }) => episode));
      if (JSON.stringify(readProjects()) !== JSON.stringify(current) ||
          (reuse && localStorage.getItem(enginePlanStorageKey(reuse)) !== original)) throw new Error("作品或画布已变化，请重新确认。");
      const next = destination ? current.map(entry => entry.id === destination.id ? project : entry) : [...current, project];
      const savedKeys: string[] = [];
      try {
        entries.forEach(({ episode, request }, index) => {
          const key = enginePlanStorageKey(episode.id);
          const ids = new Set(plans[index].nodes.map(node => node.id));
          const edits = Object.fromEntries(Object.entries(batch?.[index].edits ?? production?.edits ?? {}).filter(([id]) => ids.has(id)));
          const prior = episode.id === reuse ? JSON.parse(original ?? "null") : undefined;
          localStorage.setItem(key, JSON.stringify({ ...prior, request, plan: plans[index], edits, results: {} }));
          savedKeys.push(key);
        });
        saveProjects(next);
      } catch {
        try { savedKeys.forEach(key => {
          if (reuse && key === enginePlanStorageKey(reuse) && original !== null) localStorage.setItem(key, original);
          else localStorage.removeItem(key);
        }); } catch { /* Browser storage is unavailable. */ }
        throw new Error("当前浏览器无法保存项目和画布。");
      }
      try {
        await storyRequest(project.id, "sync", {
          sources: entries.map(entry => storySource(entry.episode, entry.request)), style: project.style,
        });
      } catch {
        window.alert("画布已保存，作品索引暂未更新。请打开小导的「作品圣经」核对并保存交接。");
      }
      return { project, episode: entries[0].episode, projects: next, reuse };
    },
    onSuccess: ({ project, episode, projects: next, reuse }) => {
      setProjects(next);
      if (!reuse) openProjectEpisode(project, episode);
    },
  });

  async function createDirectorProduction(change: DirectorChange, destination?: string, seasonId?: string) {
    if (!change.productionTitle) throw new Error("制作提案缺少单集标题，请重新生成。");
    await createFromShowrunner.mutateAsync({ projectId: destination, seasonId, request: change.request,
      production: { title: change.productionTitle, edits: change.edits, episodePlans: change.episodePlans, reuseBoard: change.reuseBoard } });
  }

  const openFolderForm = (project?: SeriesProject, season: Season = firstSeason) => {
    closeProjects();
    const current = project && readProjects().find(entry => entry.id === project.id);
    setFolderForm(current || project || "new");
    setFolderSeason(season);
    setFolderName("");
    setFirstTitle("");
    setFolderCode(nextInSeason((current ?? project)?.episodes ?? [], season.id));
    setFolderRoot((current ?? project)?.workspaceRoot ?? "");
    setFolderError("");
  };

  const submitFolder = async (event: FormEvent) => {
    event.preventDefault();
    const title = folderName.trim();
    let code: string;
    try { code = qualifiedCode(folderSeason.id, folderCode.trim()); }
    catch (error) { setFolderError((error as Error).message); return; }
    if ((folderForm === "new" && !title) || !folderSeason.title.trim() || (!creatingSeason && !title)) {
      setFolderError("请填写作品、季和单集名称。");
      return;
    }
    if (!folderForm) return;
    const current = readProjects();
    const destination = folderForm === "new" ? undefined : current.find(entry => entry.id === folderForm.id);
    if (destination && creatingSeason && (nextSeason(destination).id !== folderSeason.id ||
        seasonsOf(destination).some(s => s.title === folderSeason.title.trim()))) {
      setFolderError("季名重复或目录已变化，请核对后再创建。");
      return;
    }
    if (folderForm !== "new" && !destination) {
      setFolderError("这个系列项目已移除。");
      return;
    }
    if (destination?.episodes.some(entry => entry.code.toLowerCase() === code.toLowerCase())) {
      setFolderError("此系列已使用该集号。");
      return;
    }
    setFolderBusy(true);
    try {
      const episodeId = crypto.randomUUID();
      const season = { ...folderSeason, title: folderSeason.title.trim() };
      const episode: ProjectEpisode = { id: episodeId, code, seasonId: season.id, title: creatingSeason ? firstTitle.trim() || "第 1 集" : title,
        template: "engine", outputKey: `${code}-${episodeId}` };
      const project: SeriesProject = destination
        ? { ...destination, seasons: creatingSeason ? [...seasonsOf(destination), season] : seasonsOf(destination),
            episodes: [...destination.episodes, episode] }
        : { id: crypto.randomUUID(), title, seasons: [season], workspaceRoot: folderRoot.trim() || undefined,
            workspaceLayout: "work", episodes: [episode] };
      await prepareEpisodes(project, [episode]);
      if (JSON.stringify(readProjects()) !== JSON.stringify(current)) throw new Error("目录已变化，请重新打开后再创建。");
      const next = destination ? current.map(entry => entry.id === project.id ? project : entry) : [...current, project];
      saveProjects(next);
      setProjects(next);
      setFolderForm(undefined);
      openProjectEpisode(project, episode);
    } catch (failure) {
      setFolderError(failure instanceof Error ? failure.message : "工作区创建失败。");
    } finally {
      setFolderBusy(false);
    }
  };

  const askToDelete = (projectId: string, episode?: string) => {
    setDeleteError("");
    setDeleteTarget({ projectId, episodeId: episode });
  };
  const openRenameProject = (project: SeriesProject, season?: Season) => {
    setRenameTarget({ project, season });
    setFolderRoot(project.workspaceLayout === "work" ? project.workspaceRoot ?? "" : "");
    setRenameTitle(season?.title ?? project.title);
    setRenameCode("");
    setRenameError("");
  };
  const openRenameEpisode = (project: SeriesProject, episode: ProjectEpisode) => {
    setRenameTarget({ project, episode });
    setRenameTitle(episode.title);
    setRenameCode(episodeLabel(episode.code, episode.seasonId));
    setRenameError("");
  };
  const submitRename = async (event: FormEvent) => {
    event.preventDefault();
    if (!renameTarget) return;
    const title = renameTitle.trim();
    let code = renameCode.trim();
    if (renameTarget.episode) {
      try { code = qualifiedCode(renameTarget.episode.seasonId ?? firstSeason.id, code); }
      catch (error) { setRenameError((error as Error).message); return; }
    }
    if (!title || (renameTarget.episode && !/^[\p{L}\p{N}_-]{1,32}$/u.test(code))) {
      setRenameError("请填写名称，集号可含文字、字母、数字、横线或下划线。");
      return;
    }
    const current = readProjects();
    const stored = current.find(entry => entry.id === renameTarget.project.id);
    if (!stored) { setRenameError("项目已移除。"); return; }
    const episode = renameTarget.episode;
    const season = renameTarget.season;
    if (season && seasonsOf(stored).some(s => s.id !== season.id && s.title === title)) {
      setRenameError("此作品中已有同名季。"); return;
    }
    if (episode && stored.episodes.some(row => row.id !== episode.id && row.code.toLowerCase() === code.toLowerCase())) {
      setRenameError("此系列已使用该集号。");
      return;
    }
    setRenameBusy(true);
    try {
      const binding = !episode && !season && folderRoot.trim() && (stored.workspaceLayout !== "work" || !stored.workspaceRoot);
      if (binding) {
        await prepareEpisodes({ ...stored, workspaceRoot: folderRoot.trim(), workspaceLayout: "work" }, stored.episodes);
      } else if (stored.workspaceRoot && stored.workspaceLayout === "work" && episode && episode.code !== code) {
        await renameWorkspace({ root: stored.workspaceRoot, workId: stored.id, ...episodeFolder(episode),
          newEpisode: episodeLabel(code, episode.seasonId) });
      } else if (stored.workspaceRoot && stored.workspaceLayout !== "work" && !season) {
        await renameWorkspace({
          root: stored.workspaceRoot,
          oldSeason: stored.title,
          newSeason: episode ? stored.title : title,
          ...(episode ? { oldEpisode: episode.code, newEpisode: code } : {}),
        });
      }
      const project = episode
        ? { ...stored, episodes: stored.episodes.map(row => row.id === episode.id ? { ...row, title, code } : row) }
        : season ? { ...stored, seasons: seasonsOf(stored).map(s => s.id === season.id ? { ...s, title } : s) }
        : { ...stored, title, ...(binding ? { workspaceRoot: folderRoot.trim(), workspaceLayout: "work" as const } : {}) };
      const next = current.map(entry => entry.id === project.id ? project : entry);
      saveProjects(next);
      setProjects(next);
      setRenameTarget(undefined);
      setRenameError("");
    } catch (failure) {
      setRenameError(failure instanceof Error ? failure.message : "重命名失败。");
    } finally {
      setRenameBusy(false);
    }
  };
  const confirmDelete = () => {
    if (!deleteTarget) return;
    const { projectId: target, episodeId: id } = deleteTarget;
    try {
      const removed = id ? deleteSavedEpisode(target, id) : deleteSavedProject(target);
      if (!removed) throw new Error("项目已移除");
      setProjects(removed.projects);
      for (const episode of id ? [id] : removed.project.episodes.map(episode => episode.id)) {
        localStorage.removeItem(enginePlanStorageKey(episode));
      }
      if (projectId === target && (!id || id === activeEpisode?.id)) {
        const project = removed.projects.find(entry => entry.id === target) ?? removed.projects[0];
        if (project?.episodes[0]) openProjectEpisode(project, project.episodes[0]);
        else replaceWorkspaceLocation("/workspace");
      }
      setDeleteTarget(undefined);
    } catch { setDeleteError("当前浏览器无法保存更改。"); }
  };
  const confirmation = deleteTarget && {
    episodeId: deleteTarget.episodeId,
    text: deleteTarget.episodeId ? "删除本集及其本地画布草稿？" : "删除整部作品、全部季和各集画布草稿？",
    error: deleteError, onCancel: () => setDeleteTarget(undefined), onConfirm: confirmDelete,
  };
  const projectMenu = <section id="workspace-projects" className="workspace-projects glass" aria-label="作品与分集" popover="auto" ref={projectsPopover}
    onToggle={event => { if (event.target === event.currentTarget && event.newState === "closed") setDeleteTarget(undefined); }}>
    {(editingOpen || isPrevisPage) && <Button type="button" variant="ghost" onClick={() => { closeProjects(); returnToCanvas(); }}>
      <ChevronLeft size={16} aria-hidden="true" />返回工作台
    </Button>}
    <div className="project-menu-heading"><strong>作品</strong>
      <Button type="button" variant="ghost" className="project-create-season" onClick={() => openFolderForm()}>
        <Plus size={15} />新建作品
      </Button>
    </div>
    {projects.map(project => <ProjectFolder key={project.id} title={project.title} seasons={seasonsOf(project)} episodes={project.episodes} activeId={activeEpisode?.id}
      onOpen={episode => { closeProjects(); openProjectEpisode(project, episode); }} onAdd={season => openFolderForm(project, season)} onOpenRun={chooseRun}
      onAddSeason={() => openFolderForm(project, nextSeason(project))} onRenameSeason={season => openRenameProject(project, season)}
      onDeleteProject={() => askToDelete(project.id)} onDelete={episode => askToDelete(project.id, episode.id)}
      onRenameProject={() => openRenameProject(project)} onRenameEpisode={episode => openRenameEpisode(project, episode)}
      confirmation={deleteTarget?.projectId === project.id ? confirmation : undefined} />)}
    <details>
      <summary className="project-menu-heading project-run-heading"><strong>运行记录</strong></summary>
      <Button type="button" variant="ghost" aria-pressed={showArchivedRuns}
        onClick={() => setShowArchivedRuns(current => !current)}>{showArchivedRuns ? "返回近期记录" : "查看归档记录"}</Button>
      {recentRuns.map(item => <button type="button" key={item.runId}
        className={"episode-row" + (runId === item.runId ? " is-current" : "")} onClick={() => chooseRun(item.runId)}>
        <span className={"state-dot state-dot--" + (item.state === "succeeded" ? "ready" : item.state === "failed" ? "failed" : "waiting")} />
        <span>{displayRun(item)}</span><small>{runLabels[item.state]}</small>
      </button>)}
      {!recentRuns.length && <p className="project-menu-note">
        {history.isPending ? "正在读取运行记录…" : history.isSuccess
          ? showArchivedRuns ? "尚无归档记录" : "尚无近期运行记录"
          : "运行记录暂时不可用"}
      </p>}
      {history.hasNextPage && <Button type="button" variant="ghost" disabled={history.isFetching}
        onClick={() => void history.fetchNextPage()}>{history.isFetchingNextPage ? "加载中…" : "加载更多"}</Button>}
    </details>
  </section>;
  const projectTitle = activeProject?.title.trim() || "工作台";
  const activeSeason = seasonOf(activeProject, activeEpisode);
  const canvasHeading = <div className="workspace-title">
    <WorkspaceHomeLink />
    <Button type="button" variant="ghost" className="workspace-project-toggle" popoverTarget="workspace-projects" aria-label="项目"
      title={[projectTitle, activeSeason.title, board.code, board.title].filter(Boolean).join(" · ")}>
      <ChevronLeft size={21} aria-hidden="true" /><span>{projectTitle}</span>
      {board.code && <span className="workspace-current-episode">
        <span className="episode-code">{activeSeason.id} · {episodeLabel(board.code, activeSeason.id)}</span><span className="workspace-current-episode-title">{board.title}</span>
      </span>}
    </Button>
  </div>;

  const boardVisible = visible && !compareId;
  return <>
    {compareId && <ComparePage key={compareId} groupId={compareId}
      onBack={() => replaceWorkspaceLocation(withOpenDirector(canvasHref))} onOpenRun={chooseRun} />}
    <WorkspaceShell editing={editingOpen || isPrevisPage}
      hidden={!boardVisible}>
      {boardVisible && projectMenu}
      {!activeEpisode ? <section className="workspace-empty-canvas">
        <h1>{projects.length ? "选择作品或新建单集" : "创建你的第一集"}</h1>
        <p>作品共享角色与场景。同一季的各集分别制作，共用小导对话。</p>
        <div>
          <Button type="button" variant="primary" onClick={() => openFolderForm()}>新建作品</Button>
          {projects.map(project => <Button type="button" variant="ghost" key={project.id}
            onClick={() => project.episodes[0] ? openProjectEpisode(project, project.episodes[0]) : openFolderForm(project)}>
            {project.episodes[0] ? "打开" : "新建单集"} · {project.title}</Button>)}
        </div>
      </section> : boards.map(({ project, episode, href, onSurface }) => <EngineWorkspace key={episode.id}
        id={episode.id} code={episode.code || "E01"} title={project?.title.trim() || "工作台"}
        presetType={enginePreset(episode.template)} canvasHref={href} canvasHeading={onSurface ? canvasHeading : null}
        sourceScript={episode.script} textModels={catalog.data?.textModels}
        imageServices={[...catalog.data?.imageServices ?? [], ...catalog.data?.canvasImageModels ?? []]}
        mediaModels={catalog.data?.canvasMediaModels} visionModels={catalog.data?.canvasVisionModels}
        series={project && { key: project.id, title: project.title, style: projectStyle(project), workspaceRoot: project.workspaceRoot,
          workspaceLayout: project.workspaceLayout,
          episodes: project.episodes, season: seasonOf(project, episode), index: workIndex(project, seasonOf(project, episode)) }}
        visible={onSurface && boardVisible}
        previs={onSurface && isPrevisPage ? { nodeId: previsNodeId, shotId: previsShotId } : undefined}
        editing={onSurface && editingOpen ? { nodeId: editingNodeId, onClose: returnToCanvas } : undefined}
        showrunner={director && directorBoardId === episode.id ? {
          open: true, host: director.host, view: director.view, onToggleView: director.onToggleView,
          onClose: director.onClose, onExpression: director.onExpression,
          canvasProjects: projects, surfaceCanvasId: board.id, onChooseCanvas: (projectId, episodeId) =>
            setOtherCanvas(episodeId === board.id ? undefined : { anchor: directorAnchor, projectId, episodeId }),
          openCanvas: keepDirector => {
            if (keepDirector) setOtherCanvas(undefined);
            openWorkspaceLocation(keepDirector ? withOpenDirector(href) : href);
          },
          createEpisodes: (request, episodes) => createFromShowrunner.mutate({ projectId: project?.id, seasonId: seasonOf(project, episode).id, request, episodes }),
          nextEpisodeId: () => {
            const season = seasonOf(project, episode);
            return qualifiedCode(season.id, nextInSeason(readProjects().find(entry => entry.id === project?.id)?.episodes ?? [], season.id));
          },
          createProduction: change => createDirectorProduction(change, project?.id, seasonOf(project, episode).id),
          seriesPending: createFromShowrunner.isPending, seriesError: createFromShowrunner.error?.message,
        } : undefined} />)}
    </WorkspaceShell>
    <Modal open={!!folderForm} onOpenChange={open => { if (!open && !folderBusy) setFolderForm(undefined); }}
      title={folderForm === "new" ? "新建作品" : creatingSeason ? "新建季" : "新建单集"}>
      <form className="run-form" onSubmit={submitFolder}>
        {folderForm === "new" ? <label>作品名称<WrappingInput value={folderName} onValueChange={setFolderName}
          placeholder="例如 蜡泪与人皮账本" maxLength={80} required /></label>
          : <p className="run-hint">{folderForm?.title}{!creatingSeason && " / " + folderSeason.title}</p>}
        {folderForm === "new" && <WorkRootField value={folderRoot} change={setFolderRoot} disabled={folderBusy} error={setFolderError} />}
        {creatingSeason && <label>季名称 · {folderSeason.id}
          <input value={folderSeason.title} onChange={e => setFolderSeason({ ...folderSeason, title: e.target.value })} maxLength={80} required />
        </label>}
        <div className="work-episode-fields">
          <label>{creatingSeason ? "首集集号" : "集号"}<input value={folderCode} onChange={event => setFolderCode(event.target.value)} maxLength={32} required /></label>
          <label>{creatingSeason ? "首集名称" : "单集名称"}<input value={creatingSeason ? firstTitle : folderName}
            onChange={event => (creatingSeason ? setFirstTitle : setFolderName)(event.target.value)}
            maxLength={80} placeholder={creatingSeason ? "第 1 集" : "单集名称"} required={!creatingSeason} /></label>
        </div>
        <div className="work-structure" aria-label="作品目录预览">
          <strong>{folderRoot.trim() || (folderForm === "new" ? folderName.trim() || "新作品" : folderForm?.title)}</strong>
          <span>共享资产 <small>角色、场景、道具 · 跨季复用</small></span>
          <span>{folderSeason.id} / {folderCode.trim() || "E01"} <small>白模、首帧、视频、音频、成片</small></span>
          {!folderRoot.trim() && <small>仅存入工作台。可稍后在作品设置中绑定文件夹。</small>}
          {folderForm && folderForm !== "new" && folderRoot && !folderForm.workspaceLayout &&
            <small>旧版归档沿用原路径。可在作品设置中选择新根目录。</small>}
        </div>
        {folderError && <p className="form-error" role="alert">{folderError}</p>}
        <div className="form-actions"><Button type="submit" variant="primary" disabled={folderBusy}>
          {folderBusy ? "正在创建工作区…" : "创建"}</Button></div>
      </form>
    </Modal>
    <Modal open={!!renameTarget} onOpenChange={open => { if (!open && !renameBusy) setRenameTarget(undefined); }}
      title={renameTarget?.episode ? "重命名单集" : renameTarget?.season ? "重命名季" : "作品设置"}>
      <form className="run-form" onSubmit={submitRename}>
        <label>{renameTarget?.episode ? "单集名称" : renameTarget?.season ? "季名称" : "作品名称"}
          <WrappingInput value={renameTitle} onValueChange={setRenameTitle} maxLength={80} required />
        </label>
        {renameTarget?.episode && <label>集号<input value={renameCode} onChange={event => setRenameCode(event.target.value)} maxLength={32} required /></label>}
        {renameTarget && !renameTarget.season && !renameTarget.episode && <>
          {renameTarget.project.workspaceRoot && <p className="run-hint">当前归档 · {renameTarget.project.workspaceRoot}</p>}
          {(!renameTarget.project.workspaceRoot || !renameTarget.project.workspaceLayout) && <>
            <WorkRootField value={folderRoot} change={setFolderRoot} disabled={renameBusy} error={setRenameError} />
            <p className="run-hint">为所有季和集建立目录。已有文件保留原位，打开画布时同步已完成的媒体。</p>
          </>}
        </>}
        {renameTarget?.project.workspaceRoot && renameTarget.episode && <p className="run-hint">修改集号会同步修改本集目录名。</p>}
        {renameError && <p className="form-error" role="alert">{renameError}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={renameBusy} onClick={() => setRenameTarget(undefined)}>取消</Button>
          <Button type="submit" variant="primary" disabled={renameBusy}>{renameBusy ? "保存中…" : "保存"}</Button>
        </div>
      </form>
    </Modal>
    <Modal open={!!runId} onOpenChange={open => { if (!open) replaceWorkspaceLocation(withOpenDirector(canvasHref)); }}
      title={run.data ? displayRun(run.data) : "运行记录"}>
      <div className="run-form">
        {run.data && <p>{runLabels[run.data.state]}{run.stage && " · " + run.stage}</p>}
        {run.data?.error && <p role="alert">{run.data.error}</p>}
        {run.data?.state === "interrupted" && run.data.result?.reason && <p>{run.data.result.reason}</p>}
        {run.isError && <p role="alert">{run.error.message}</p>}
        {delivery.data?.film && <video controls preload="metadata" src={delivery.data.film} poster={delivery.data.cover} />}
        {(run.data?.state === "running" || run.data?.state === "pending") &&
          <div className="form-actions">
            <Button type="button" disabled={controlRun.isPending || run.data.pauseRequested && !run.data.paused}
              onClick={() => controlRun.mutate(!run.data?.paused)}>{run.data.paused ? "继续" : "暂停"}</Button>
          </div>}
        {controlRun.isError && <p role="alert">{controlRun.error.message}</p>}
      </div>
    </Modal>
  </>;
}
