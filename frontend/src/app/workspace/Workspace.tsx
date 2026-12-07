import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, Plus } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { isWorkspaceEditing, openWorkspaceLocation, rememberWorkspaceEpisode, rememberedWorkspaceEpisode,
  replaceWorkspaceLocation, useWorkspaceLocation,
  withOpenDirector, type DirectorView } from "../AppNavigation";
import { WorkspaceShell } from "./WorkspaceShell";
import { EngineWorkspace } from "../../features/canvas/EngineWorkspace";
import type { DirectorChange } from "../../features/canvas/DirectorDrawer";
import type { CharacterState } from "@aora-bot/react";
import { ComparePage } from "../../features/compare/ComparePage";
import { displayRun, useDelivery } from "../../features/delivery/live";
import { runLabels, useRun, useRuns } from "../../features/runs/useRuns";
import { modelCatalogRevisionKey, pauseRun, prepareWorkspace, readJson, renameWorkspace, resumeRun, type CanvasImageChoice, type CanvasMediaModels,
  type CanvasVisionModels, type ImageServiceChoice } from "../../shared/api/client";
import type { TextModel } from "../../features/crew/roles";
import { Button, Modal, WrappingInput } from "../../shared/ui/primitives";
import { WorkspaceHomeLink } from "../../shared/ui/WorkspaceHeading";
import { ProjectFolder } from "./ProjectFolder";
import { deleteSavedEpisode, deleteSavedProject, nextEpisodeCode,
  readProjects, saveProjects, type ProjectEpisode, type SeriesProject } from "./projects";
import { enginePreset } from "./workflowTemplates";
import { enginePlanStorageKey, previewEnginePlan, type EnginePlanRequest, type EpisodeScript } from "../../features/canvas/enginePlan";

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
  const closeEditing = () => {
    if (!director && window.history.state?.workspaceFrom === canvasHref) window.history.back();
    else replaceWorkspaceLocation(withOpenDirector(canvasHref));
  };
  const client = useQueryClient();
  const history = useRuns();
  const [projects, setProjects] = useState(readProjects);
  const activeProject = projects.find(entry => entry.id === projectId);
  const activeEpisode = activeProject?.episodes.find(episode => episode.id === episodeId) ?? activeProject?.episodes[0];
  const board: ProjectEpisode = activeEpisode ?? { id: "workspace-empty", title: "工作台", code: "" };
  const directorOpen = !!director;
  const directorAnchor = JSON.stringify([board.id, visible, isPrevisPage, editingOpen, compareId]);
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
  const [folderName, setFolderName] = useState("");
  const [folderCode, setFolderCode] = useState("");
  const [folderRoot, setFolderRoot] = useState("");
  const [folderBusy, setFolderBusy] = useState(false);
  const [renameTarget, setRenameTarget] = useState<{ project: SeriesProject; episode?: ProjectEpisode }>();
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
  const delivery = useDelivery(runId, terminal);
  const controlRun = useMutation({
    mutationFn: (pause: boolean) => pause ? pauseRun(runId!) : resumeRun(runId!),
    onSuccess: () => { void client.invalidateQueries({ queryKey: ["run", runId] }); },
  });

  const openProjectEpisode = (project: SeriesProject, episode: ProjectEpisode) => {
    setOtherCanvas(undefined);
    replaceWorkspaceLocation(withOpenDirector(episodeHref(project, episode)));
  };
  const chooseRun = (id: string) => {
    closeProjects();
    openWorkspaceLocation(withOpenDirector(canvasHref + (canvasHref.includes("?") ? "&" : "?") + "run=" + encodeURIComponent(id)));
  };
  const createFromShowrunner = useMutation({
    mutationFn: async ({ projectId: existingId, request: input, episodes: split, production }: {
      projectId?: string;
      request: EnginePlanRequest; episodes?: EpisodeScript[]; production?: { title: string; edits: DirectorChange["edits"] };
    }) => {
      const restored = readProjects().find(project => project.id === existingId);
      if (existingId && !restored) throw new Error("这个系列项目已移除。");
      const title = production?.title || split?.[0]?.title || input.script.trim().split(/\r?\n/, 1)[0]
        .replace(/^\[场\d+\]\s*|^#+\s+/, "").trim().slice(0, 60) || "新系列";
      const inheritedStyle = projectStyle(restored);
      const style = input.style.trim() || inheritedStyle;
      const workspaceRoot = input.workspaceRoot?.trim() || restored?.workspaceRoot || "";
      const seasonTitle = restored?.title || title;
      const allocated = [...restored?.episodes ?? []];
      const entries = (split ?? [{ title: production?.title || "", script: input.script }]).map(source => {
        const code = nextEpisodeCode(allocated);
        if (production && code !== input.episodeId) throw new Error("集号已变更，请重新生成制作提案。");
        const id = crypto.randomUUID();
        const request = { ...input, episodeId: code, style, script: source.script, workspaceRoot: workspaceRoot || undefined };
        const episode: ProjectEpisode = { id, code, title: source.title || `第 ${Number(code.slice(1))} 集`,
          template: "engine", script: source.script, outputKey: `${code}-${id}` };
        allocated.push(episode);
        return { episode, request };
      });
      if (workspaceRoot) {
        try {
          await Promise.all(entries.map(({ episode }) =>
            prepareWorkspace({ root: workspaceRoot, season: seasonTitle, episode: episode.code })));
        } catch (failure) {
          throw new Error(failure instanceof Error ? `工作区创建失败：${failure.message}` : "工作区创建失败。");
        }
      }
      const plans = await Promise.all(entries.map(({ request }) => previewEnginePlan(request)));
      const current = readProjects();
      const destination = current.find(project => project.id === existingId);
      if (existingId && !destination) throw new Error("这个系列项目已移除。");
      const created = entries.map(({ episode }) => episode);
      const usedCodes = new Set(destination?.episodes.map(episode => episode.code.toLowerCase()));
      if (created.some(episode => usedCodes.has(episode.code.toLowerCase()))) {
        throw new Error("集号已变更，请重新生成计划。");
      }
      const project = destination ? { ...destination, title: destination.title, workspaceRoot: workspaceRoot || destination.workspaceRoot,
        style: destination.style || inheritedStyle || style, episodes: [...destination.episodes, ...created] }
        : { id: crypto.randomUUID(), title, workspaceRoot: workspaceRoot || undefined, style, episodes: created };
      const next = destination ? current.map(entry => entry.id === destination.id ? project : entry) : [...current, project];
      const savedKeys: string[] = [];
      try {
        entries.forEach(({ episode, request }, index) => {
          const key = enginePlanStorageKey(episode.id);
          const ids = new Set(plans[index].nodes.map(node => node.id));
          const edits = Object.fromEntries(Object.entries(production?.edits ?? {}).filter(([id]) => ids.has(id)));
          localStorage.setItem(key, JSON.stringify({ request, plan: plans[index], edits, results: {} }));
          savedKeys.push(key);
        });
        saveProjects(next);
      } catch {
        try { savedKeys.forEach(key => localStorage.removeItem(key)); } catch { /* Browser storage is unavailable. */ }
        throw new Error("当前浏览器无法保存项目和画布。");
      }
      return { project, episode: created[0], projects: next };
    },
    onSuccess: ({ project, episode, projects: next }) => {
      setProjects(next);
      openProjectEpisode(project, episode);
    },
  });

  async function createDirectorProduction(change: DirectorChange, destination?: string) {
    if (!change.productionTitle) throw new Error("制作提案缺少单集标题，请重新生成。");
    await createFromShowrunner.mutateAsync({ projectId: destination, request: change.request,
      production: { title: change.productionTitle, edits: change.edits } });
  }

  const openFolderForm = (project?: SeriesProject) => {
    closeProjects();
    const current = project && readProjects().find(entry => entry.id === project.id);
    setFolderForm(current || project || "new");
    setFolderName("");
    setFolderCode(nextEpisodeCode((current ?? project)?.episodes));
    setFolderRoot((current ?? project)?.workspaceRoot ?? "");
    setFolderError("");
  };

  const submitFolder = async (event: FormEvent) => {
    event.preventDefault();
    const title = folderName.trim();
    const code = folderCode.trim();
    if (!title || !/^[\p{L}\p{N}_-]{1,32}$/u.test(code)) {
      setFolderError("请填写名称和有效集号（集号可含文字、字母、数字、横线或下划线）。");
      return;
    }
    if (!folderForm) return;
    const current = readProjects();
    const destination = folderForm === "new" ? undefined : current.find(entry => entry.id === folderForm.id);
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
      const workspaceRoot = folderRoot.trim() || destination?.workspaceRoot || "";
      if (workspaceRoot) {
        await prepareWorkspace({ root: workspaceRoot, season: (destination ?? { title }).title.trim() || title, episode: code });
      }
      const episodeId = crypto.randomUUID();
      const episode: ProjectEpisode = { id: episodeId, code, title: folderForm === "new" ? "第 1 集" : title,
        template: "engine", outputKey: `${code}-${episodeId}` };
      const project: SeriesProject = destination
        ? { ...destination, workspaceRoot: workspaceRoot || undefined, episodes: [...destination.episodes, episode] }
        : { id: crypto.randomUUID(), title, workspaceRoot: workspaceRoot || undefined, episodes: [episode] };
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
  const openRenameProject = (project: SeriesProject) => {
    setRenameTarget({ project });
    setRenameTitle(project.title);
    setRenameCode("");
    setRenameError("");
  };
  const openRenameEpisode = (project: SeriesProject, episode: ProjectEpisode) => {
    setRenameTarget({ project, episode });
    setRenameTitle(episode.title);
    setRenameCode(episode.code);
    setRenameError("");
  };
  const submitRename = async (event: FormEvent) => {
    event.preventDefault();
    if (!renameTarget) return;
    const title = renameTitle.trim();
    const code = renameCode.trim();
    if (!title || (renameTarget.episode && !/^[\p{L}\p{N}_-]{1,32}$/u.test(code))) {
      setRenameError("请填写名称，集号可含文字、字母、数字、横线或下划线。");
      return;
    }
    const current = readProjects();
    const stored = current.find(entry => entry.id === renameTarget.project.id);
    if (!stored) { setRenameError("项目已移除。"); return; }
    const episode = renameTarget.episode;
    if (episode && stored.episodes.some(row => row.id !== episode.id && row.code.toLowerCase() === code.toLowerCase())) {
      setRenameError("此系列已使用该集号。");
      return;
    }
    setRenameBusy(true);
    try {
      if (stored.workspaceRoot) {
        await renameWorkspace({
          root: stored.workspaceRoot,
          oldSeason: stored.title,
          newSeason: title,
          ...(episode ? { oldEpisode: episode.code, newEpisode: code } : {}),
        });
      }
      const project = episode
        ? { ...stored, title, episodes: stored.episodes.map(row => row.id === episode.id ? { ...row, title, code } : row) }
        : { ...stored, title };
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
    text: deleteTarget.episodeId ? "删除本集及其本地画布草稿？" : "删除整个项目及其所有单集和本地画布草稿？",
    error: deleteError, onCancel: () => setDeleteTarget(undefined), onConfirm: confirmDelete,
  };
  const projectMenu = <section id="workspace-projects" className="workspace-projects glass" aria-label="系列项目" popover="auto" ref={projectsPopover}
    onToggle={event => { if (event.target === event.currentTarget && event.newState === "closed") setDeleteTarget(undefined); }}>
    <div className="project-menu-heading"><strong>系列项目</strong>
      <Button type="button" variant="ghost" className="project-create-season" onClick={() => openFolderForm()}>
        <Plus size={15} />新建季
      </Button>
    </div>
    {projects.map(project => <ProjectFolder key={project.id} title={project.title} episodes={project.episodes} activeId={activeEpisode?.id}
      onOpen={episode => { closeProjects(); openProjectEpisode(project, episode); }} onAdd={() => openFolderForm(project)} onOpenRun={chooseRun}
      onDeleteProject={() => askToDelete(project.id)} onDelete={episode => askToDelete(project.id, episode.id)}
      onRenameProject={() => openRenameProject(project)} onRenameEpisode={episode => openRenameEpisode(project, episode)}
      confirmation={deleteTarget?.projectId === project.id ? confirmation : undefined} />)}
    <div className="project-menu-heading project-run-heading"><strong>后端任务</strong>
    </div>
    {history.data?.length ? history.data.map(item => <button type="button" key={item.runId}
      className={"episode-row" + (runId === item.runId ? " is-current" : "")} onClick={() => chooseRun(item.runId)}>
      <span className={"state-dot state-dot--" + (item.state === "succeeded" ? "ready" : item.state === "failed" ? "failed" : "waiting")} />
      <span>{displayRun(item)}</span><small>{runLabels[item.state]}</small>
    </button>) : <p className="project-menu-note">{history.isSuccess ? "尚无运行记录" : "运行记录暂时不可用"}</p>}
  </section>;
  const projectTitle = activeProject?.title.trim() || "工作台";
  const canvasHeading = <div className="workspace-title">
    <WorkspaceHomeLink />
    <Button type="button" variant="ghost" className="workspace-project-toggle" popoverTarget="workspace-projects" aria-label="项目">
      <ChevronLeft size={21} aria-hidden="true" /><span>{projectTitle}</span>
      {board.code && <span className="workspace-current-episode">
        <span className="episode-code">{board.code}</span><span className="workspace-current-episode-title">{board.title}</span>
      </span>}
    </Button>
  </div>;

  const boardVisible = visible && !compareId;
  return <>
    {compareId && <ComparePage key={compareId} groupId={compareId}
      onBack={() => replaceWorkspaceLocation(withOpenDirector(canvasHref))} onOpenRun={chooseRun} />}
    <WorkspaceShell editing={editingOpen || isPrevisPage}
      hidden={!boardVisible}>
      {boardVisible && !editingOpen && !isPrevisPage && projectMenu}
      {!activeEpisode ? <section className="workspace-empty-canvas">
        <h1>先创建一个画布</h1>
        <p>节点必须属于一个单集。请先新建系列项目或单集，再进入画布添加节点。</p>
        <div>
          <Button type="button" variant="primary" onClick={() => openFolderForm()}>新建系列项目</Button>
          {projects.map(project => <Button type="button" variant="ghost" key={project.id}
            onClick={() => openFolderForm(project)}>在「{project.title}」新建单集</Button>)}
        </div>
      </section> : boards.map(({ project, episode, href, onSurface }) => <EngineWorkspace key={episode.id}
        id={episode.id} code={episode.code || "E01"} title={project?.title.trim() || "工作台"}
        presetType={enginePreset(episode.template)} canvasHref={href} canvasHeading={onSurface ? canvasHeading : null}
        sourceScript={episode.script} textModels={catalog.data?.textModels}
        imageServices={[...catalog.data?.imageServices ?? [], ...catalog.data?.canvasImageModels ?? []]}
        mediaModels={catalog.data?.canvasMediaModels} visionModels={catalog.data?.canvasVisionModels}
        series={project && { key: project.id, title: project.title, style: projectStyle(project), workspaceRoot: project.workspaceRoot, episodes: project.episodes }}
        visible={onSurface && boardVisible}
        previs={onSurface && isPrevisPage ? { nodeId: previsNodeId, shotId: previsShotId } : undefined}
        editing={onSurface && editingOpen ? { nodeId: editingNodeId, onClose: closeEditing } : undefined}
        showrunner={director && directorBoardId === episode.id ? {
          open: true, host: director.host, view: director.view, onToggleView: director.onToggleView,
          onClose: director.onClose, onExpression: director.onExpression,
          canvasProjects: projects, surfaceCanvasId: board.id, onChooseCanvas: (projectId, episodeId) =>
            setOtherCanvas(episodeId === board.id ? undefined : { anchor: directorAnchor, projectId, episodeId }),
          openCanvas: keepDirector => {
            if (keepDirector) setOtherCanvas(undefined);
            openWorkspaceLocation(keepDirector ? withOpenDirector(href) : href);
          },
          createEpisodes: (request, episodes) => createFromShowrunner.mutate({ projectId: project?.id, request, episodes }),
          nextEpisodeId: () => nextEpisodeCode(readProjects().find(entry => entry.id === project?.id)?.episodes),
          createProduction: change => createDirectorProduction(change, project?.id),
          seriesPending: createFromShowrunner.isPending, seriesError: createFromShowrunner.error?.message,
        } : undefined} />)}
    </WorkspaceShell>
    <Modal open={!!folderForm} onOpenChange={open => { if (!open) setFolderForm(undefined); }}
      title={folderForm === "new" ? "新建系列项目" : "新建单集"}>
      <form className="run-form" onSubmit={submitFolder}>
        <label>{folderForm === "new" ? "系列名称" : "单集名称"}<WrappingInput value={folderName} onValueChange={setFolderName} maxLength={80} required /></label>
        <label>{folderForm === "new" ? "首集集号" : "集号"}<input value={folderCode} onChange={event => setFolderCode(event.target.value)} maxLength={32} required /></label>
        <label>工作区文件夹（选填）<div className="workspace-folder-input">
          <input value={folderRoot} onChange={event => setFolderRoot(event.target.value)} placeholder="例如 D:\AI\短剧工作区" />
          <Button type="button" variant="ghost" disabled={folderBusy} onClick={() => {
            const api = (window as Window & { pywebview?: { api?: { window_action?: (action: string) => Promise<boolean | string> } } })
              .pywebview?.api?.window_action;
            if (!api) { setFolderError("当前浏览器环境不能打开系统文件夹选择器，请直接填写路径。"); return; }
            void api("choose-folder").then(path => { if (typeof path === "string" && path) setFolderRoot(path); }).catch(() => undefined);
          }}>选择…</Button>
        </div></label>
        <p className="run-hint">会自动创建「季 / 集 / 角色、场景、道具、白模、首帧、视频、对白、配乐、成片、封面」图片和音视频文件夹；剧本、分镜等文字产物留在画布。</p>
        {folderError && <p className="form-error" role="alert">{folderError}</p>}
        <div className="form-actions"><Button type="submit" variant="primary" disabled={folderBusy}>
          {folderBusy ? "正在创建工作区…" : "创建"}</Button></div>
      </form>
    </Modal>
    <Modal open={!!renameTarget} onOpenChange={open => { if (!open && !renameBusy) setRenameTarget(undefined); }}
      title={renameTarget?.episode ? "重命名单集" : "重命名系列项目"}>
      <form className="run-form" onSubmit={submitRename}>
        <label>{renameTarget?.episode ? "单集名称" : "系列名称"}
          <WrappingInput value={renameTitle} onValueChange={setRenameTitle} maxLength={80} required />
        </label>
        {renameTarget?.episode && <label>集号<input value={renameCode} onChange={event => setRenameCode(event.target.value)} maxLength={32} required /></label>}
        {renameTarget?.project.workspaceRoot && <p className="run-hint">工作区里的「{renameTarget.project.title}」文件夹会一起改名。</p>}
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
