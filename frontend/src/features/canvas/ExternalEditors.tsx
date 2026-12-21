import { lazy, useEffect, useState, type ReactNode } from "react";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { renderPrevisPreview } from "../../shared/api/client";
import { BlenderLive } from "../inspector/BlenderLive";
import { makeShot } from "../inspector/PrevisEditor";
import type { PrevisSession } from "./graphDraft";
import { applyPrevisEdit, previsRevision } from "./nodeWorkflow";
import "./externalEditors.css";

export type DockProps = { onClose: () => void; onInternal: () => void };
export function Dock({ title, onClose, children, activity }: { title: string; activity?: string; children: ReactNode; onClose: () => void }) {
  const [folded, setFolded] = useState(false);
  const minimized = !!activity && folded;
  useEffect(() => { if (!activity) setFolded(false); }, [activity]);
  return <aside className="external-editor" aria-label={title} data-folded={minimized} data-film={activity !== undefined}>
    <header><strong>{title}</strong>
      {activity ? <>
        {minimized && <span role="status">{activity}</span>}
        <button aria-label={minimized ? "展开剪辑进度" : "收起并继续剪辑"} onClick={() => setFolded(!folded)}>
          {minimized ? <ChevronDown size={16}/> : <ChevronUp size={16}/>}
        </button>
      </> : <button aria-label="关闭连接面板" onClick={onClose}><X size={16} /></button>}
    </header>
    {children}
  </aside>;
}

export const message = (e: unknown) => e instanceof Error ? e.message : "外部编辑器连接失败";
export const OpenFilmDock = lazy(() => import("./OpenFilmDock"));
export const JianyingDock = lazy(() => import("./JianyingDock"));

export function DirectBlender(props: DockProps & {
  workspaceId: string; basis: string; layouts: PrevisSession["layouts"]; node?: string; session?: PrevisSession;
  busy: boolean; error?: string; assetSource?: Parameters<typeof renderPrevisPreview>[1]; onGenerate: () => void;
  updateSession: (change: (prev?: PrevisSession) => PrevisSession | undefined) => void;
}) {
  const key = "lc-previs-space:" + props.workspaceId;
  const [free, setFree] = useState<PrevisSession>(() => {
    try {
      const existing = JSON.parse(localStorage.getItem(key) ?? "null");
      if (existing?.layouts?.length) return existing;
    } catch { /* No stored layout. */ }
    return { basis: "[]", layouts: [makeShot()], edits: {}, previews: {} };
  });
  const [error, setError] = useState("");
  const [rendering, setRendering] = useState(false);
  const session: PrevisSession = props.node ? props.session ?? {
    basis: props.basis, layouts: props.layouts, edits: {}, previews: {},
  } : free;
  const update = (change: (prev: PrevisSession) => PrevisSession) => {
    if (props.node) props.updateSession(prev => change(prev ?? session));
    else {
      const next = change(free);
      setFree(next);
      try { localStorage.setItem(key, JSON.stringify(next)); } catch { setError("本地白模存储已满。"); }
    }
  };
  const base = session.layouts.find(row => row.shotId === session.selected) ?? session.layouts[0];
  const id = base?.shotId;
  const edit = session.edits[id];
  const layout = base && applyPrevisEdit(base, edit);
  const revision = previsRevision(edit);
  const preview = session.previews[id];
  const disabled = props.busy || rendering;
  async function render() {
    setRendering(true); setError("");
    try {
      const media = await renderPrevisPreview(layout, props.assetSource);
      update(prev => ({ ...prev, previews: { ...prev.previews, [id]: { revision, media } } }));
    } catch (e) { setError(message(e)); }
    finally { setRendering(false); }
  }
  return <Dock title="Blender" onClose={props.onClose}>
    {layout ? <>
      <div><select aria-label="预演镜头" value={id} disabled={disabled}
        onChange={event => { const selected = event.target.value; update(prev => ({ ...prev, selected })); }}>
        {session.layouts.map((row, i) => <option key={row.shotId} value={row.shotId}>镜头 {i + 1}</option>)}
      </select>
      <BlenderLive autoStart layout={layout} disabled={disabled} onEdit={patch =>
        update(prev => ({ ...prev, selected: id, edits: { ...prev.edits, [id]: { ...prev.edits[id], ...patch } } }))} /></div>
      {preview?.revision === revision && <video controls src={preview.media.video} />}
      <p>第 1 帧同步机位和物体位置。完整工程请在 Blender 中另存。</p>
    </> : <p role="status">{props.busy ? "正在生成白模…" : "当前节点还没有布局。"}</p>}
    {(error || props.error) && <p role="alert">{error || props.error}</p>}
    <div><button onClick={props.onInternal}>内置预演台</button>
      <button className="primary" disabled={disabled} onClick={layout ? render : props.onGenerate}>
        {rendering ? "渲染中…" : layout ? "渲染本镜" : "生成布局并连接"}</button></div>
  </Dock>;
}
