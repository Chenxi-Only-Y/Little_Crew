import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Component, lazy, Suspense, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import type { CharacterState } from "@aora-bot/react";
import "@xyflow/react/dist/style.css";
import { Home } from "./app/home/Home";
import { AppNavigation, directorSurfaceHref, directorView, isDirectorLocation, openWorkspaceLocation, replaceWorkspaceLocation,
  useWorkspaceLocation, workspaceDirectorHref } from "./app/AppNavigation";
import { NavigationActionHost } from "./app/NavigationAction";
import { CustomSelectLayer } from "./shared/ui/CustomSelectLayer";
import { DirectorCompanion } from "./app/DirectorCompanion";
import "@aora-bot/react/styles.css";
import "@fontsource-variable/inter";
import "@fontsource-variable/stack-sans-headline";
import "./shared/theme/styles.css";

const Workspace = lazy(() => import("./app/workspace/Workspace").then(({ Workspace }) => ({ default: Workspace })));
const Settings = lazy(() => import("./app/settings/Settings").then(({ Settings }) => ({ default: Settings })));
const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 5000, refetchOnWindowFocus: false } } });

class AppBoundary extends Component<{ children: ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (!this.state.failed) return this.props.children;
    return <main className="workspace-loading" role="alert">
      <h2>页面未能加载</h2>
      <p>可重新打开当前页面，或返回首页。已保存的项目会保留。</p>
      <button type="button" onClick={() => window.location.reload()}>重新加载</button>
      <a href="/">返回首页</a>
    </main>;
  }
}

function App() {
  const href = useWorkspaceLocation();
  const route = new URL(href, location.origin);
  const directorOpen = isDirectorLocation(route);
  const view = directorView(route);
  const surfaceHref = directorSurfaceHref(route);
  const surface = new URL(surfaceHref, location.origin);
  const workspaceVisible = surface.pathname.startsWith("/workspace");
  const settingsVisible = surface.pathname === "/settings";
  const [actionHost, setActionHost] = useState<HTMLDivElement | null>(null);
  const [directorHost, setDirectorHost] = useState<HTMLDivElement | null>(null);
  const [expression, setExpression] = useState<CharacterState>();

  function closeDirector() {
    if (window.history.state?.workspaceFrom === surfaceHref) window.history.back();
    else replaceWorkspaceLocation(surfaceHref);
  }

  function toggleDirectorView() {
    replaceWorkspaceLocation(workspaceDirectorHref(surfaceHref, route, view === "side" ? "compact" : "side"), window.history.state);
  }

  function wakeDirector() {
    if (directorOpen) {
      if (view === "side") toggleDirectorView();
      else closeDirector();
    } else openWorkspaceLocation(workspaceDirectorHref(surfaceHref, undefined, "compact"));
  }

  return <NavigationActionHost.Provider value={actionHost}>
    <AppNavigation actionHostRef={setActionHost} />
    <CustomSelectLayer />
    {!workspaceVisible && !settingsVisible && <Home />}
    {settingsVisible && <Suspense fallback={<p className="workspace-loading" role="status">正在打开设置…</p>}>
      <Settings plugin={surface.searchParams.get("plugin")} />
    </Suspense>}
    {(workspaceVisible || directorOpen) && <Suspense fallback={<p className="workspace-loading" role="status">正在加载项目…</p>}>
      <Workspace surfaceHref={surfaceHref} visible={workspaceVisible}
        director={directorOpen ? { host: directorHost, view, onToggleView: toggleDirectorView, onClose: closeDirector,
          onExpression: setExpression } : undefined} />
    </Suspense>}
    <div className="workspace-director-dock" id="xiaodao-chat" data-view={view} hidden={!directorOpen} ref={setDirectorHost} />
    <DirectorCompanion awake={directorOpen && view === "compact"} expression={directorOpen ? expression : undefined} onWake={wakeDirector} />
  </NavigationActionHost.Provider>;
}

const root = document.getElementById("root");
if (!root) throw new Error("工作台根元素缺失");
createRoot(root).render(<AppBoundary><QueryClientProvider client={queryClient}><App /></QueryClientProvider></AppBoundary>);

