import { Clapperboard, Plus, RotateCcw, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { renderPrevisPreview, type PrevisCamera, type PrevisEdit, type PrevisLayout, type PrevisSubject } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button } from "../../shared/ui/primitives";
import type { PrevisSession } from "../canvas/graphDraft";
import { previsMedia, previsRevision } from "../canvas/nodeWorkflow";
import { PrevisViewport } from "./PrevisViewport";

const sizes = {
  extreme_wide: "大远景", wide: "远景", full: "全景", medium_full: "中全景",
  medium: "中景", medium_close: "中近景", close: "近景", extreme_close: "特写",
};
const moves = { static: "固定", dolly_in: "推进", dolly_out: "拉远", truck_left: "左移", truck_right: "右移" };
const cameraFields = [
  ["lens_mm", "焦距（mm）", 12, 300, 1],
  ["azimuth_deg", "方位（°）", -180, 180, 1],
  ["angle_deg", "俯仰（°）", -80, 80, 1],
  ["duration_sec", "时长（秒）", 0.1, 30, 0.1],
] as const;
type UpdateSession = (update: (previous?: PrevisSession) => PrevisSession | undefined) => void;

function NumberField({ label, value, min, max, step, onCommit }: {
  label: string; value: number; min: number; max: number; step: number; onCommit: (value: number) => void;
}) {
  return <label>{label}<input key={value} type="number" defaultValue={value} min={min} max={max} step={step}
    onBlur={event => {
      const field = event.currentTarget;
      if (!Number.isFinite(field.valueAsNumber) || field.valueAsNumber < min || field.valueAsNumber > max) {
        field.value = String(value);
      } else if (field.valueAsNumber !== value) onCommit(field.valueAsNumber);
    }}
    onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); event.currentTarget.blur(); } }} /></label>;
}

export function PrevisEditor({ basis, layouts, session, updateSession, shotOptions, running }: {
  basis: string; layouts: PrevisLayout[]; session?: PrevisSession; updateSession: UpdateSession;
  shotOptions?: { shotId?: string; description?: string }[]; running: boolean;
}) {
  const [selectedActor, setSelectedActor] = useState(0);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState("");
  const [view, setView] = useState<"scene" | "video" | "image">("scene");
  const busy = useRef(false);
  const baseLayouts = session?.layouts ?? layouts;
  const initial: PrevisSession = { basis, layouts: baseLayouts, edits: {}, previews: {} };
  const base = baseLayouts.find(row => row.shotId === session?.selected) ?? baseLayouts[0];
  if (!base) return <div className="previs-empty">连接镜头表后，点击「生成布局」开始预演。</div>;
  const id = base.shotId;
  const edit = session?.edits[id];
  const layout = { ...base, shot: { ...base.shot, ...edit?.shot }, subjects: edit?.subjects ?? base.subjects };
  const actor = layout.subjects[selectedActor];
  const media = previsMedia(session, id);
  const disabled = running || rendering;
  const selectShot = (shotId: string) => {
    setSelectedActor(0);
    setError("");
    setView("scene");
    updateSession(previous => ({ ...(previous ?? initial), selected: shotId }));
  };
  const patchEdit = (patch?: PrevisEdit) => {
    setError("");
    setView("scene");
    updateSession(previous => {
      const current = previous ?? initial;
      const edits = { ...current.edits };
      if (patch) edits[id] = { ...edits[id], ...patch }; else delete edits[id];
      return { ...current, selected: id, edits };
    });
  };
  const changeCamera = <K extends keyof PrevisCamera>(key: K, value: PrevisCamera[K]) =>
    patchEdit({ shot: { ...edit?.shot, [key]: value } });
  const changeActor = (index: number, patch: Partial<PrevisSubject>) =>
    patchEdit({ subjects: layout.subjects.map((item, i) => i === index ? { ...item, ...patch } : item) });
  const render = async () => {
    if (busy.current) return;
    busy.current = true;
    setError("");
    setRendering(true);
    updateSession(previous => previous ?? initial);
    const revision = previsRevision(edit);
    try {
      const result = await renderPrevisPreview(layout);
      updateSession(previous => {
        if (!previous || previsRevision(previous.edits[id]) !== revision) return previous;
        return { ...previous, selected: previous.selected ?? id, previews: { ...previous.previews, [id]: { revision, media: result } } };
      });
      setView("video");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "白模渲染失败");
    } finally {
      busy.current = false;
      setRendering(false);
    }
  };

  return <section className="previs-editor" aria-label="白模预演">
    <div className="previs-topbar"><label className="previs-shot-control">镜头
      <select value={id} disabled={disabled} onChange={event => selectShot(event.target.value)}>
        {baseLayouts.map((row, index) => {
          const text = shotOptions?.find(shot => shot.shotId === row.shotId)?.description?.slice(0, 42);
          return <option key={row.shotId} value={row.shotId}>{String(index + 1).padStart(2, "0")} · {text || row.shotId}</option>;
        })}
      </select>
    </label>
      <div className="previs-view-buttons" role="group" aria-label="预演输出">
        <Button type="button" variant="ghost" aria-pressed={view === "scene"} onClick={() => setView("scene")}>三维视口</Button>
        <Button type="button" variant="ghost" disabled={!media} aria-pressed={view === "video"} onClick={() => setView("video")}>预演视频</Button>
        <Button type="button" variant="ghost" disabled={!media} aria-pressed={view === "image"} onClick={() => setView("image")}>白模首帧</Button>
      </div>
      <Button type="button" variant="primary" disabled={disabled || !layout.subjects.length} onClick={() => void render()}>
        <Clapperboard size={15} />{rendering ? "Blender 渲染中…" : media ? "重渲本镜" : "渲染本镜"}
      </Button>
    </div>
    {error && <p className="form-error" role="alert">{error}</p>}
    <div className="previs-editor-grid">
      <div className="previs-stage">
        <div className="previs-scene-stage" hidden={view !== "scene"}>
          <PrevisViewport key={id} layout={layout} selected={selectedActor} disabled={disabled}
            onSelect={setSelectedActor} onTransform={changeActor} />
        </div>
        {media && view !== "scene" && <div className="previs-result">
          <MediaPreview key={view === "image" ? media.image : media.video}
            media={{ video: view === "video" ? media.video : undefined, image: media.image, alt: "Blender 白模预演" }} eager />
          {!!media.warnings.length && <ul className="previs-warnings">{media.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>}
        </div>}
      </div>
      <aside className="previs-properties" aria-label="镜头属性">
      <fieldset className="previs-camera" disabled={disabled}>
        <legend>机位</legend>
        {cameraFields.map(([key, label, min, max, step]) =>
          <NumberField key={key} label={label} value={layout.shot[key]} min={min} max={max} step={step}
            onCommit={value => changeCamera(key, value)} />)}
        <label>景别<select value={layout.shot.shot_size} onChange={event => changeCamera("shot_size", event.target.value)}>
          {Object.entries(sizes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>运镜<select value={layout.shot.camera_movement === "push_in" ? "dolly_in" : layout.shot.camera_movement}
          onChange={event => changeCamera("camera_movement", event.target.value)}>
          {!Object.hasOwn(moves, layout.shot.camera_movement) && layout.shot.camera_movement !== "push_in" &&
            <option value={layout.shot.camera_movement}>沿用分镜（白模按固定机位）</option>}
          {Object.entries(moves).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      </fieldset>
    <fieldset className="previs-subjects" disabled={disabled}>
      <legend>角色站位</legend>
      <div className="previs-actors">
        {layout.subjects.map((item, index) => <Button key={index} type="button" variant="ghost"
          aria-pressed={selectedActor === index} onClick={() => setSelectedActor(index)}>{item.who}</Button>)}
        <Button type="button" variant="ghost" disabled={layout.subjects.length >= 32} onClick={() => {
          setSelectedActor(layout.subjects.length);
          patchEdit({ subjects: [...layout.subjects, { who: `占位角色 ${layout.subjects.length + 1}`, x: 0, z: 0, height_cm: 168 }] });
        }}><Plus size={14} />添加占位角色</Button>
      </div>
      {actor && <div className="previs-subject-fields">
        <NumberField key={`x${selectedActor}`} label="左右（m）" value={actor.x} min={-60} max={60} step={0.05}
          onCommit={x => changeActor(selectedActor, { x })} />
        <NumberField key={`z${selectedActor}`} label="离机位（m，0 为自动）" value={actor.z} min={0} max={120} step={0.05}
          onCommit={z => changeActor(selectedActor, { z })} />
        <NumberField key={`h${selectedActor}`} label="身高（cm）" value={actor.height_cm} min={10} max={400} step={1}
          onCommit={height_cm => changeActor(selectedActor, { height_cm })} />
        <NumberField key={`e${selectedActor}`} label="离地（m）" value={actor.elevation_m ?? 0} min={-20} max={40} step={0.05}
          onCommit={elevation_m => changeActor(selectedActor, { elevation_m })} />
        <NumberField key={`r${selectedActor}`} label="朝向（°）" value={actor.rotation_deg ?? 0} min={-180} max={180} step={1}
          onCommit={rotation_deg => changeActor(selectedActor, { rotation_deg })} />
        <Button type="button" variant="ghost" aria-label="移除所选角色" onClick={() => {
          patchEdit({ subjects: layout.subjects.filter((_, index) => index !== selectedActor) });
          setSelectedActor(Math.max(0, selectedActor - 1));
        }}><Trash2 size={15} /></Button>
      </div>}
    </fieldset>
    <div className="previs-render-actions">
      <span>{media ? `${media.frames} 帧` : session?.previews[id] ? "布局已修改，待重渲" : "调整当前镜头"}</span>
      {edit && <Button type="button" variant="ghost" disabled={disabled} onClick={() => { patchEdit(); setSelectedActor(0); }}>
        <RotateCcw size={14} />重置本镜
      </Button>}
    </div>
      </aside>
    </div>
  </section>;
}
