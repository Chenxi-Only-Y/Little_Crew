import { useSyncExternalStore } from "react";

const routeChange = "little-crew:workspace-route";

export function replaceWorkspaceLocation(href: string) {
  window.history.replaceState({}, "", href);
  window.dispatchEvent(new Event(routeChange));
}

export function openWorkspaceLocation(href: string) {
  if (href === currentLocation()) return;
  window.history.pushState({ workspaceFrom: currentLocation() }, "", href);
  window.dispatchEvent(new Event(routeChange));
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

export function AppNavigation() {
  const href = useWorkspaceLocation();
  const url = new URL(href, location.origin);
  if (url.pathname === "/workspace/previs") return null;
  const page = url.pathname.startsWith("/workspace") ? "workspace"
    : url.pathname === "/settings" ? "settings" : "home";
  const back = url.searchParams.get("back");
  const workspace = page === "workspace" ? href : page === "settings" && back?.startsWith("/workspace?") ? back : "/workspace";
  const items = [
    { id: "home", title: "首页", href: "/" },
    { id: "workspace", title: "工作台", href: workspace },
    { id: "settings", title: "设置", href: page === "workspace" ? "/settings?back=" + encodeURIComponent(href) : "/settings" },
  ];

  return <nav className="app-nav" aria-label="主导航">
    {items.map(item => <a key={item.id} href={item.href} aria-current={item.id === page ? "page" : undefined}>{item.title}</a>)}
  </nav>;
}
