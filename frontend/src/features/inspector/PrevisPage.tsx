import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Box, ChevronDown, ChevronUp, Clapperboard, Play, Plus, SlidersHorizontal, TextCursorInput, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPrevisProject, seriesAssetsKey, type AssetSource, type PrevisLayout } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import { StudioHeading } from "../../shared/ui/WorkspaceHeading";
import type { PrevisSession } from "../canvas/graphDraft";
import { applyPrevisEdit } from "../canvas/nodeWorkflow";
import { NavigationAction } from "../../app/NavigationAction";
import type { SeriesContext } from "../canvas/SeriesAssetLibrary";
import { PrevisEditor, type PrevisReference } from "./PrevisEditor";
import { PrevisViewport, type PrevisSelection } from "./PrevisViewport";
import "./previs.css";

export type LivePrevis = { completed: number; total: number; layouts: PrevisLayout[] };
export type PrevisGenerated = (layouts: PrevisLayout[]) => void;

function LiveLayoutViewer({ live, stage, previous, pinned, onPin }: {
  live?: LivePrevis; stage?: string; previous: PrevisLayout[]; pinned: string; onPin: (shot: string) => void;
}) {
  const [selection, setSelection] = useState<PrevisSelection>();
  const layouts = live?.layouts ?? previous;
  const layout = layouts.find(shot => shot.shotId === pinned) ?? layouts.at(-1);
  const progress = live ? `正在生成白模布局 · ${live.completed} / ${live.total} 镜` : stage || "正在准备镜头表…";
  if (!layout) return <section className="previs-page-empty" role="status">
    <Clapperboard size={26} aria-hidden="true" /><h2>{progress}</h2>
    <p>首个镜头的机位和角色站位生成后，会直接显示在三维视口。</p>
  </section>;
  return <section className="previs-editor previs-live" aria-label="白模实时预览">
    <div className="previs-topbar studio-glass">
      <label className="previs-shot-control">实时查看
        <select value={pinned} onChange={event => { onPin(event.target.value); setSelection(undefined); }}>
          <option value="">跟随最新镜头</option>
          {layouts.map(shot => <option key={shot.shotId} value={shot.shotId}>{shot.shotId}</option>)}
        </select>
      </label>
      <div className="previs-live-progress">
        <p className="previs-live-status" role="status" aria-live="polite">{progress}{!live && " · 显示上次布局"}</p>
        {live && <progress value={live.completed} max={live.total} aria-label="白模布局进度" />}
      </div>
    </div>
    <div className="previs-stage">
      <PrevisViewport layout={layout} selected={selection} onSelect={setSelection} onTransform={() => {}} disabled />
    </div>
  </section>;
}

export function PrevisPage({ title, code, node, nodes, nodeId, initialShot, onSelectNode, backHref, onBack, basis, layouts, session,
  shotOptions, running, hasShotInput, inputs, modelPickers, modelParameters, error, onGenerate, updateSession, onAddNode, adding, generating, live, stage,
  assetSource, workspaceId, series, references }: {
  title: string; code: string; node?: string; backHref: string; onBack: () => void;
  nodes?: { id: string; title: string }[]; nodeId?: string; initialShot?: string; onSelectNode?: (id: string) => void;
  basis: string; layouts: PrevisLayout[]; session?: PrevisSession;
  shotOptions?: { shotId?: string; description?: string }[]; running: boolean; hasShotInput: boolean;
  inputs?: ReactNode; modelPickers?: ReactNode; modelParameters?: ReactNode;
  error?: string; onGenerate: (onGenerated: PrevisGenerated) => void;
  updateSession: (change: (previous?: PrevisSession) => PrevisSession | undefined) => void;
  onAddNode?: () => void; adding?: boolean;
  generating?: boolean; live?: LivePrevis; stage?: string;
  assetSource?: AssetSource; workspaceId: string; series?: SeriesContext; references?: PrevisReference[];
}) {
  const [pinned, setPinned] = useState("");
  const [setupOpen, setSetupOpen] = useState(false);
  const [dockTab, setDockTab] = useState<"input" | "model">();
  const storage = "lc-previs-space:" + workspaceId;
  const readStandalone = (key: string) => {
    try { return JSON.parse(localStorage.getItem(key) || "null") as PrevisSession | null; }
    catch { return null; }
  };
  const [standalone, setStandalone] = useState(() => readStandalone(storage) ?? undefined);
  const savedStandalone = useRef(standalone);
  const [saveError, setSaveError] = useState("");
  useEffect(() => {
    savedStandalone.current = readStandalone(storage) ?? undefined;
    setStandalone(savedStandalone.current);
  }, [storage]);
  function updateStandAlone(change: Parameters<typeof updateSession>[0]) {
    const next = change(savedStandalone.current);
    savedStandalone.current = next;
    setStandalone(next);
    try { localStorage.setItem(storage, JSON.stringify(next ?? null)); setSaveError(""); }
    catch { setSaveError("当前浏览器无法保存白模场景。"); }
  }
  const client = useQueryClient();
  const project = useMutation({
    mutationFn: (layouts: PrevisLayout[]) => createPrevisProject(layouts, assetSource),
    onSuccess: () => { if (assetSource) void client.invalidateQueries({ queryKey: seriesAssetsKey(assetSource.seriesKey) }); },
  });
  const activeSession = session ?? (!layouts.length && standalone ? { ...standalone, basis } : undefined);
  const currentLayouts = activeSession?.layouts ?? layouts;
  const ready = currentLayouts.length > 0;
  const busy = running || project.isPending;
  const generate = () => {
    setPinned("");
    project.reset();
    onGenerate(generated => {
      if (generated.length) project.mutate(generated);
    });
  };
  const exportCurrent = () => project.mutate(currentLayouts.map(layout => applyPrevisEdit(layout, activeSession?.edits[layout.shotId])));
  const projectStatus = project.isPending ? "正在创建 Blender 工程…"
    : project.error ? "工程创建失败" : project.data ? "工程已保存" : "";
  const canAddNode = !node && !!onAddNode;
  function toggleDock(tab: "input" | "model") {
    setSetupOpen(false);
    setDockTab(current => current === tab ? undefined : tab);
  }
  const dock = (inputs || canAddNode) && <section className="engine-inspector previs-input-dock" aria-label="预演台镜头设置">
    <div className="engine-panel-tabs" role="group" aria-label="镜头设置" data-input-only={!modelParameters || undefined}>
      <button type="button" aria-expanded={dockTab === "input"} onClick={() => toggleDock("input")}>
        <TextCursorInput size={16} aria-hidden="true" />输入
      </button>
      {modelParameters && <button type="button" aria-expanded={dockTab === "model"} onClick={() => toggleDock("model")}>
        <SlidersHorizontal size={16} aria-hidden="true" />模型参数
      </button>}
      <button type="button" className="engine-collapse-panel" aria-label={dockTab ? "收起镜头设置" : "展开镜头设置"}
        onClick={() => toggleDock(dockTab ?? "input")}>
        {dockTab ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronUp size={16} aria-hidden="true" />}
      </button>
    </div>
    {dockTab && <div className="engine-panel-body">
      <div className="engine-inspector-fields previs-node-inputs">
        {dockTab === "model" ? <div className="engine-model-settings">{modelParameters}</div> : inputs}
        {dockTab === "input" && canAddNode &&
          <Button type="button" variant="ghost" onClick={onAddNode} disabled={adding || busy}>
            <Plus size={15} />{adding ? "添加中…" : "添加白模布局节点"}
          </Button>}
      </div>
      {modelPickers && <div className="engine-input-footer engine-input-footer--models">{modelPickers}</div>}
    </div>}
  </section>;
  return <main className="previs-page">
    <header className="workspace-header">
      <StudioHeading name="白模预演台" title={title} code={code} backHref={backHref} onBack={onBack} />
    </header>
    {generating && <NavigationAction><Button type="button" variant="primary" className="app-nav-primary" disabled>
      <Clapperboard size={14} aria-hidden="true" />渲染
    </Button></NavigationAction>}
    <div className="previs-content">
      {(error || saveError) && <p className="form-error previs-page-error" role="alert">{error || saveError}</p>}
      {generating ? <LiveLayoutViewer live={live} stage={stage} previous={layouts} pinned={pinned} onPin={setPinned} />
        : <PrevisEditor key={basis} basis={basis} layouts={layouts} session={activeSession} initialShot={pinned || initialShot}
          updateSession={node ? change => updateSession(previous => change(previous ?? activeSession)) : updateStandAlone}
          shotOptions={shotOptions} running={busy} assetSource={assetSource} series={series} references={references}
          dock={dock}
          controls={<Button type="button" variant="ghost" aria-pressed={setupOpen} onClick={() => {
            if (!setupOpen) setDockTab(undefined);
            setSetupOpen(value => !value);
          }}>布局与 Blender</Button>}
          setup={setupOpen && <aside className="previs-setup studio-glass" aria-label="布局与 Blender">
            <header><strong>布局与 Blender</strong>
              <Button type="button" variant="ghost" aria-label="收起布局设置" onClick={() => setSetupOpen(false)}><X size={16} /></Button>
            </header>
            {nodes && nodes.length > 1 && <label className="previs-node-control">布局节点
              <select value={nodeId} onChange={event => onSelectNode?.(event.target.value)}>
                {nodes.map(option => <option key={option.id} value={option.id}>{option.title}</option>)}
              </select>
            </label>}
            {projectStatus && <p className="previs-project-status" role="status">{projectStatus}</p>}
            {project.error && <p className="form-error" role="alert">{project.error.message}</p>}
            {project.data && <div className="previs-project-path">
              {!project.data.opened && <p role="alert">Blender 未启动，请手动打开工程。</p>}
              <code>{project.data.path}</code>
            </div>}
            <div className="previs-workflow-actions">
              {!node && onAddNode && <Button type="button" variant="ghost" onClick={onAddNode} disabled={adding || busy}>
                <Plus size={15} />{adding ? "添加中…" : "添加白模布局节点"}
              </Button>}
              {hasShotInput && <Button type="button" variant="ghost" onClick={generate} disabled={busy}>
                <Play size={15} />生成布局并打开 Blender
              </Button>}
              {ready && <Button type="button" variant="primary" onClick={exportCurrent} disabled={busy}>
                <Box size={15} />创建可编辑 .blend
              </Button>}
            </div>
          </aside>} />}
    </div>
  </main>;
}
