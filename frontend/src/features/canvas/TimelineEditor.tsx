import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { AudioLines, Captions, ChevronLeft, ChevronRight, Download, Film, Pause, Play, Plus, Redo2, Scissors, Trash2, Undo2 } from "lucide-react";
import { listSeriesAssets, seriesAssetsKey, uploadTimelineMedia } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import { NavigationAction } from "../../app/NavigationAction";
import type { SeriesContext } from "./SeriesAssetLibrary";
import "./timelineEditor.css";
import { PolishPanel, type EditorContext } from "./PolishPanel";

type Ratio = "16:9" | "9:16" | "1:1";
type AudioTrack = "voice" | "music";
type Range = { id: string; start: number; end: number };
type SourceRange = Range & { source: string; label: string; volume: number };
import { placeVoice, type SoundPlan, type VoiceRange } from "./voicePlacement";
type Shot = { shotId?: string; sceneId?: string; shotNumber?: number; cutOnAction?: boolean };
type VideoClip = SourceRange & Shot & { fade: boolean };
type AudioClip = SourceRange & { at: number; track: AudioTrack };
type Caption = Range & { text: string };
const resolutions = ["720p", "1080p", "1440p", "2160p"] as const;
type Resolution = typeof resolutions[number];
export type TimelineEdit = { resolution?: Resolution; fps?: number; ratio: Ratio; clips: VideoClip[]; audio: AudioClip[]; captions: Caption[] };
export type TimelineSource = Shot & { uploaded?: boolean; source: string; label: string; kind: "video" | "audio"; seconds?: number; track?: AudioTrack;
  soundPlan?: SoundPlan; lineRanges?: VoiceRange[] };

const maxTime = 1800;
const maxClips = 256;
const maxAudio = 96;
const maxCaptions = 600;
const minSpan = 0.05;
const sourceUrl = /^\/v1\/workflow-media\/[a-f0-9]{32}\.(?:mp4|wav)$/;
const round = (value: number) => Math.round(value * 1000) / 1000;
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const span = (clip: Range) => clip.end - clip.start;
const lengthOf = (edit: TimelineEdit) => round(edit.clips.reduce((sum, clip) => sum + span(clip), 0));
const newId = () => crypto.randomUUID();
const timecode = (value: number) => {
  const hundredths = Math.floor(Math.max(0, value) * 100 + 0.0001);
  const minutes = Math.floor(hundredths / 6000);
  const seconds = Math.floor(hundredths / 100) % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}.${String(hundredths % 100).padStart(2, "0")}`;
};

export function initialTimeline(sources: TimelineSource[], strict = false): TimelineEdit {
  const clips: VideoClip[] = [];
  const audio: AudioClip[] = [];
  const pictures: { seconds: number; soundPlan?: SoundPlan }[] = [];
  let duration = 0;
  for (const source of sources) {
    if (!source.seconds || source.seconds < minSpan || !sourceUrl.test(source.source)) continue;
    if (strict && source.seconds > maxTime) throw new Error("单个片段超过 30 分钟。");
    const end = round(Math.min(maxTime, source.seconds));
    const base = { id: newId(), source: source.source, label: source.label.slice(0, 240), start: 0, end, volume: 1 };
    if (source.kind === "video" && clips.length < maxClips && duration + end <= maxTime) {
      const { shotId, shotNumber, sceneId } = source;
      pictures.push({ seconds: end, soundPlan: source.soundPlan });
      clips.push({ ...base, fade: false, shotId, shotNumber, sceneId, cutOnAction: source.cutOnAction || undefined });
      duration += end;
    } else if (source.kind === "audio" && audio.length < maxAudio) {
      audio.push({ ...base, at: 0, track: source.track ?? "music", volume: source.track === "voice" ? 1 : 0.25 });
    }
  }
  if (strict && clips.length + audio.length !== sources.length) throw new Error("素材超出时间线限制，请先在内置剪辑台分段。");
  const voices = audio.filter(row => row.track === "voice");
  if (voices.length === 1) {
    const voice = voices[0];
    const ranges = sources.find(item => item.source === voice.source)?.lineRanges ?? [];
    const placement = placeVoice(pictures, ranges);
    if (placement.length > maxAudio - audio.length + 1) throw new Error("对白过多，请按场分段。");
    if (placement.length) {
      audio.splice(audio.indexOf(voice), 1, ...placement.map(span => ({ ...voice, ...span, id: newId() })));
    }
    pictures.forEach(({ soundPlan }, i) => {
      if (!soundPlan || soundPlan.mode !== "native" || soundPlan.lines.length) clips[i].volume = 0;
    });
  }
  return { ratio: "16:9", resolution: "1080p", fps: 24, clips, audio, captions: [] };
}

export async function buildTimeline(sources: TimelineSource[]) {
  const timed = await Promise.all(sources.map(async item => item.seconds && !item.uploaded
    ? item : { ...item, seconds: await mediaDuration(item.source, item.kind) }));
  return initialTimeline(timed, true);
}

export async function mediaDuration(url: string, kind: "video" | "audio"): Promise<number> {
  return new Promise((resolve, reject) => {
    const player = document.createElement(kind);
    const timeout = window.setTimeout(() => finish(), 12_000);
    const finish = (duration?: number) => {
      window.clearTimeout(timeout);
      player.onloadedmetadata = null;
      player.onerror = null;
      player.removeAttribute("src");
      player.load();
      if (duration && Number.isFinite(duration)) resolve(duration);
      else reject(new Error("无法读取素材时长。"));
    };
    player.preload = "metadata";
    player.onloadedmetadata = () => finish(player.duration);
    player.onerror = () => finish();
    player.src = url;
  });
}

function seekMedia(player: HTMLMediaElement, time: number, volume: number, playing: boolean) {
  player.volume = clamp(volume, 0, 1);
  if (!player.readyState) return;
  if (Math.abs(player.currentTime - time) > (playing ? .3 : .008)) player.currentTime = clamp(time, 0, player.duration || time);
  if (playing && player.paused) void player.play().catch(() => {});
  if (!playing && !player.paused) player.pause();
}

function NumberField({ label, value, onChange }: { label: string; value: number; onChange: (value: number) => void }) {
  return <label>{label}<input key={value} type="number" step="0.01" min="0" defaultValue={round(value)}
    onBlur={event => { if (event.target.value.trim() && Number.isFinite(event.target.valueAsNumber)) onChange(event.target.valueAsNumber); }}
    onKeyDown={event => { if (event.key === "Enter") event.currentTarget.blur(); }} /></label>;
}

export function TimelineHeader({ heading, download }: {
  heading: ReactNode; download?: string;
}) {
  return <header className="workspace-header timeline-toolbar">
    <h1 className="studio-page-title" id="timeline-title">剪辑台</h1>
    {heading}
    {download && <div className="workspace-actions">
      <Button asChild variant="ghost" className="icon-button">
        <a href={download} download aria-label="下载已导出视频" title="下载已导出视频"><Download size={16} /></a>
      </Button>
    </div>}
  </header>;
}

export function TimelineEditor({ heading, value: saved, sources, series, onClose, onChange, onExport, busy, error, exported, editorContext }: {
  editorContext?: EditorContext;
  heading: ReactNode; value?: TimelineEdit; sources: TimelineSource[]; series?: SeriesContext;
  onClose: () => void; onChange: (edit: TimelineEdit) => void; onExport: (edit: TimelineEdit, delivery: boolean) => void;
  busy: boolean; error?: string; exported?: string;
}) {
  const seriesKey = series?.key;
  const [seed] = useState(() => {
    if (!saved && sources.some(s => (s.uploaded || !s.seconds) && sourceUrl.test(s.source)))
      return { timeline: initialTimeline([]), message: "", measure: sources };
    try { return { timeline: saved ?? initialTimeline(sources, true), message: "" }; }
    catch (e) {
      return { timeline: initialTimeline([]),
        message: (e instanceof Error ? e.message : "配音未对齐。") + " 原素材均保留在左侧，请分段添加。" };
    }
  });
  const [initial, setInitial] = useState(seed.timeline);
  const [measuring, setMeasuring] = useState(!!seed.measure);
  const value = saved ?? initial;
  const timeline = useRef(value);
  timeline.current = value;
  const [selection, setSelection] = useState<string>();
  const [playhead, setPlayhead] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [polishing, setPolishing] = useState(false);
  const [zoom, setZoom] = useState(56);
  const [trackViewportWidth, setTrackViewportWidth] = useState(0);
  const [shelf, setShelf] = useState<"linked" | "library">("linked");
  const [audioTarget, setAudioTarget] = useState<AudioTrack>("music");
  const [loading, setLoading] = useState("");
  const [notice, setNotice] = useState(seed.message);
  const [lengths, setLengths] = useState<Record<string, number>>({});
  const [dragging, setDragging] = useState<string>();
  const [trim, setTrim] = useState<{ id: string; edge: "start" | "end"; x: number; clip: VideoClip }>();
  const [trimmed, setTrimmed] = useState<VideoClip>();
  const [undo, setUndo] = useState<TimelineEdit[]>([]);
  const [redo, setRedo] = useState<TimelineEdit[]>([]);
  const video = useRef<HTMLVideoElement>(null);
  const workspace = useRef<HTMLElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const sound = useRef(new Map<string, HTMLAudioElement>());
  const videoFile = useRef<HTMLInputElement>(null);
  const audioFile = useRef<HTMLInputElement>(null);
  const library = useQuery({ queryKey: seriesAssetsKey(seriesKey ?? ""), queryFn: () => listSeriesAssets(seriesKey!), enabled: !!seriesKey && shelf === "library" });
  const media = shelf === "linked" ? sources : (library.data?.assets ?? []).flatMap<TimelineSource>(asset =>
    asset.url && (asset.kind === "audio" || asset.kind === "video") ? [{ source: asset.url, label: asset.title, kind: asset.kind,
      track: asset.type === "shot.voice" ? "voice" : asset.kind === "audio" ? "music" : undefined }] : []);

  const clips = value.clips.map(clip => clip.id === trimmed?.id ? trimmed : clip);
  let offset = 0;
  const rows = clips.map(clip => {
    const row = { clip, at: offset };
    offset += span(clip);
    return row;
  });
  const duration = round(offset);
  const time = clamp(playhead, 0, duration);
  const active = rows.find(row => time < row.at + span(row.clip)) ?? rows.at(-1);
  const activeIndex = active ? rows.findIndex(row => row.clip.id === active.clip.id) + 1 : 0;
  const nowLabel = active ? `第 ${active.clip.shotNumber ?? activeIndex} 镜 · ${active.clip.label}` : "";
  const local = active ? clamp(time - active.at, 0, span(active.clip)) : 0;
  const fadeLength = active?.clip.fade ? Math.min(.25, span(active.clip) / 3) : 0;
  const opacity = fadeLength && active ? clamp(Math.min(local, span(active.clip) - local) / fadeLength, 0, 1) : 1;
  const selectedVideo = rows.find(row => row.clip.id === selection);
  const selectedAudio = value.audio.find(row => row.id === selection);
  const selectedCaption = value.captions.find(row => row.id === selection);
  const pending = busy || !!loading || measuring;
  const hasEdits = !!saved;

  useEffect(() => {
    if (hasEdits || !seed.measure) { setMeasuring(false); return; }
    let current = true;
    setMeasuring(true);
    void buildTimeline(seed.measure).then(ready => {
      if (current) setInitial(ready);
    }).catch(e => {
      if (current) setNotice((e instanceof Error ? e.message : "读取素材失败。") + " 请从素材栏手动添加。");
    }).finally(() => { if (current) setMeasuring(false); });
    return () => { current = false; };
  }, [hasEdits, seed]);

  useEffect(() => {
    if (!playing || duration <= 0) return;
    let id = 0;
    let previous = performance.now();
    const advance = (now: number) => {
      const delta = (now - previous) / 1000;
      previous = now;
      setPlayhead(current => Math.min(duration, current + delta));
      id = requestAnimationFrame(advance);
    };
    id = requestAnimationFrame(advance);
    return () => cancelAnimationFrame(id);
  }, [playing, duration]);

  useEffect(() => {
    if (playing && (playhead >= duration || busy)) setPlaying(false);
    const moving = playing && !busy && time < duration;
    if (video.current && active) seekMedia(video.current, active.clip.start + local, active.clip.volume * opacity, moving);
    for (const row of value.audio) {
      const player = sound.current.get(row.id);
      if (player) seekMedia(player, row.start + clamp(time - row.at, 0, span(row)), row.volume,
        moving && time >= row.at && time < row.at + span(row));
    }
  }, [active, busy, duration, local, opacity, playing, playhead, time, value.audio]);

  useEffect(() => {
    workspace.current?.focus({ preventScroll: true });
    const view = scroll.current;
    if (!view) return;
    const observer = new ResizeObserver(([entry]) => setTrackViewportWidth(entry.contentRect.width));
    observer.observe(view);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const view = scroll.current;
    const x = zoom * time;
    if (playing && view && (x > view.scrollLeft + view.clientWidth - 12 || x < view.scrollLeft))
      view.scrollLeft = Math.max(0, x - view.clientWidth * .15);
  }, [playing, time, zoom]);

  function commit(next: TimelineEdit) {
    const previous = timeline.current;
    if (lengthOf(next) > maxTime || next.clips.length > maxClips || next.audio.length > maxAudio || next.captions.length > maxCaptions) {
      setNotice("时间线已达上限，请缩短时长或减少片段。");
      return;
    }
    setNotice("");
    setUndo(stack => [...stack.slice(-59), previous]);
    setRedo([]);
    onChange(next);
  }

  function history(direction: "undo" | "redo") {
    const from = direction === "undo" ? undo : redo;
    const setFrom = direction === "undo" ? setUndo : setRedo;
    const setTo = direction === "undo" ? setRedo : setUndo;
    const previous = from.at(-1);
    if (previous && !pending) {
      setFrom(from.slice(0, -1));
      setTo(stack => [...stack, value]);
      onChange(previous);
    }
  }

  async function place(source: TimelineSource) {
    if (!sourceUrl.test(source.source)) throw new Error("素材链接无效。");
    const end = round(Math.min(maxTime, source.seconds && !source.uploaded ? source.seconds : await mediaDuration(source.source, source.kind)));
    if (!Number.isFinite(end) || end < minSpan) throw new Error("素材长度不足一帧。");
    setLengths(previous => ({ ...previous, [source.source]: end }));
    const base = { id: newId(), source: source.source, label: source.label.slice(0, 240), start: 0, end, volume: 1 };
    const current = timeline.current;
    if (source.kind === "video") {
      const { shotId, shotNumber, sceneId } = source;
      commit({ ...current, clips: [...current.clips, { ...base, fade: false, shotId, shotNumber, sceneId }] });
      setPlayhead(lengthOf(current));
    } else {
      const track = source.track ?? audioTarget;
      commit({ ...current, audio: [...current.audio, { ...base, track, at: round(time), volume: track === "voice" ? 1 : .25 }] });
    }
    setSelection(base.id);
  }

  async function load(label: string, action: () => Promise<void>) {
    if (pending) return;
    setLoading(label);
    setNotice("");
    try { await action(); }
    catch (error) { setNotice(error instanceof Error ? error.message : "无法添加素材。"); }
    finally { setLoading(""); }
  }

  function importMedia(file: File, kind: "video" | "audio") {
    void load("正在导入素材…", async () => {
      const data = await uploadTimelineMedia(file, kind);
      const name = data[kind];
      if (!name) throw new Error("素材导入失败。");
      await place({ source: `/v1/workflow-media/${name}`, label: file.name, kind, seconds: data.seconds });
    });
  }

  function limitOf(clip: SourceRange) {
    return Math.min(maxTime, lengths[clip.source] ?? sources.find(source => source.source === clip.source)?.seconds ?? clip.end);
  }

  function crop<T extends SourceRange>(clip: T, edge: "start" | "end", at: number): T {
    return { ...clip, [edge]: round(edge === "start" ? clamp(at, 0, clip.end - minSpan) : clamp(at, clip.start + minSpan, limitOf(clip))) };
  }

  function updateVideo(next: VideoClip) {
    commit({ ...value, clips: value.clips.map(clip => clip.id === next.id ? next : clip) });
  }

  function reorder(from: string, to: number) {
    const order = [...value.clips];
    const before = order.findIndex(clip => clip.id === from);
    if (before < 0 || to < 0 || to >= order.length || to === before) return;
    const [clip] = order.splice(before, 1);
    order.splice(to, 0, clip);
    commit({ ...value, clips: order });
  }

  function split() {
    if (!active || pending) return;
    const clip = active.clip;
    const cut = round(clip.start + local);
    if (cut - clip.start < minSpan || clip.end - cut < minSpan) { setNotice("把播放头移到视频片段内再分割。"); return; }
    const second = { ...clip, id: newId(), start: cut };
    commit({ ...value, clips: value.clips.flatMap(row => row.id === clip.id ? [{ ...row, end: cut, cutOnAction: undefined }, second] : [row]) });
    setSelection(second.id);
  }

  function remove() {
    commit({ ...value, clips: value.clips.filter(clip => clip.id !== selection), audio: value.audio.filter(clip => clip.id !== selection),
      captions: value.captions.filter(row => row.id !== selection) });
    setSelection(undefined);
  }

  function addCaption() {
    const start = round(Math.min(time, Math.max(0, duration - minSpan)));
    const row = { id: newId(), start, end: round(Math.min(duration, start + 2.5)), text: "输入字幕" };
    commit({ ...value, captions: [...value.captions, row] });
    setSelection(row.id);
    setPlaying(false);
  }

  function togglePlay() {
    if (!duration || busy) return;
    if (time >= duration) setPlayhead(0);
    setPlaying(current => !current);
    if (!playing && video.current) void video.current.play().catch(() => {});
  }

  function keydown(event: KeyboardEvent<HTMLElement>) {
    const target = event.target instanceof HTMLElement ? event.target : null;
    if (target?.closest("input, textarea, select")) return;
    const key = event.key.toLowerCase();
    if (key === "escape") { event.preventDefault(); onClose(); }
    else if ((event.ctrlKey || event.metaKey) && key === "z") { event.preventDefault(); history(event.shiftKey ? "redo" : "undo"); }
    else if (key === " " && !target?.closest("button, a")) { event.preventDefault(); togglePlay(); }
    else if (key === "s" && !event.ctrlKey && !event.metaKey) { event.preventDefault(); split(); }
    else if (key === "delete" && selection && !pending) remove();
  }

  function startTrim(event: PointerEvent<HTMLSpanElement>, clip: VideoClip, edge: "start" | "end") {
    if (pending) return;
    event.stopPropagation();
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    setSelection(clip.id);
    setPlaying(false);
    setTrim({ id: clip.id, edge, x: event.clientX, clip });
  }

  const timelineSeconds = Math.max(duration, ...value.audio.map(row => row.at + span(row)), 8, trackViewportWidth / zoom);
  const tick = zoom < 35 ? 5 : zoom < 80 ? 2 : 1;
  const rulerStep = Math.max(tick, Math.ceil(timelineSeconds / 160 / tick) * tick);
  const trackWidth = Math.max(Math.floor(trackViewportWidth), Math.ceil(duration * zoom) + 20,
    ...value.audio.map(row => Math.ceil((row.at + span(row)) * zoom) + 20));
  const rulerTicks = Math.max(1, Math.floor((trackWidth - 42) / (rulerStep * zoom)) + 1);
  const captions = value.captions.filter(caption => time >= caption.start && time < caption.end);

  return <section ref={workspace} className="timeline-workspace" onKeyDown={keydown} tabIndex={-1} aria-labelledby="timeline-title">
      <TimelineHeader heading={heading} download={busy ? undefined : exported} />
      <NavigationAction>
        <Button variant="primary" className="app-nav-primary" title="正式交付需要当前片段通过独立合成前检查" disabled={pending || duration < minSpan}
          onClick={() => { setPlaying(false); onExport(value, true); }}>
          <Download size={14} aria-hidden="true" />{busy ? "导出中" : "导出交付 MP4"}
        </Button>
      </NavigationAction>
      <div className="timeline-top">
        <section className="timeline-shelf" aria-label="剪辑素材">
          <h2>素材 <span className="lc-number">{media.length}</span></h2>
          <div className="timeline-shelf-tabs">
            <button aria-pressed={shelf === "linked"} onClick={() => setShelf("linked")}>上游素材</button>
            <button aria-pressed={shelf === "library"} disabled={!seriesKey} onClick={() => setShelf("library")}>资产库</button>
          </div>
          <div className="timeline-import">
            <Button variant="ghost" disabled={pending} onClick={() => videoFile.current?.click()}><Film size={14} />导入视频</Button>
            <Button variant="ghost" disabled={pending} onClick={() => audioFile.current?.click()}><AudioLines size={14} />导入音频</Button>
            <input ref={videoFile} aria-label="导入视频" type="file" accept=".mp4,.mov,video/mp4,video/quicktime" hidden onChange={event => {
              const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) importMedia(file, "video");
            }} />
            <input ref={audioFile} aria-label="导入音频" type="file" accept=".wav,.mp3,.m4a,.aac,.flac,.ogg,audio/*" hidden onChange={event => {
              const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) importMedia(file, "audio");
            }} />
          </div>
          <label className="timeline-audio-target">导入音轨<select value={audioTarget} disabled={pending} onChange={event => setAudioTarget(event.target.value as AudioTrack)}>
            <option value="music">配乐</option><option value="voice">对白</option>
          </select></label>
          <ul className="timeline-materials">
            {media.map((source, index) => <li key={`${source.source}-${index}`}>
              <button type="button" title={`添加 ${source.label}`} disabled={pending} onClick={() => void load("正在读取素材…", () => place(source))}>
                {source.kind === "video" ? <Film size={19} /> : <AudioLines size={19} />}
                <span><strong>{source.label}</strong>{source.seconds ? <small>{timecode(source.seconds)}</small> : null}</span><Plus size={14} aria-hidden="true" />
              </button>
            </li>)}
          </ul>
          {!media.length && <p className="timeline-muted">{shelf === "library" && library.isFetching ? "正在读取资产库…" : "暂无可用素材"}</p>}
        </section>
        <section className="timeline-preview" aria-label="成片预览">
          <div className="timeline-player-space">
            <div className="timeline-screen" data-ratio={value.ratio}>
              {active ? <video key={active.clip.id} ref={video} src={active.clip.source} playsInline preload="auto" style={{ opacity }}
                onLoadedMetadata={event => {
                  const player = event.currentTarget;
                  setLengths(previous => ({ ...previous, [active.clip.source]: player.duration }));
                  seekMedia(player, active.clip.start + local, active.clip.volume * opacity, playing);
                }} onError={() => setNotice("预览无法读取该视频，请检查素材。")}/>
                : <div className="timeline-empty"><Film size={30} /><span>从左侧添加视频到时间线</span></div>}
              {captions.length > 0 && <div className="timeline-captions">{captions.map(row => <span key={row.id}>{row.text}</span>)}</div>}
            </div>
          </div>
          <div className="timeline-transport">
            <div className="timeline-position">
              <output>{timecode(time)} <span>/ {timecode(duration)}</span></output>
              <span className="timeline-now" aria-live="polite" title={nowLabel}>{nowLabel}</span>
            </div>
            <Button variant="ghost" className="timeline-play" aria-label={playing ? "暂停" : "播放"} disabled={!duration} onClick={togglePlay}>
              {playing ? <Pause size={19} /> : <Play size={19} />}
            </Button>
            <input aria-label="播放进度" type="range" min="0" max={duration || 1} step="0.01" value={time} disabled={!duration}
              onChange={event => { setPlaying(false); setPlayhead(event.target.valueAsNumber); }} />
            <label className="timeline-ratio">画幅<select value={value.ratio} disabled={pending} onChange={event => commit({ ...value, ratio: event.target.value as Ratio })}>
              {(["16:9", "9:16", "1:1"] as const).map(ratio => <option key={ratio}>{ratio}</option>)}
            </select></label>
          </div>
        </section>
        <aside className="timeline-inspector" aria-label="片段参数">
          <h2>{selectedVideo || selectedAudio || selectedCaption ? "属性" : "时间线概览"}</h2>
          <div className="timeline-output">
            <label>导出分辨率<select value={value.resolution ?? "720p"} disabled={pending}
              onChange={event => commit({ ...value, resolution: event.target.value as Resolution })}>
              {resolutions.map(size => <option value={size} key={size}>{size === "2160p" ? "4K" :
                value.ratio === "1:1" && size === "720p" ? "960 × 960" : size}</option>)}
            </select></label>
            <label>帧率<select value={value.fps ?? 24} disabled={pending}
              onChange={event => commit({ ...value, fps: Number(event.target.value) })}>
              {[24, 25, 30, 50, 60].map(rate => <option value={rate} key={rate}>{rate} fps</option>)}
            </select></label>
          </div>
          {selectedVideo || selectedAudio || selectedCaption ? <fieldset disabled={pending}>
            <legend>{selectedVideo?.clip.label ?? selectedAudio?.label ?? (selectedCaption ? "字幕" : "片段参数")}</legend>
            {selectedVideo && <>
              <NumberField label="入点（秒）" value={selectedVideo.clip.start} onChange={at => updateVideo(crop(selectedVideo.clip, "start", at))} />
              <NumberField label="出点（秒）" value={selectedVideo.clip.end} onChange={at => updateVideo(crop(selectedVideo.clip, "end", at))} />
              <NumberField label="原声（%）" value={selectedVideo.clip.volume * 100} onChange={amount => updateVideo({ ...selectedVideo.clip, volume: clamp(amount / 100, 0, 1) })} />
              <label className="timeline-toggle"><input type="checkbox" checked={selectedVideo.clip.fade}
                onChange={event => updateVideo({ ...selectedVideo.clip, fade: event.target.checked })} />淡入淡出</label>
              <div className="timeline-tools">
                <Button variant="ghost" aria-label="左移片段" disabled={rows[0]?.clip.id === selection}
                  onClick={() => reorder(selectedVideo.clip.id, rows.indexOf(selectedVideo) - 1)}><ChevronLeft size={15} />左移</Button>
                <Button variant="ghost" aria-label="右移片段" disabled={rows.at(-1)?.clip.id === selection}
                  onClick={() => reorder(selectedVideo.clip.id, rows.indexOf(selectedVideo) + 1)}>右移<ChevronRight size={15} /></Button>
              </div>
            </>}
            {selectedAudio && (() => {
              const update = (patch: Partial<AudioClip>) => commit({ ...value, audio: value.audio.map(row => row.id === selectedAudio.id ? { ...row, ...patch } : row) });
              return <>
                <label>音轨<select value={selectedAudio.track} onChange={event => update({ track: event.target.value as AudioTrack })}>
                  <option value="voice">对白</option><option value="music">配乐</option>
                </select></label>
                <NumberField label="时间线起点（秒）" value={selectedAudio.at} onChange={at => update({ at: round(clamp(at, 0, maxTime)) })} />
                <NumberField label="素材入点（秒）" value={selectedAudio.start} onChange={at => update(crop(selectedAudio, "start", at))} />
                <NumberField label="素材出点（秒）" value={selectedAudio.end} onChange={at => update(crop(selectedAudio, "end", at))} />
                <NumberField label="音量（%）" value={selectedAudio.volume * 100} onChange={amount => update({ volume: clamp(amount / 100, 0, 1) })} />
              </>;
            })()}
            {selectedCaption && (() => {
              const update = (patch: Partial<Caption>) => commit({ ...value, captions: value.captions.map(row => row.id === selectedCaption.id ? { ...row, ...patch } : row) });
              return <>
                <label>字幕内容<textarea key={selectedCaption.id} rows={3} maxLength={300} defaultValue={selectedCaption.text}
                  onBlur={event => { const text = event.target.value.trim(); if (text && text !== selectedCaption.text) update({ text }); }} /></label>
                <NumberField label="显示起点（秒）" value={selectedCaption.start} onChange={at => update({ start: round(clamp(at, 0, selectedCaption.end - minSpan)) })} />
                <NumberField label="显示终点（秒）" value={selectedCaption.end} onChange={at => update({ end: round(clamp(at, selectedCaption.start + minSpan, Math.max(duration, selectedCaption.end))) })} />
              </>;
            })()}
          </fieldset> : <dl className="timeline-summary">
            <dt>画幅</dt><dd>{value.ratio}</dd>
            <dt>视频时长</dt><dd>{timecode(duration)}</dd>
            <dt>视频片段</dt><dd>{value.clips.length}</dd>
            <dt>音频片段</dt><dd>{value.audio.length}</dd>
            <dt>字幕</dt><dd>{value.captions.length}</dd>
          </dl>}
        </aside>
      </div>
      <section className="timeline-edit" aria-labelledby="timeline-edit-title">
      {polishing && <PolishPanel timeline={value} initial={!saved} sources={sources} context={editorContext} busy={pending}
        onClose={() => setPolishing(false)} onApply={next => {
          setPlaying(false); setSelection(undefined); setPlayhead(0); commit(next); setPolishing(false);
        }}/>}
      <div className="timeline-edit-header">
        <h2 id="timeline-edit-title">时间线</h2>
        <div className="timeline-tools" role="group" aria-label="时间线工具">
          <Button variant="ghost" disabled={pending || !value.clips.length} onClick={() => {
            setPlaying(false); setPolishing(true);
          }}>剪辑师精剪</Button>
          <Button variant="ghost" aria-label="撤销" title="撤销 (Ctrl+Z)" disabled={pending || !undo.length} onClick={() => history("undo")}><Undo2 size={16} /></Button>
          <Button variant="ghost" aria-label="重做" title="重做 (Ctrl+Shift+Z)" disabled={pending || !redo.length} onClick={() => history("redo")}><Redo2 size={16} /></Button>
          <Button variant="ghost" aria-label="分割" title="分割 (S)" disabled={pending || !duration} onClick={split}><Scissors size={16} /></Button>
          <Button variant="ghost" aria-label="添加字幕" title="添加字幕" disabled={pending || duration < minSpan} onClick={addCaption}><Captions size={16} /></Button>
          <Button variant="ghost" aria-label="删除所选片段" title="删除所选片段 (Delete)" disabled={pending || !(selectedVideo || selectedAudio || selectedCaption)} onClick={remove}><Trash2 size={16} /></Button>
          <Button variant="ghost" disabled={pending || duration < minSpan} onClick={() => {
            setPlaying(false); onExport(value, false);
          }}><Download size={14} />导出草稿</Button>
        </div>
        <span role={error || notice ? "alert" : "status"}>{error || notice || loading || (measuring ? "正在读取素材时长…" : busy ? "正在导出成片…" : "")}</span>
        <label>缩放<input aria-label="时间线缩放" type="range" min="20" max="160" value={zoom} onChange={event => setZoom(event.target.valueAsNumber)} /></label>
      </div>
      <div className="timeline-tracks">
        <div className="timeline-track-labels" aria-hidden="true"><span/><span><Film size={15} />视频</span><span><AudioLines size={15} />对白</span><span><AudioLines size={15} />配乐</span><span><Captions size={15} />字幕</span></div>
        <div ref={scroll} className="timeline-scroll">
          <div className="timeline-grid" style={{ width: trackWidth, backgroundSize: `${rulerStep * zoom}px 100%` }}
            onPointerDown={event => {
              if (event.target instanceof HTMLElement && event.target.closest(".timeline-block")) return;
              const at = clamp((event.clientX - event.currentTarget.getBoundingClientRect().left) / zoom, 0, duration);
              setPlaying(false);
              setPlayhead(at);
              const hit = rows.find(row => at >= row.at && at < row.at + span(row.clip));
              if (hit) setSelection(hit.clip.id);
            }}>
            <div className="timeline-ruler" aria-hidden="true" style={{ backgroundSize: String(rulerStep * zoom / 5) + "px 5px" }}>{Array.from({ length: rulerTicks }, (_, index) =>
              <span key={index} style={{ left: index * rulerStep * zoom }}>{timecode(index * rulerStep).slice(0, 5)}</span>)}</div>
            <div className="timeline-track" aria-label="视频轨">
              {rows.map(({ clip, at }, index) => <div key={clip.id} className="timeline-block timeline-video-block" data-selected={selection === clip.id}
                style={{ left: at * zoom, width: Math.max(9, span(clip) * zoom) }} draggable={!pending && !trim}
                onDragStart={event => { event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", clip.id); setDragging(clip.id); }}
                onDragEnd={() => setDragging(undefined)} onDragOver={event => { if (dragging) event.preventDefault(); }} onDrop={event => {
                  event.preventDefault(); if (dragging) reorder(dragging, index); setDragging(undefined);
                }}>
                <button type="button" title={clip.label} onClick={() => { setSelection(clip.id); setPlayhead(at); setPlaying(false); }}><Film size={14} />{clip.label}</button>
                {(["start", "end"] as const).map(edge => <span key={edge} className={`timeline-trim timeline-trim--${edge}`} aria-hidden="true"
                  onPointerDown={event => startTrim(event, clip, edge)} onPointerMove={event => {
                    if (trim?.id === clip.id && trim.edge === edge) setTrimmed(crop(trim.clip, edge, trim.clip[edge] + (event.clientX - trim.x) / zoom));
                  }} onPointerUp={event => {
                    if (trim?.id === clip.id && trim.edge === edge) {
                      const next = crop(trim.clip, edge, trim.clip[edge] + (event.clientX - trim.x) / zoom);
                      if (next[edge] !== trim.clip[edge]) updateVideo(next);
                    }
                    setTrim(undefined); setTrimmed(undefined);
                  }} onPointerCancel={() => { setTrim(undefined); setTrimmed(undefined); }} />)}
              </div>)}
            </div>
            {(["voice", "music"] as const).map(track => <div key={track} className="timeline-track" aria-label={track === "voice" ? "对白轨" : "配乐轨"}>
              {value.audio.filter(row => row.track === track).map(row => <button type="button" key={row.id} title={row.label}
                className={`timeline-block timeline-audio-block timeline-audio-block--${track}`} data-selected={selection === row.id}
                style={{ left: row.at * zoom, width: Math.max(9, span(row) * zoom) }}
                onClick={() => { setSelection(row.id); setPlayhead(row.at); setPlaying(false); }}><AudioLines size={15} />{row.label}</button>)}
            </div>)}
            <div className="timeline-track" aria-label="字幕轨">
              {value.captions.map(row => <button type="button" key={row.id} className="timeline-block timeline-caption-block" data-selected={selection === row.id}
                style={{ left: row.start * zoom, width: Math.max(9, span(row) * zoom) }} title={row.text}
                onClick={() => { setSelection(row.id); setPlayhead(row.start); setPlaying(false); }}>{row.text}</button>)}
            </div>
            <div className="timeline-playhead" aria-hidden="true" style={{ left: time * zoom }} />
          </div>
        </div>
      </div>
      </section>
      {value.audio.filter(row => playing ? time + .5 >= row.at && time < row.at + span(row) : row.id === selectedAudio?.id).map(row =>
        <audio key={row.id} src={row.source} preload="auto" ref={element => {
          if (element) sound.current.set(row.id, element);
          else sound.current.delete(row.id);
        }} onLoadedMetadata={event => {
          const player = event.currentTarget;
          setLengths(previous => ({ ...previous, [row.source]: player.duration }));
          seekMedia(player, row.start + clamp(time - row.at, 0, span(row)), row.volume, playing && time >= row.at && time < duration);
        }} />)}
  </section>;
}
