import { launchEditor, useExternalPreference, useProjectEditor } from "../shared/api/externalEditors";
import { useBlenderPlugin } from "../shared/api/blender";
import { lazy, Suspense, useState, useSyncExternalStore, type RefCallback } from "react";
import { Play } from "lucide-react";
import { flushSync } from "react-dom";
import { readProjects, type SeriesProject } from "./workspace/projects";
import { TaskCenter } from "../features/runs/TaskCenter";
import { DesktopWindowControls } from "./DesktopWindowControls";

const AssetLibrary = lazy(() => import("../features/canvas/SeriesAssetLibrary").then(({ SeriesAssetLibrary }) =>
  ({ default: SeriesAssetLibrary })));

const routeChange = "little-crew:workspace-route";
const directorPath = "/workspace/director";
const lastEpisodeKey = "lc-active-episode";
const workspacePaths = new Set(["/workspace", "/workspace/previs", "/workspace/editing"]);
export type DirectorView = "compact" | "side";

export function directorView(url: URL): DirectorView {
  return url.searchParams.get("view") === "compact" ? "compact" : "side";
}

export function isDirectorLocation(url: URL) {
  return url.pathname === directorPath || url.pathname === "/workspace" && url.searchParams.get("showrunner") === "1";
}

export function directorSurfaceHref(url: URL) {
  if (!isDirectorLocation(url)) return url.pathname + url.search;
  const source = localUrl(url.pathname === "/workspace" ? url.href : url.searchParams.get("surface"));
  const target = source && (workspacePaths.has(source.pathname) || ["/", "/settings"].includes(source.pathname))
    ? source : new URL("/workspace", location.origin);
  target.searchParams.delete("showrunner");
  if (workspacePaths.has(target.pathname) && url.searchParams.has("project")) {
    for (const key of ["project", "episode"]) {
      const value = url.searchParams.get(key);
      if (value) target.searchParams.set(key, value);
      else target.searchParams.delete(key);
    }
  }
  return target.pathname + target.search;
}

function localUrl(value: string | null) {
  if (!value) return;
  try {
    const url = new URL(value, location.origin);
    if (url.origin === location.origin) return url;
  } catch { /* Fall back to the workbench for an invalid location. */ }
}

export function rememberWorkspaceEpisode(project: string, episode: string) {
  try {
    const value = new URLSearchParams({ project, episode }).toString();
    sessionStorage.setItem(lastEpisodeKey, value);
    localStorage.setItem(lastEpisodeKey, value);
  } catch { /* The current URL still carries the episode. */ }
}

export function rememberedWorkspaceEpisode(): { project?: string; episode?: string } {
  try {
    const params = new URLSearchParams(localStorage.getItem(lastEpisodeKey) || sessionStorage.getItem(lastEpisodeKey) || "");
    return { project: params.get("project") || undefined, episode: params.get("episode") || undefined };
  } catch { return {}; }
}

export function workspaceDirectorHref(href: string, episodeContext?: URL, view = episodeContext ? directorView(episodeContext) : "side") {
  const surface = new URL(href, location.origin);
  surface.searchParams.delete("showrunner");
  const settingsBack = surface.pathname === "/settings" ? localUrl(surface.searchParams.get("back")) : undefined;
  const params = settingsBack && workspacePaths.has(settingsBack.pathname)
    ? settingsBack.searchParams : surface.searchParams;
  const inheritedProject = episodeContext?.searchParams.get("project");
  let projectId = params.get("project") ?? inheritedProject;
  let episodeId = params.get("episode") ?? (projectId === inheritedProject ? episodeContext?.searchParams.get("episode") : undefined);
  if (!projectId && !workspacePaths.has(surface.pathname) && !episodeContext) {
    const remembered = rememberedWorkspaceEpisode();
    const projects = readProjects();
    const project = projects.find(entry => entry.id === remembered.project) ?? projects.find(entry => entry.episodes.length);
    projectId = project?.id;
    episodeId = project?.episodes.find(entry => entry.id === remembered.episode)?.id ?? project?.episodes[0]?.id;
  }
  const query = new URLSearchParams({ surface: surface.pathname + surface.search });
  if (view === "compact") query.set("view", view);
  if (projectId) query.set("project", projectId);
  if (episodeId) query.set("episode", episodeId);
  return directorPath + "?" + query.toString();
}

export function withOpenDirector(href: string, locationHref = currentLocation()) {
  const current = new URL(locationHref, location.origin);
  return isDirectorLocation(current) ? workspaceDirectorHref(href, current) : href;
}

export function replaceWorkspaceLocation(href: string, state: object = {}) {
  window.history.replaceState(state, "", href);
  window.dispatchEvent(new Event(routeChange));
}

export function openWorkspaceLocation(href: string) {
  if (href === currentLocation()) return;
  window.history.pushState({ workspaceFrom: currentLocation() }, "", href);
  window.dispatchEvent(new Event(routeChange));
}

export function openPrevisFromCanvas(href: string, media?: HTMLElement | null) {
  href = withOpenDirector(href);
  if (href === currentLocation()) return;
  if (!(media instanceof HTMLImageElement || media instanceof HTMLVideoElement)) {
    openWorkspaceLocation(href);
    return;
  }

  const origin = media.getBoundingClientRect();
  const frame = capturePrevisFrame(media);
  flushSync(() => openWorkspaceLocation(href));
  const target = document.querySelector<HTMLElement>("[data-previs-video] .media-preview");
  if (!frame || !target || !origin.width || !origin.height) return;

  const destination = target.getBoundingClientRect();
  if (!destination.width || !destination.height) return;
  const ratio = origin.width / origin.height;
  const width = Math.min(destination.width, destination.height * ratio);
  const height = width / ratio;
  const x = destination.x + (destination.width - width) / 2;
  const y = destination.y + (destination.height - height) / 2;
  frame.className = "previs-video-flyout";
  frame.setAttribute("aria-hidden", "true");
  Object.assign(frame.style, { left: `${origin.x}px`, top: `${origin.y}px`, width: `${origin.width}px`, height: `${origin.height}px` });
  frame.style.setProperty("--previs-video-end", `translate(${x - origin.x}px, ${y - origin.y}px) scale(${width / origin.width})`);
  const cleanup = () => {
    frame.remove();
    target.classList.remove("previs-video-arriving");
  };
  frame.addEventListener("animationend", cleanup, { once: true });
  frame.addEventListener("animationcancel", cleanup, { once: true });
  target.classList.add("previs-video-arriving");
  document.body.append(frame);
}

function capturePrevisFrame(media: HTMLImageElement | HTMLVideoElement) {
  if (media instanceof HTMLVideoElement && media.videoWidth && media.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
    const frame = document.createElement("canvas");
    frame.width = media.videoWidth;
    frame.height = media.videoHeight;
    const context = frame.getContext("2d");
    if (context) {
      context.drawImage(media, 0, 0);
      return frame;
    }
  }
  const src = media instanceof HTMLImageElement ? media.currentSrc || media.src : media.poster;
  if (!src) return;
  const frame = new Image();
  frame.src = src;
  return frame;
}

function subscribe(onChange: () => void) {
  window.addEventListener(routeChange, onChange);
  window.addEventListener("popstate", onChange);
  return () => {
    window.removeEventListener(routeChange, onChange);
    window.removeEventListener("popstate", onChange);
  };
}

function currentLocation() {
  return location.pathname + location.search;
}

export function useWorkspaceLocation() {
  return useSyncExternalStore(subscribe, currentLocation);
}

export function workspacePrevisHref(href: string, nodeId?: string, shotId?: string) {
  const url = new URL(href, location.origin);
  url.pathname = "/workspace/previs";
  url.searchParams.delete("compare");
  url.searchParams.delete("showrunner");
  url.searchParams.delete("editing");
  if (nodeId) url.searchParams.set("node", nodeId);
  else url.searchParams.delete("node");
  if (shotId) url.searchParams.set("shot", shotId);
  else url.searchParams.delete("shot");
  return url.pathname + url.search;
}

export function workspaceEditingHref(href: string, nodeId?: string) {
  const url = new URL(href, location.origin);
  url.pathname = "/workspace/editing";
  url.searchParams.delete("compare");
  url.searchParams.delete("showrunner");
  url.searchParams.delete("shot");
  if (nodeId) url.searchParams.set("node", nodeId);
  else url.searchParams.delete("node");
  url.searchParams.delete("editing");
  return url.pathname + url.search;
}

export function isWorkspaceEditing(url: URL) {
  return url.pathname === "/workspace/editing" || url.pathname === "/workspace" && url.searchParams.get("editing") === "1";
}

export function AppNavigation({ actionHostRef }: { actionHostRef: RefCallback<HTMLDivElement> }) {
  const [library, setLibrary] = useState<{ project: SeriesProject; code: string }>();
  const href = useWorkspaceLocation();
  const route = new URL(href, location.origin);
  const director = isDirectorLocation(route);
  const surface = directorSurfaceHref(route);
  const url = new URL(surface, location.origin);
  const inWorkspace = url.pathname.startsWith("/workspace");
  const compare = url.searchParams.has("compare");
  const page = url.pathname === "/workspace/previs" ? "previs" : inWorkspace
    ? isWorkspaceEditing(url) ? "editing" : "workspace"
    : url.pathname === "/settings" ? "settings" : "home";
  const back = url.searchParams.get("back");
  const from = inWorkspace ? surface : page === "settings" && back && /^\/workspace(?:\/(?:previs|editing))?(?:\?|$)/.test(back) ? back : "/workspace";
  const canvas = new URL(from, location.origin);
  if (director && !canvas.searchParams.has("project")) {
    for (const key of ["project", "episode"]) {
      const value = route.searchParams.get(key);
      if (value) canvas.searchParams.set(key, value);
    }
  }
  canvas.pathname = "/workspace";
  canvas.searchParams.delete("node");
  canvas.searchParams.delete("shot");
  canvas.searchParams.delete("showrunner");
  canvas.searchParams.delete("editing");
  const workspace = canvas.pathname + canvas.search;
  const blenderPlugin = useBlenderPlugin();
  const [directPrevis] = useExternalPreference("blender");
  const [directEditing] = useExternalPreference("openfilm");
  const projects = readProjects();
  const remembered = rememberedWorkspaceEpisode();
  const projectId = canvas.searchParams.get("project") ?? remembered.project;
  const assetProject = projectId ? projects.find(project => project.id === projectId) : projects.find(project => project.episodes.length);
  const episodeId = canvas.searchParams.get("episode") ?? remembered.episode;
  const assetEpisode = assetProject?.episodes.find(episode => episode.id === episodeId) ?? assetProject?.episodes[0];
  const editor = useProjectEditor(assetProject?.id);
  const settings = "/settings" + (inWorkspace || back ? "?back=" + encodeURIComponent(from) : "");
  const pluginSettings = (plugin: string) => settings + (settings.includes("?") ? "&" : "?") + "plugin=" + plugin;
  const needsPrevis = !blenderPlugin.data?.enabled;
  const needsEditor = !editor.available.openfilm && !editor.available.jianying;
  const items = [
    { id: "home", title: "首页", href: "/" },
    { id: "workspace", title: "工作台", href: workspace },
    { id: "previs", title: "预演台", setup: needsPrevis,
      href: needsPrevis ? pluginSettings("blender") : page === "previs" ? surface : workspacePrevisHref(workspace) },
    { id: "editing", title: "剪辑台", setup: needsEditor,
      href: needsEditor ? pluginSettings("editing") : page === "editing" ? surface : workspaceEditingHref(workspace) },
    { id: "settings", title: "设置", href: settings },
  ];

  const fallbackAction = page === "previs" ? "渲染" : page === "editing" ? "导出" : "运行";

  const links = items.map(item => <a className="app-nav-link" key={item.id} href={director ? workspaceDirectorHref(item.href, route) : item.href}
      aria-current={item.id === page ? "page" : undefined}
      title={item.setup ? item.id === "previs" ? "设置 Blender 白模预演" : "设置剪映或 OpenFilm" : undefined}
      onClick={event => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        if (item.setup) {
          event.preventDefault();
          openWorkspaceLocation(director ? workspaceDirectorHref(item.href, route) : item.href);
          return;
        }
        const tool = item.id === "previs" && directPrevis && blenderPlugin.data?.enabled ? "blender"
          : item.id !== "editing" ? undefined : !editor.ready ? "choose-editor"
          : editor.value === "jianying" ? "jianying" : directEditing ? "openfilm" : undefined;
        if (tool) {
          event.preventDefault();
          if (!assetProject || !assetEpisode) { openWorkspaceLocation("/workspace"); return; }
          const destination = new URL(workspace, location.origin);
          destination.searchParams.delete("compare");
          destination.searchParams.set("project", assetProject.id);
          destination.searchParams.set("episode", assetEpisode.id);
          const target = destination.pathname + destination.search;
          if (page !== "workspace" || compare || projectId !== assetProject.id || episodeId !== assetEpisode.id)
            openWorkspaceLocation(director ? workspaceDirectorHref(target, route) : target);
          launchEditor(tool, assetEpisode.id, item.id === page ? url.searchParams.get("node") ?? undefined : undefined);
          return;
        }
        if (!director && (item.id !== "editing" || page !== "workspace" || compare)) return;
        event.preventDefault();
        if (item.id !== page) openWorkspaceLocation(director ? workspaceDirectorHref(item.href, route) : item.href);
      }}>{item.title}</a>);

  const libraryLink = <button type="button" className="app-nav-link" disabled={!assetProject || !assetEpisode}
    title={!assetEpisode ? "请先创建或选择项目" : undefined}
    onClick={() => { if (assetProject && assetEpisode) setLibrary({ project: assetProject, code: assetEpisode.code }); }}>资产库</button>;
  return <>
    <nav className="app-nav" aria-label="主导航">
      <div className="app-nav-side">
        {links.slice(0, 2)}
        {libraryLink}
      </div>
      <div className="app-nav-action-slot">
        <div className="app-nav-action" ref={actionHostRef} />
        <button type="button" className="app-nav-primary app-nav-action-fallback" disabled><Play size={14} />{fallbackAction}</button>
      </div>
      <div className="app-nav-side">
        {links.slice(2)}
      </div>
    </nav>
    <TaskCenter navigate={openWorkspaceLocation} />
    <DesktopWindowControls />
    {library && <Suspense fallback={null}><AssetLibrary key={library.project.id} canvas={page === "workspace"}
      series={{ ...library.project, key: library.project.id }} episode={library.code} onClose={() => setLibrary(undefined)} /></Suspense>}
  </>;
}
