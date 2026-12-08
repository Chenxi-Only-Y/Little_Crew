import { Fragment, useId, useState } from "react";
import { Download, FileText, ZoomIn, ZoomOut } from "lucide-react";
import type { NodeWorkflowResult } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import type { BoardItem } from "../../shared/workspace";
import { statusLabel } from "../../shared/workspace";
import { workflowArtifact, type WorkflowArtifactView } from "../canvas/workflowArtifact";
import { workflowClip } from "../canvas/nodeWorkflow";
import { firstFrameDesigner } from "../canvas/workflowContracts";
import "./workflowDocument.css";

const frameSources: Record<string, string> = {
  sample: "采用示例图", linked: "采用上游图片", uploaded: "采用上传图片", generated: "由出图服务生成",
};

export type TextEditField = { id: string; label: string; value: string; groupIndex?: number; groupTitle?: string; removable?: boolean };
type TextDraft = {
  fields: TextEditField[];
  changes: Record<string, string>;
  disabled: boolean;
  onChange: (field: TextEditField, value: string) => void;
  removedGroups?: Set<number>;
  onToggleRemoveGroup?: (groupIndex: number) => void;
};

const rowPaths: Record<string, string[]> = {
  "script.draft": ["scenes"], "script.final": ["scenes"], "script.planning": ["sections"],
  "scene.library": ["scenes"], "art.bible": ["scenes"], "episode.plan": ["scenes"], "lighting.plan": ["scenes"],
  "shot.list": ["shots"], "character.sheet": ["sheets"], "production.schedule": ["riskShots"],
  "post.plan": ["transitions", "sequence"],
};

function groupTextFields(fields: TextEditField[], rowPath: string[] | undefined, rowCount: number) {
  const rows = new Map<number, TextEditField[]>();
  const document: TextEditField[] = [];
  for (const field of fields) {
    const path = JSON.parse(field.id) as Array<string | number>;
    const index = rowPath && path[rowPath.length];
    if (rowPath && typeof index === "number" && index < rowCount && rowPath.every((part, i) => path[i] === part)) {
      const group = rows.get(index) ?? [];
      group.push(field);
      rows.set(index, group);
    } else {
      document.push(field);
    }
  }
  return { rows, document };
}

export function WorkflowProductPreview({ item, result, full = false, mediaOnCanvas = false, editor }: {
  item: BoardItem; result?: NodeWorkflowResult["nodes"][string]; full?: boolean; mediaOnCanvas?: boolean; editor?: TextDraft;
}) {
  const clip = workflowClip(result);
  const view = workflowArtifact(result);
  const [zoom, setZoom] = useState(1);
  const imageMeta = result?.value as { scene?: { space?: string }; sheet?: { name?: string; promptFragment?: string };
    shot?: { description?: string; shotId?: string }; frameSource?: string; shotNumber?: number } | undefined;
  const mediaUrl = item.media?.video || item.media?.image || item.workflowAudio;
  const frameDetails = item.artifactType === "shot.image"
    ? [item.roleId === firstFrameDesigner ? "首帧设计师交付" : item.roleId ? "分镜师交付" : "素材来源",
      imageMeta?.shotNumber ? `镜头 ${imageMeta.shotNumber}` : undefined,
      imageMeta?.frameSource ? frameSources[imageMeta.frameSource]
        : item.workflowFrame?.startsWith("demo:") ? "示例图片" : item.workflowFrame ? "上传图片" : undefined].filter(Boolean).join(" · ")
    : undefined;
  if (mediaUrl) return <div className={`workflow-media-preview${full ? " workflow-media-preview--full" : ""}`}>
    {!mediaOnCanvas && (item.media ? full && item.media.image && !item.media.video ? <>
      <div className="workflow-image-stage" tabIndex={0} aria-label="图片预览，可滚动查看放大的图片">
        <img src={item.media.image} alt={item.media.alt} style={zoom > 1 ? { width: `${zoom * 100}%` } : undefined}
          onDoubleClick={() => setZoom(value => value > 1 ? 1 : 2)} draggable={false} />
      </div>
      <div className="workflow-image-zoom" role="group" aria-label="图片缩放">
        <button type="button" className="button button--ghost icon-button" aria-label="缩小图片" disabled={zoom <= 1}
          onClick={() => setZoom(value => Math.max(1, value - .5))}><ZoomOut size={16} /></button>
        <button type="button" className="button button--ghost" aria-label="重置图片缩放" onClick={() => setZoom(1)}>
          {zoom === 1 ? "适应窗口" : `${zoom * 100}%`}
        </button>
        <button type="button" className="button button--ghost icon-button" aria-label="放大图片" disabled={zoom >= 3}
          onClick={() => setZoom(value => Math.min(3, value + .5))}><ZoomIn size={16} /></button>
      </div>
    </> : <MediaPreview key={mediaUrl} media={item.media} eager={full} />
      : <audio key={mediaUrl} src={mediaUrl} controls preload="metadata" aria-label={item.title} />)}
    <div className="workflow-media-caption">
      <span>{clip ? [clip.shotNumber && `镜头 ${clip.shotNumber}`, `${clip.seconds.toFixed(2)} 秒`, `${clip.fps} FPS`,
        clip.previsReference && "已采用白模运镜"].filter(Boolean).join(" · ")
        : frameDetails || imageMeta?.sheet?.name || item.label}</span>
      {!mediaOnCanvas && <a className="button button--ghost" download href={mediaUrl} aria-label="下载产物"><Download size={14} />下载</a>}
    </div>
    {(imageMeta?.scene?.space || imageMeta?.shot?.description || imageMeta?.sheet?.promptFragment) && <p>
      {imageMeta.scene?.space || imageMeta.shot?.description || imageMeta.sheet?.promptFragment}
    </p>}
    {!!clip?.timeline?.length && <ol className="workflow-result-rows workflow-clip-timeline" aria-label="成片组接顺序">
      {clip.timeline.map((shot, i) => <li key={i}>
        <div className="workflow-result-row-heading">
          <strong>{shot.shotNumber ? `镜头 ${shot.shotNumber}` : `片段 ${i + 1}`}</strong>
          <span>{shot.start.toFixed(2)} – {shot.end.toFixed(2)} 秒</span>
        </div>
        {shot.sceneId && <p>{shot.sceneId}</p>}
      </li>)}
    </ol>}
    {full && result?.value != null && <RawResult value={result.value} />}
  </div>;

  const type = result?.type || item.artifactType || "";
  if (type === "shot.list" || type === "shot.breakdown") {
    const shots = (result?.value as { shots?: Record<string, unknown>[] } | undefined)?.shots ?? [];
    if (shots.length) return <StoryboardTable shots={shots} result={result} />;
  }
  const isScript = type === "script.final" || type === "script.draft";
  const editFields = editor && groupTextFields(editor.fields, rowPaths[type], view?.rows.length || (isScript ? Infinity : 0));
  if (full && isScript && (view?.rows.length || editFields?.rows.size)) {
    return <ScriptReader rows={view?.rows.length ? view.rows : Array.from(editFields?.rows.keys() ?? [], index => ({
      title: `第 ${index + 1} 场 · 场景`,
    }))} editor={editor} fields={editFields} />;
  }
  if (view) {
    const largest = Math.max(1, ...view.rows.map(row => row.seconds ?? 0));
    return <div className="workflow-product-view">
      {!!view.metrics.length && <dl className="workflow-result-metrics">{view.metrics.map(({ value, label }) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
      {view.note && <p className="workflow-result-note">{view.note}</p>}
      {editor && editFields && <InlineFields editor={editor} fields={editFields.document} />}
      {!!view.rows.length && <ol className="workflow-result-rows">{view.rows.map((row, i) => {
        const fields = editFields?.rows.get(i);
        const removableGroup = editor && fields?.some(f => f.removable && f.groupIndex === i) ? i : undefined;
        const isRemoved = removableGroup !== undefined && !!editor?.removedGroups?.has(removableGroup);
        const rowEditor = editor && isRemoved ? { ...editor, disabled: true } : editor;
        return <li key={i} data-tone={row.tone} className={isRemoved ? "workflow-row--removed" : undefined}>
          <div className="workflow-result-row-heading">
            <strong>{row.title}</strong>
            {row.seconds !== undefined && <span>{row.seconds} 秒</span>}
            {removableGroup !== undefined && editor?.onToggleRemoveGroup && (
              <button type="button" className="button button--ghost workflow-row-remove-btn"
                disabled={editor.disabled} onClick={() => editor.onToggleRemoveGroup!(removableGroup)}>
                {isRemoved ? "撤销删除" : "删除角色"}
              </button>
            )}
          </div>
          {rowEditor && fields?.length ? <InlineFields editor={rowEditor} fields={fields} />
            : row.detail && (full ? <div className="workflow-result-paragraphs">{row.detail.split(/\n+/).filter(part => part.trim()).map((part, index) =>
            <p key={index}>{part}</p>)}</div> : <p>{row.detail}</p>)}
          {!!row.positions?.length && <div className="workflow-blocking-layout" aria-label="预演站位">
            {row.positions.map((point, index) => <span key={index} title={point.name} style={{ left: `${point.x}%`, top: `${point.y}%` }}>
              {point.name}
            </span>)}
          </div>}
          {!!row.tags?.length && <ul className="workflow-result-tags">{row.tags.map((tag, index) => <li key={index}>{tag}</li>)}</ul>}
          {row.seconds !== undefined && <div className="workflow-shot-duration" aria-hidden="true">
            <i style={{ width: `${row.seconds / largest * 100}%` }} />
          </div>}
        </li>;
      })}</ol>}
      <RawResult value={result?.value} />
    </div>;
  }
  if (editor && editFields?.document.length) return <div className="workflow-product-view">
    <InlineFields editor={editor} fields={editFields.document} />
  </div>;
  if (typeof result?.value === "string" && result.value.trim()) return <p className="workflow-text-preview">{result.value}</p>;
  if (item.document?.trim()) return <p className="workflow-text-preview">{item.document}</p>;
  return <div className="workflow-empty-result"><FileText size={23} />
    <strong>{result?.error ? statusLabel[item.status] : "产物将在运行后显示"}</strong>
    {result?.error && <p>{result.error}</p>}
  </div>;
}

const scenePrefix = /^第\s*\d+\s*场\s*·\s*/;

const sizeLabels: Record<string, string> = {
  extreme_close: "大特写", close: "特写", medium_close: "近景", medium: "中景",
  medium_full: "中全景", full: "全景", long: "远景", extreme_long: "大远景",
  two_shot: "双人", group_shot: "群像", insert: "插入", reaction: "反应",
  establishing: "定场", empty: "空镜",
};
const moveLabels: Record<string, string> = {
  static: "固定", push_in: "推近", pull_out: "拉远", pan_left: "左摇", pan_right: "右摇",
  tilt_up: "上摇", tilt_down: "下摇", whip_pan: "甩镜", truck_left: "左移", truck_right: "右移",
  rise: "升起", fall: "下降", orbit: "环绕", follow: "跟拍", steadicam: "斯坦尼康",
  crane_up: "摇臂升", crane_down: "摇臂降", aerial: "航拍", zoom_in: "变焦推", zoom_out: "变焦拉",
  dolly_zoom: "希区柯克变焦", handheld: "手持", fast_cut: "快切", slow_motion: "慢动作", long_take: "长镜头",
};
const angleLabels: Record<string, string> = {
  eye_level: "平视", high_angle: "俯拍", low_angle: "仰拍", over_shoulder: "过肩",
  pov: "主观", bird_eye: "鸟瞰", worm_eye: "蚁视", dutch_angle: "荷兰角",
};
const specialLabels: Record<string, string> = {
  long_take: "长镜头", handheld: "手持", fast_cut: "快切", slow_motion: "慢动作",
  bullet_time: "子弹时间", time_lapse: "延时", stop_motion: "定格", split_screen: "分屏",
  match_cut: "匹配剪辑", jump_cut: "跳切", rack_focus: "焦点转移",
};
const lightingLabels: Record<string, string> = {
  front: "顺光", side_45: "侧光45°", rembrandt_45: "伦勃朗侧后45°",
  backlit: "逆光轮廓", top: "顶光", bottom: "底光",
};
const colorLabels: Record<string, string> = {
  warm_gold: "暖金", neutral: "中性写实", cool_cyan: "冷青",
  premium_gray: "高级灰", ink_cyan: "单色墨青", blood_red: "血红",
};
const styleLabels: Record<string, string> = {
  game_cg: "次世代游戏CG", anime_3d: "二次元三维漫剧", live_action: "影视真人写实",
  oil_painting: "厚重油画", cold_cinema: "冷调电影", jp_healing: "日系治愈胶片",
  dunhuang: "敦煌壁画", new_chinese: "新中式平涂", guofeng_anime: "治愈动画",
  oriental_ink: "写意东方", korean_webtoon: "清新韩漫", retro_opera: "复古戏曲", hk_film: "港式胶片",
};
const recipeLabels: Record<string, string> = {
  opening_establish: "开场交代", emotion_burst: "情绪爆发", chase: "打斗追逐",
  hero_entrance: "人物出场", transition_cut: "转场切换", ending_hold: "结尾留白",
};
const text = (value: unknown) => typeof value === "string" ? value : "";
const list = (value: unknown) => Array.isArray(value) ? value.filter(item => item && typeof item === "object") as Record<string, unknown>[] : [];
const timecode = (value: unknown) => typeof value === "number" ? `${value.toFixed(1)}s` : "";

function StoryboardTable({ shots, result }: { shots: Record<string, unknown>[]; result?: NodeWorkflowResult["nodes"][string] }) {
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const toggle = (index: number) => setExpanded(previous => {
    const next = new Set(previous);
    if (next.has(index)) next.delete(index); else next.add(index);
    return next;
  });
  return <div className="workflow-product-view storyboard-view">
    <div className="storyboard-table" role="table" aria-label="分镜表">
      <div className="storyboard-row storyboard-row--head" role="row">
        {["镜号", "画面", "景别", "角度", "运镜", "时长", "视觉", "表演 / 对白"].map(label =>
          <span key={label} role="columnheader">{label}</span>)}
      </div>
      {shots.map((shot, index) => {
        const direction = (shot.direction && typeof shot.direction === "object" ? shot.direction : {}) as Record<string, unknown>;
        const beats = list(direction.beats);
        const lines = beats.map(beat => beat.line
          ? `${text(beat.speaker)}：「${text(beat.line)}」` : "").filter(Boolean);
        const actions = beats.map(beat => text(beat.action)).filter(Boolean);
        const open = expanded.has(index);
        const special = text(shot.special);
        const visual = [
          typeof shot.lensMm === "number" ? `${shot.lensMm}mm` : "",
          lightingLabels[text(shot.lighting)] ?? text(shot.lighting),
          colorLabels[text(shot.colorPreset)] ?? text(shot.colorPreset),
          styleLabels[text(shot.stylePreset)] ?? text(shot.stylePreset),
        ].filter(Boolean).join(" · ");
        return <Fragment key={index}>
          <div className="storyboard-row" role="row" data-open={open || undefined}>
            <span role="cell" className="storyboard-shot-index">
              <button type="button" aria-expanded={open} onClick={() => toggle(index)}
                aria-label={`展开镜头 ${index + 1}`}>{String(index + 1).padStart(2, "0")}</button>
            </span>
            <span role="cell" className="storyboard-scene">{text(shot.description) || "—"}</span>
            <span role="cell">{sizeLabels[text(shot.shotSize)] ?? text(shot.shotSize) ?? "—"}</span>
            <span role="cell">{angleLabels[text(shot.cameraAngle)] ?? text(shot.cameraAngle) ?? "—"}
              {typeof shot.angleDeg === "number" && shot.angleDeg > 0 ? ` ${shot.angleDeg}°` : ""}</span>
            <span role="cell">{recipeLabels[text(shot.cameraRecipe)] && <em className="storyboard-special">{recipeLabels[text(shot.cameraRecipe)]} · </em>}
              {moveLabels[text(shot.cameraMovement)] ?? text(shot.cameraMovement) ?? "—"}
              {special && <em className="storyboard-special"> · {specialLabels[special] ?? special}</em>}</span>
            <span role="cell">{timecode(shot.durationSec) || "—"}</span>
            <span role="cell" className="storyboard-visual">{visual || "—"}</span>
            <span role="cell" className="storyboard-performance">
              {lines.length ? lines.join(" / ") : actions.length ? actions.join(" → ") : text(shot.action) || "—"}
            </span>
          </div>
          {open && <div className="storyboard-detail" role="row">
            <dl>
              {!!text(shot.motionAmplitude) && <div><dt>动态幅度</dt><dd>{text(shot.motionAmplitude)}</dd></div>}
              {typeof shot.lensMm === "number" && <div><dt>焦距</dt><dd>{shot.lensMm}mm</dd></div>}
              {!!text(shot.lighting) && <div><dt>灯光</dt><dd>{lightingLabels[text(shot.lighting)] ?? text(shot.lighting)}</dd></div>}
              {!!text(shot.colorPreset) && <div><dt>色彩</dt><dd>{colorLabels[text(shot.colorPreset)] ?? text(shot.colorPreset)}</dd></div>}
              {!!text(shot.stylePreset) && <div><dt>画风</dt><dd>{styleLabels[text(shot.stylePreset)] ?? text(shot.stylePreset)}</dd></div>}
              {!!text(shot.cameraRecipe) && <div><dt>运镜组合</dt><dd>{recipeLabels[text(shot.cameraRecipe)] ?? text(shot.cameraRecipe)}</dd></div>}
              {!!text(shot.transition) && <div><dt>转场</dt><dd>{text(shot.transition)}</dd></div>}
              {shot.cutOnAction === true && <div><dt>切镜</dt><dd>在动作过程中切</dd></div>}
              {!!text(direction.startState) && <div><dt>起始</dt><dd>{text(direction.startState)}</dd></div>}
              {!!text(direction.endState) && <div><dt>结束</dt><dd>{text(direction.endState)}</dd></div>}
              {!!beats.length && <div><dt>节拍</dt><dd>{beats.map((beat, i) =>
                <Fragment key={i}>{i > 0 && " · "}<span>{timecode(beat.startSec)}–{timecode(beat.endSec)} {[text(beat.action), text(beat.sound)].filter(Boolean).join(" / ")}</span></Fragment>)}</dd></div>}
              {!!list(direction.startHoldings).length && <div><dt>开场持物</dt><dd>{list(direction.startHoldings).map(row =>
                [text(row.who), text(row.hand), text(row.prop)].filter(Boolean).join("·")).join("；")}</dd></div>}
              {!!list(direction.endHoldings).length && <div><dt>结束持物</dt><dd>{list(direction.endHoldings).map(row =>
                [text(row.who), text(row.hand), text(row.prop)].filter(Boolean).join("·")).join("；")}</dd></div>}
              {!!text(direction.cutReason) && <div><dt>切镜原因</dt><dd>{text(direction.cutReason)}</dd></div>}
              {!!text(direction.music) && <div><dt>音乐</dt><dd>{text(direction.music)}</dd></div>}
            </dl>
          </div>}
        </Fragment>;
      })}
    </div>
    <RawResult value={result?.value} />
  </div>;
}

function ScriptReader({ rows, editor, fields }: {
  rows: WorkflowArtifactView["rows"]; editor?: TextDraft; fields?: ReturnType<typeof groupTextFields>;
}) {
  const readerId = useId();
  const indexed = rows.length > 1;
  const scenes = rows.map((row, index) => {
    const sceneFields = fields?.rows.get(index) ?? [];
    const heading = sceneFields.find(field => field.id === JSON.stringify(["scenes", index, "heading"]));
    const body = sceneFields.find(field => field.id === JSON.stringify(["scenes", index, "text"]));
    const name = (heading && (editor?.changes[heading.id] ?? heading.value).trim()) || row.title.replace(scenePrefix, "");
    return { row, heading, body, name, extras: sceneFields.filter(field => field !== heading && field !== body) };
  });
  return <div className={indexed ? "workflow-script" : "workflow-script workflow-script--single"}>
    {indexed && <nav aria-label="剧本场次" className="workflow-script-index">
      <span>{rows.length} 场</span>
      {scenes.map(({ row, name }, index) => <button key={index} type="button" title={name} aria-label={(row.title.match(scenePrefix)?.[0] ?? "") + name}
        onClick={() => document.getElementById(`${readerId}-${index}`)?.scrollIntoView({ block: "start" })}>
        <span aria-hidden="true">{String(index + 1).padStart(2, "0")}</span>
        <span aria-hidden="true">{name}</span>
      </button>)}
    </nav>}
    <div className="workflow-script-pages">
      {editor && fields && <InlineFields editor={editor} fields={fields.document} />}
      {scenes.map(({ row, heading, body, name, extras }, index) => <section className="workflow-script-scene" key={index} id={`${readerId}-${index}`}>
        {editor && heading ? <h3 className="workflow-script-edit-heading">
          <span>{row.title.match(scenePrefix)?.[0]}</span>
          <input className="workflow-inline-text" type="text" aria-label={heading.label} placeholder={name} maxLength={300}
            value={editor.changes[heading.id] ?? heading.value} disabled={editor.disabled}
            onChange={event => editor.onChange(heading, event.currentTarget.value)} />
        </h3> : <h3>{row.title}</h3>}
        {editor && body ? <InlineField editor={editor} field={body} showLabel={false} />
          : row.detail?.split(/\n+/).filter(part => part.trim()).map((part, number) => <p key={number}>{part}</p>)}
        {editor && <InlineFields editor={editor} fields={extras} />}
        {!!row.tags?.length && <ul aria-label="场景标签" className="workflow-result-tags">
          {row.tags.map((tag, number) => <li key={number}>{tag}</li>)}
        </ul>}
      </section>)}
    </div>
  </div>;
}

function InlineFields({ editor, fields }: { editor: TextDraft; fields: TextEditField[] }) {
  return fields.length > 0 && <div className="workflow-inline-fields">
    {fields.map(field => <InlineField key={field.id} editor={editor} field={field} />)}
  </div>;
}

function InlineField({ editor, field, showLabel = true }: { editor: TextDraft; field: TextEditField; showLabel?: boolean }) {
  const value = editor.changes[field.id] ?? field.value;
  return <label className="workflow-inline-field">
    {showLabel && <span>{field.label}</span>}
    <textarea className="workflow-inline-text" aria-label={field.label}
      value={value} rows={Math.min(14, Math.max(2, value.split("\n").length + Math.floor(value.length / 42)))}
      maxLength={12000} disabled={editor.disabled} onChange={event => editor.onChange(field, event.currentTarget.value)} />
  </label>;
}

function RawResult({ value }: { value: unknown }) {
  return <details className="workflow-raw-result">
    <summary>完整原始数据</summary>
    <pre aria-label="节点原始数据">{JSON.stringify(value, null, 2)}</pre>
  </details>;
}
