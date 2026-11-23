import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/style.css";
import { Home } from "./app/home/Home";
import { AppNavigation } from "./app/AppNavigation";
import "./shared/theme/styles.css";

const Workspace = lazy(() => import("./app/workspace/Workspace").then(({ Workspace }) => ({ default: Workspace })));
const Settings = lazy(() => import("./app/settings/Settings").then(({ Settings }) => ({ default: Settings })));
const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 5000, refetchOnWindowFocus: false } } });
const root = document.getElementById("root");
if (!root) throw new Error("工作台根元素缺失");
createRoot(root).render(<QueryClientProvider client={queryClient}>
  <AppNavigation />
  {location.pathname === "/settings" ? (
    <Suspense fallback={<p className="workspace-loading" role="status">正在打开设置…</p>}><Settings /></Suspense>
  ) : location.pathname.startsWith("/workspace") ? (
    <Suspense fallback={<p className="workspace-loading" role="status">正在打开工作台…</p>}><Workspace /></Suspense>
  ) : <Home />}
</QueryClientProvider>);
