import { BlenderLive } from "./BlenderLive";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, Camera, Clapperboard, Film, FolderOpen, Image, Layers, PackagePlus, Plus, RotateCcw,
  SlidersHorizontal, Trash2, UserRoundPlus, Video, X } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { NavigationAction } from "../../app/NavigationAction";
import { renderPrevisPreview, seriesAssetsKey, sharedSceneGeometry, uploadWorkflowFrame, type AssetSource, type PrevisCamera,
  type PrevisEdit, type PrevisLayout, type PrevisProp, type PrevisSubject } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button } from "../../shared/ui/primitives";
import type { PrevisSession } from "../canvas/graphDraft";
import { applyPrevisEdit, previsMedia, previsRevision } from "../canvas/nodeWorkflow";
import { SeriesAssetLibrary, type SeriesContext } from "../canvas/SeriesAssetLibrary";
import { PrevisToolButton, PrevisViewport, previsPlacement, type PrevisSelection } from "./PrevisViewport";

const sizes = { extreme_wide: "大远景", wide: "远景", full: "全景", medium_full: "中全景", medium: "中景",
  medium_close: "中近景", close: "近景", extreme_close: "特写" };
const moves = { static: "固定", dolly_in: "推进", dolly_out: "拉远", truck_left: "左移", truck_right: "右移",
  pan_left: "左摇", pan_right: "右摇", tilt_up: "上摇", tilt_down: "下摇", follow: "跟拍", orbit: "环绕",
  crane_up: "升起", crane_down: "下降", zoom_in: "变焦推近", zoom_out: "变焦拉远", handheld: "手持" };
const cameraFields = [
  ["lens_mm", "焦距（mm）", 12, 300, 1], ["azimuth_deg", "方位（°）", -180, 180, 1],
  ["angle_deg", "俯仰（°）", -80, 80, 1], ["duration_sec", "时长（秒）", .1, 30, .1],
] as const;
const positionFields = [
  ["x", "左右（m）", -60, 60, .05], ["z", "进深（m）", 0, 120, .05],
  ["elevation_m", "离地（m）", -20, 40, .05], ["rotation_deg", "朝向（°）", -180, 180, 1],
] as const;
const dimensions = [["w", "宽（m）"], ["d", "深（m）"], ["h", "高（m）"]] as const;
const panelTitles = { camera: "镜头机位", objects: "场景物件", environment: "新建环境空间", reference: "场景参考图" };
type Panel = keyof typeof panelTitles;
type UpdateSession = (update: (previous?: PrevisSession) => PrevisSession | undefined) => void;
export type PrevisReference = { url: string; label: string };

export function makeShot(): PrevisLayout {
  return { shotId: "SH-" + crypto.randomUUID(), subjects: [], set: [],
    shot: { shot_size: "medium_full", camera_movement: "static", lens_mm: 38, azimuth_deg: 0, angle_deg: 8, duration_sec: 3 } };
}

function NumberField({ label, value, min, max, step, onCommit }: {
  label: string; value: number; min: number; max: number; step: number; onCommit: (value: number) => void;
}) {
  return <label>{label}<input key={value} type="number" defaultValue={value} min={min} max={max} step={step}
    onBlur={event => {
      const field = event.currentTarget;
      if (!Number.isFinite(field.valueAsNumber) || field.valueAsNumber < min || field.valueAsNumber > max) field.value = String(value);
      else if (field.valueAsNumber !== value) onCommit(field.valueAsNumber);
    }}
    onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); event.currentTarget.blur(); } }} /></label>;
}

export function PrevisEditor({ basis, layouts, session, updateSession, shotOptions, running, initialShot, assetSource,
  series, references = [], controls, setup, dock }: {
  basis: string; layouts: PrevisLayout[]; session?: PrevisSession; updateSession: UpdateSession;
  shotOptions?: { shotId?: string; description?: string }[]; running: boolean; initialShot?: string;
  assetSource?: AssetSource; series?: SeriesContext; references?: PrevisReference[];
  controls?: ReactNode; setup?: ReactNode; dock?: ReactNode;
}) {
  const client = useQueryClient();
  const [empty] = useState(makeShot);
  const [selectedShot, setSelectedShot] = useState(initialShot);
  const [selection, setSelection] = useState<PrevisSelection>();
  const [panel, setPanel] = useState<Panel>();
  const [showReference, setShowReference] = useState(false);
  const [picking, setPicking] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState("");
  const [view, setView] = useState<"scene" | "video" | "image">(() => previsMedia(session, initialShot) ? "video" : "scene");
  const busy = useRef(false);
  const baseLayouts = session?.layouts.length ? session.layouts : layouts.length ? layouts : [empty];
  const initial: PrevisSession = { basis, layouts: baseLayouts, edits: {}, previews: {} };
  const base = baseLayouts.find(row => row.shotId === (selectedShot ?? session?.selected)) ?? baseLayouts[0];
  const id = base.shotId;
  const edit = session?.edits[id];
  const binding = base.sceneBinding;
  const geometryKey = ["series-scene-geometry", assetSource?.seriesKey, binding?.id, binding?.version];
  const shared = useQuery({ queryKey: geometryKey, enabled: !!(assetSource && binding),
    queryFn: async () => (await sharedSceneGeometry(assetSource!, binding!)).geometry });
  const geometry = shared.data;
  const layout = applyPrevisEdit(geometry ? {
    ...base, ...geometry,
    set: [...geometry.set, ...(base.sharedObjectCount ? (base.set ?? []).slice(base.sharedObjectCount) : [])].slice(0, 64),
    sharedObjectCount: geometry.set.length,
  } : base, geometry && edit ? { ...edit, placement: geometry.placement,
    ...(edit.set ? { set: [...geometry.set, ...(base.sharedObjectCount ? edit.set.slice(base.sharedObjectCount) : [])].slice(0, 64) } : {}),
  } : edit);
  const placement = previsPlacement(layout);
  const props = layout.set ?? [];
  const sharedObjectCount = layout.sharedObjectCount ?? 0;
  const selectedSharedObject = selection?.kind === "prop" && selection.index < sharedObjectCount;
  const selected = selection && (selection.kind === "subject" ? layout.subjects[selection.index] : props[selection.index]);
  const media = previsMedia(session, id);
  const previousRender = session?.previews[id];
  const lockGeometry = useMutation({
    mutationFn: () => sharedSceneGeometry(assetSource!, binding!, { ...layout, placement }),
    onSuccess: ({ geometry }) => {
      setError("");
      client.setQueryData(geometryKey, geometry);
      if (assetSource) void client.invalidateQueries({ queryKey: seriesAssetsKey(assetSource.seriesKey) });
    },
    onError: failure => setError(failure.message),
  });
  const disabled = running || rendering || lockGeometry.isPending;
  const canRender = !!(layout.subjects.length || props.length);
  const choices = [...new Map([...(base.referenceImage ? [{ url: base.referenceImage, label: "原始构图参考" }] : []), ...references]
    .map(reference => [reference.url, reference])).values()];
  const togglePanel = (next: Panel) => {
    setView("scene");
    setPanel(current => current === next ? undefined : next);
    if (next === "reference" && layout.referenceImage) setShowReference(true);
  };
  const selectShot = (shotId: string) => {
    setSelectedShot(shotId);
    setSelection(undefined);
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
    patchEdit({ placement, shot: { ...edit?.shot, [key]: value } });
  const changeSubject = (index: number, patch: Partial<PrevisSubject>) =>
    patchEdit({ placement, subjects: layout.subjects.map((item, i) => i === index ? { ...item, ...patch } : item) });
  const changeProp = (index: number, patch: Partial<PrevisProp>) => {
    if (index < sharedObjectCount) return;
    patchEdit({ placement, set: props.map((item, i) => i === index ? { ...item, ...patch } : item) });
  };
  const select = (entry?: PrevisSelection) => {
    setSelection(entry);
    if (entry) setPanel("objects");
  };
  const addSubject = () => {
    const index = layout.subjects.length;
    const slots = [0, .75, -.75, 1.5, -1.5];
    patchEdit({ placement, subjects: [...layout.subjects, { who: "人物 " + (index + 1), x: slots[index % slots.length],
      z: index < slots.length ? 0 : Math.min(120, placement.distance + Math.floor(index / slots.length)), height_cm: 168 }] });
    select({ kind: "subject", index });
  };
  const addProps = (items: PrevisProp[]) => {
    if (props.length + items.length > 64) { setError("每镜最多可摆放 64 个场景物件。"); return; }
    patchEdit({ placement, set: [...props, ...items] });
    select({ kind: "prop", index: props.length });
  };
  const propAt = (label: string, x: number, depth: number, w: number, d: number, h: number, elevation_m = 0): PrevisProp =>
    ({ label, x, z: Math.min(120, Math.max(.06, placement.distance + depth)), w, d, h, elevation_m, rotation_deg: placement.azimuth_deg });
  const addShot = () => {
    const next = { ...makeShot(), shot: { ...layout.shot }, subjects: layout.subjects,
      set: layout.set, placement, referenceImage: layout.referenceImage };
    updateSession(previous => ({ ...(previous ?? initial), selected: next.shotId,
      layouts: [...(previous?.layouts ?? baseLayouts), next] }));
    setSelectedShot(next.shotId);
    setView("scene");
    setPanel("camera");
    setSelection(undefined);
  };
  const useReference = (url: string) => { patchEdit({ referenceImage: url }); setShowReference(!!url); };
  const upload = useMutation({
    mutationFn: uploadWorkflowFrame,
    onSuccess: ({ frame }) => useReference("/v1/workflow-media/" + frame),
  });
  const render = async () => {
    if (busy.current || running || !canRender) return;
    busy.current = true;
    setError("");
    setRendering(true);
    updateSession(previous => previous ?? initial);
    const revision = previsRevision(edit);
    try {
      const result = await renderPrevisPreview(layout, assetSource);
      if (assetSource) void client.invalidateQueries({ queryKey: seriesAssetsKey(assetSource.seriesKey) });
      updateSession(previous => {
        if (!previous || previsRevision(previous.edits[id]) !== revision) return previous;
        return { ...previous, selected: id, previews: { ...previous.previews, [id]: { revision, media: result } } };
      });
      if (view === "scene") setView(current => current === "scene" ? "video" : current);
      setPanel(undefined);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "白模渲染失败");
    } finally {
      busy.current = false;
      setRendering(false);
    }
  };

  return <section className="previs-editor previs-editor--workspace" aria-label="白模预演">
    <div className="previs-stage">
      <div className="previs-scene-stage" hidden={view !== "scene"}>
        <PrevisViewport key={id} layout={layout} selected={selection} disabled={disabled} onSelect={select}
          onTransform={(entry, item) => {
            if ("height_cm" in item) changeSubject(entry.index, item); else changeProp(entry.index, item);
          }} actions={<>
            <PrevisToolButton label="新建人物" disabled={disabled || layout.subjects.length >= 32} onClick={addSubject}>
              <UserRoundPlus size={18} />
            </PrevisToolButton>
            <PrevisToolButton label="新建物品" disabled={disabled || props.length >= 64}
              onClick={() => addProps([propAt("物品 " + (props.length + 1), 1.2, .4, .8, .7, .85)])}>
              <PackagePlus size={18} />
            </PrevisToolButton>
            <PrevisToolButton label="环境空间" aria-pressed={panel === "environment"} onClick={() => togglePanel("environment")}>
              <Layers size={18} />
            </PrevisToolButton>
            <PrevisToolButton label="机位" aria-pressed={panel === "camera"} onClick={() => togglePanel("camera")}>
              <Camera size={18} />
            </PrevisToolButton>
            <PrevisToolButton label="新建镜头" disabled={disabled || baseLayouts.length >= 128} onClick={addShot}>
              <Video size={18} />
            </PrevisToolButton>
            <PrevisToolButton label="场景参考图" aria-pressed={panel === "reference"} onClick={() => togglePanel("reference")}>
              <Image size={18} />
            </PrevisToolButton>
          </>} />
      </div>
      {view !== "scene" && (media ? <div className="previs-result" data-previs-video={view === "video" ? "" : undefined}>
        <MediaPreview key={view === "image" ? media.image : media.video}
          media={{ video: view === "video" ? media.video : undefined, image: media.image, alt: "Blender 白模预演" }} eager />
      </div> : <div className="previs-result-empty">
        {view === "video" ? <Film size={28} aria-hidden="true" /> : <Image size={28} aria-hidden="true" />}
        <p role="status">{rendering ? "正在渲染本镜…" : running ? "当前操作完成后即可渲染。"
          : !canRender ? "先在三维视口添加人物、物品或环境空间。"
          : previousRender ? "当前镜头布局已修改，请重新渲染。" : "当前镜头还没有渲染。一次渲染会生成视频和首帧。"}</p>
        {error && <p className="form-error" role="alert">{error}</p>}
        {!canRender && <Button type="button" variant="ghost" onClick={() => setView("scene")}>返回三维视口</Button>}
      </div>)}
    </div>
    <div className="previs-topbar">
      <label className="previs-shot-control"><select aria-label="镜头" value={id} disabled={disabled} onChange={event => selectShot(event.target.value)}>
        {baseLayouts.map((row, index) => {
          const text = shotOptions?.find(shot => shot.shotId === row.shotId)?.description?.slice(0, 42);
          return <option key={row.shotId} value={row.shotId}>镜头 {String(index + 1).padStart(2, "0")}{text ? " · " + text : ""}</option>;
        })}
      </select></label>
      <div className="studio-segments" role="group" aria-label="预演输出">
        <Button variant="ghost" aria-pressed={view === "scene"} onClick={() => setView("scene")}><Box size={14} />三维视口</Button>
        <Button variant="ghost" aria-pressed={view === "video"} onClick={() => setView("video")}><Film size={14} />预演视频</Button>
        <Button variant="ghost" aria-pressed={view === "image"} onClick={() => setView("image")}><Image size={14} />白模首帧</Button>
      </div>
      <div className="previs-header-actions">
        <BlenderLive layout={layout} disabled={disabled} onEdit={patchEdit} />
        {controls}
        <Button variant="ghost" aria-label="场景物件" title="场景物件" aria-pressed={panel === "objects" && view === "scene"}
          onClick={() => togglePanel("objects")}><SlidersHorizontal size={16} /></Button>
      </div>
    </div>
    <NavigationAction><Button type="button" variant="primary" className="app-nav-primary"
      title={previousRender ? "重渲本镜" : "渲染本镜"} disabled={disabled || !canRender} onClick={() => void render()}>
      <Clapperboard size={14} aria-hidden="true" />{rendering ? "渲染中" : "渲染"}
    </Button></NavigationAction>
    {setup}
    {dock}
    {error && (view === "scene" || media) && <p className="form-error previs-render-error" role="alert">{error}</p>}
    {view === "scene" && showReference && layout.referenceImage && <figure className="previs-reference-overlay studio-glass">
      <figcaption>场景参考图<Button variant="ghost" aria-label="隐藏参考图" onClick={() => setShowReference(false)}><X size={15} /></Button></figcaption>
      <img src={layout.referenceImage} alt="当前场景参考图" />
    </figure>}
    {view === "scene" && panel && <aside className="previs-inspector studio-glass" aria-label="空间参数">
      <header><strong>{panelTitles[panel]}</strong>
        <Button variant="ghost" aria-label="收起空间参数" onClick={() => setPanel(undefined)}><X size={16} /></Button>
      </header>
      {panel === "camera" && <fieldset className="previs-fields" disabled={disabled}>
        {cameraFields.map(([key, label, min, max, step]) => <NumberField key={id + key} label={label} value={layout.shot[key]}
          min={min} max={max} step={step} onCommit={value => changeCamera(key, value)} />)}
        <label>景别<select value={layout.shot.shot_size} onChange={event => changeCamera("shot_size", event.target.value)}>
          {Object.entries(sizes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>运镜<select value={layout.shot.camera_movement === "push_in" ? "dolly_in"
          : layout.shot.camera_movement === "pull_out" ? "dolly_out" : layout.shot.camera_movement}
          onChange={event => changeCamera("camera_movement", event.target.value)}>
          {!Object.hasOwn(moves, layout.shot.camera_movement) && !["push_in", "pull_out"].includes(layout.shot.camera_movement) &&
            <option value={layout.shot.camera_movement}>沿用分镜</option>}
          {Object.entries(moves).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      </fieldset>}
      {panel === "objects" && <fieldset className="previs-fields" disabled={disabled}>
        <label className="previs-field-wide">选择物件<select value={selected && selection ? selection.kind + ":" + selection.index : ""}
          onChange={event => {
            const [kind, index] = event.target.value.split(":");
            setSelection(kind === "subject" || kind === "prop" ? { kind, index: Number(index) } : undefined);
          }}>
          <option value="">请选择</option>
          {layout.subjects.map((actor, i) => <option key={i} value={"subject:" + i}>{actor.who}</option>)}
          {props.map((prop, i) => <option key={i} value={"prop:" + i}>{prop.label}</option>)}
        </select></label>
        {selectedSharedObject && <p className="previs-field-wide">系列场景 v{layout.sceneBinding?.version} · 固定结构</p>}
        {selected && selection && !selectedSharedObject && <div className="previs-fields previs-field-wide" key={id + selection.kind + selection.index}>
          <label className="previs-field-wide">名称<input type="text" maxLength={80} key={"who" in selected ? selected.who : selected.label}
            defaultValue={"who" in selected ? selected.who : selected.label} onBlur={event => {
              const name = event.target.value.trim();
              if (!name) { event.target.value = event.target.defaultValue; return; }
              if (name === event.target.defaultValue) return;
              if (selection.kind === "subject") changeSubject(selection.index, { who: name });
              else changeProp(selection.index, { label: name });
            }} onKeyDown={event => { if (event.key === "Enter") event.currentTarget.blur(); }} /></label>
          {positionFields.map(([key, label, min, max, step]) => <NumberField key={key} label={label} value={selected[key] ?? 0}
            min={min} max={max} step={step} onCommit={value => selection.kind === "subject"
              ? changeSubject(selection.index, { [key]: value }) : changeProp(selection.index, { [key]: value })} />)}
          {"height_cm" in selected ? <NumberField label="身高（cm）" value={selected.height_cm} min={10} max={400} step={1}
            onCommit={height_cm => changeSubject(selection.index, { height_cm })} /> : dimensions.map(([key, label]) =>
            <NumberField key={key} label={label} value={selected[key]} min={.01} max={60} step={.05}
              onCommit={value => changeProp(selection.index, { [key]: value })} />)}
          <Button variant="ghost" onClick={() => {
            if (selection.kind === "subject") patchEdit({ subjects: layout.subjects.filter((_, i) => i !== selection.index) });
            else patchEdit({ set: props.filter((_, i) => i !== selection.index) });
            setSelection(undefined);
          }}><Trash2 size={15} />移除所选</Button>
        </div>}
      </fieldset>}
      {panel === "environment" && <div className="previs-inspector-actions">
        {assetSource && binding && !sharedObjectCount && <Button type="button" disabled={disabled || !props.length || shared.isFetching}
          onClick={() => lockGeometry.mutate()}>锁定为系列白模 v{binding.version}</Button>}
        <Button disabled={disabled} onClick={() => addProps([
          propAt("室内地面", 0, .75, 8, 6, .12, -.12), propAt("背墙", 0, 3.75, 8, .16, 3.2), propAt("侧墙", -4, .75, .16, 6, 3.2),
        ])}>添加室内空间</Button>
        <Button disabled={disabled} onClick={() => addProps([
          propAt("站台地面", 0, .6, 11, 5.5, .26, -.26), propAt("立柱 A", -2.7, 2, .45, .45, 3.4),
          propAt("立柱 B", 2.7, 2, .45, .45, 3.4), propAt("站台顶棚", 0, 2, 9, 3.8, .2, 3.4),
        ])}>添加站台空间</Button>
        <Button disabled={disabled} onClick={() => addProps([propAt("墙体", 0, 2.3, 5, .18, 3)])}>添加墙体</Button>
        <Button disabled={disabled} onClick={() => addProps([propAt("地台", 0, .8, 6, 5, .2, -.2)])}>添加地台</Button>
      </div>}
      {panel === "reference" && <div className="previs-inspector-actions">
        <select aria-label="选择场景参考图" value={layout.referenceImage || ""} disabled={disabled} onChange={event => useReference(event.target.value)}>
          <option value="">选择场景参考图</option>
          {layout.referenceImage && !choices.some(choice => choice.url === layout.referenceImage) && <option value={layout.referenceImage}>当前参考图</option>}
          {choices.map(choice => <option value={choice.url} key={choice.url}>{choice.label}</option>)}
        </select>
        <label className="button button--ghost previs-upload"><Plus size={15} />上传参考图
          <input type="file" accept="image/png,image/jpeg,image/webp" aria-label="上传参考图" disabled={disabled || upload.isPending}
            onChange={event => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) upload.mutate(file); }} />
        </label>
        {series && <Button variant="ghost" disabled={disabled} onClick={() => setPicking(true)}><FolderOpen size={15} />从资产库添加</Button>}
        {layout.referenceImage && <Button variant="ghost" aria-pressed={showReference} onClick={() => setShowReference(current => !current)}>显示参考图</Button>}
        {upload.error && <p className="form-error" role="alert">{upload.error.message}</p>}
      </div>}
      {edit && <footer><Button variant="ghost" disabled={disabled} onClick={() => { patchEdit(); setSelection(undefined); }}>
        <RotateCcw size={14} />重置本镜
      </Button></footer>}
    </aside>}
    {media?.warnings.length ? <details className="previs-warnings studio-glass"><summary>渲染提示</summary>
      <ul>{media.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul>
    </details> : null}
    {picking && series && <SeriesAssetLibrary series={series} episode={assetSource?.episode ?? ""} onClose={() => setPicking(false)}
      pick={{ kinds: ["image"], onUse: asset => {
        if (!asset.url?.startsWith("/v1/workflow-media/")) return "该参考图不可用。";
        useReference(asset.url); setPicking(false);
      } }} />}
  </section>;
}
