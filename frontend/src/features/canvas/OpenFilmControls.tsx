import { useEffect, useRef, useState } from "react";
import { FilmPilot } from "./FilmPilot";
import { FilmLab } from "./FilmLab";
import { FilmEditor, type EditorContext } from "./FilmEditor";
import { RefreshCw } from "lucide-react";
import { filmCommand } from "../../shared/api/externalEditors";

type Clip = { id: string; label: string; track: number; start: number; end: number; at: number; volume: number };
type Job = { id: string; rev: string; mode: "preview" | "render"; status: string; progress: number;
  video?: string; seconds?: number; stale?: boolean };
type Timeline = { rev: string; clips: Clip[]; job?: Job };
type Props = {
  onActivity: (message: string) => void;
  editor?: EditorContext;
  openCopy: (project: string, auto: boolean, mix: string, ready?: boolean) => void;
  reviewPolicy?: { job: string; auto: boolean; mix: string };
  scope: string; project: string; studio: string; blocked: boolean; taken: string;
  onTake: (cut: { video: string; seconds: number }, version: string) => Promise<void>;
};
const fields = [["start", "入点 · 秒"], ["end", "出点 · 秒"], ["at", "位置 · 秒"], ["volume", "音量 · %"]] as const;
const describe = (e: unknown) => e instanceof Error ? e.message : "OpenFilm 连接失败";
const active = (job?: Job) => job?.status === "running" || job?.status === "waiting";

export function OpenFilmControls({ onActivity, editor, openCopy, reviewPolicy, scope, project, studio, blocked, taken, onTake }: Props) {
  const [timeline, setTimeline] = useState<Timeline>();
  const [selected, select] = useState("");
  const [job, setJob] = useState<Job>();
  const [dirty, setDirty] = useState(false);
  const [pilot, setPilot] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [refresh, reload] = useState(0);
  const [pollError, setPollError] = useState("");
  const automatic = useRef("");
  const latest = useRef({ blocked, onTake });
  latest.current = { blocked, onTake };
  const clip = timeline?.clips.find(c => c.id === selected) ?? timeline?.clips[0];
  const pending = active(job);
  const count = timeline?.clips.filter(c => /^video-\d+$/.test(c.id)).length ?? 0;
  const stale = job && (job.stale || job.rev !== timeline?.rev);
  const version = "desktop-" + job?.id;
  useEffect(() => {
    onActivity(pilot || (busy ? "正在处理剪辑…" : pending && job && !pollError
      ? "渲染中 · " + Math.round(job.progress * 100) + "%" : ""));
    return () => onActivity("");
  }, [onActivity, pilot, busy, pending, job, pollError]);

  useEffect(() => {
    let disposed = false;
    setError(""); setPollError("");
    filmCommand<Timeline>({ action: "timeline", scope, project, studio }).then(data => {
      if (!disposed) { setTimeline(data); setJob(data.job); setDirty(false); }
    }).catch(e => { if (!disposed) setError(describe(e)); });
    return () => { disposed = true; };
  }, [scope, project, studio, refresh]);

  useEffect(() => {
    if (!pending || !job || busy) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    const id = job.id;
    async function poll() {
      try {
        const result = await filmCommand<Job>({ action: "status", scope, project, studio, job: id });
        if (disposed) return;
        setJob(result);
        if (active(result)) { timer = setTimeout(poll, 1200); return; }
        if (automatic.current === result.id && result.status === "done" && !result.stale && result.video
            && result.seconds && !latest.current.blocked) {
          automatic.current = "";
          setBusy(true);
          try { await latest.current.onTake({ video: result.video, seconds: result.seconds }, "desktop-" + id); }
          catch (e) { setError(describe(e)); }
          finally { setBusy(false); }
        }
      } catch (e) { if (!disposed) setPollError(describe(e)); }
    }
    void poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [scope, project, studio, pending, job?.id, busy, refresh]);

  async function run(action: "edit" | "preview" | "render" | "cancel" | "take", changes?: object[]) {
    if (busy || !timeline) return;
    setBusy(true); setError(""); setPollError("");
    try {
      const request = { scope, project, studio, action, rev: timeline.rev, job: job?.id };
      if (action === "edit") {
        setTimeline(await filmCommand<Timeline>({ ...request, changes }));
        setDirty(false);
      } else if (action === "take") {
        const current = await filmCommand<Job>({ ...request, action: "status" });
        setJob(current);
        if (!current.video || !current.seconds || current.stale) throw new Error("时间线已更新，请刷新后重新渲染。");
        await latest.current.onTake({ video: current.video, seconds: current.seconds }, version);
      } else {
        if (action === "cancel") automatic.current = "";
        const current = await filmCommand<Job>(request);
        automatic.current = action === "render" ? current.id : "";
        setJob(current);
      }
    } catch (e) { setError(describe(e)); }
    finally { setBusy(false); }
  }

  return <section className="film-controls" aria-label="OpenFilm 时间线">
    <header><span>时间线{timeline && " · " + timeline.clips.length + " 个可调片段"}</span>
      <button title="刷新时间线" aria-label="刷新时间线" disabled={busy} onClick={() => reload(n => n + 1)}><RefreshCw size={14}/></button>
    </header>
    {timeline && !clip && <p>没有可调整的片段，请检查本集的视频或音频素材。</p>}
    {timeline && clip && <>
      {count > 0 && <FilmPilot key={"native-" + timeline.rev} request={{ scope, project, studio, rev: timeline.rev }}
        context={editor} onProgress={setPilot} count={count} disabled={dirty || busy || pending || blocked} openCopy={openCopy} onBusy={setBusy} />}
      {count > 0 && <FilmEditor openCopy={openCopy} reviewPolicy={reviewPolicy} request={{ scope, project, studio, rev: timeline.rev }}
        context={editor} count={count} disabled={dirty || busy || pending || blocked}
        preview={!stale && job?.mode === "preview" && job.status === "done" ? job.id : undefined}
        onBusy={value => { if (value) setError(""); setBusy(value); }}
        apply={async (changes, preview) => {
          const next = await filmCommand<Timeline>({ scope, project, studio, action: "edit", changes, rev: timeline.rev });
          setTimeline(next); setDirty(false); automatic.current = "";
          if (preview) {
            try {
              setJob(await filmCommand<Job>({ scope, project, studio, action: "preview", rev: next.rev }));
            } catch (e) { setError("剪点已应用，预览启动失败。" + describe(e)); }
          }
          return next.rev;
        }} />}
      {count > 0 && <FilmLab key={timeline.rev} request={{ scope, project, studio, rev: timeline.rev }}
        context={editor} disabled={dirty || busy || pending || blocked} openCopy={openCopy} onBusy={setBusy} />}
      <details>
        <summary>调整片段</summary>
        <select disabled={dirty || pending || busy} aria-label="时间线片段" value={clip.id} onChange={e => { select(e.target.value); setDirty(false); }}>
          {timeline.clips.map((c, i) => <option key={c.id} value={c.id}>{i + 1} · {c.label} · 轨道 {c.track}</option>)}
        </select>
        <form key={clip.id + timeline.rev + refresh} onChange={() => setDirty(true)} onSubmit={e => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          void run("edit", [{ id: clip.id, start: Number(data.get("start")), end: Number(data.get("end")),
            at: Number(data.get("at")), volume: Number(data.get("volume")) / 100 }]);
        }}>
          {fields.map(([key, text]) => <label key={key}>{text}
            <input disabled={busy || pending} required name={key} type="number" min={0} max={key === "volume" ? 100 : 1800} step="any"
              defaultValue={key === "volume" ? clip.volume * 100 : clip[key]} />
          </label>)}
          <button disabled={busy || pending || blocked}>应用到时间线</button>
        </form>
      </details>
      {dirty && <p>请先应用修改。刷新可放弃本次修改。</p>}
      {!pending && <footer>
        <button disabled={dirty || busy} onClick={() => void run("preview")}>预览 360p</button>
        <button className="primary" disabled={dirty || busy || blocked} onClick={() => void run("render")}>渲染并取回草稿</button>
      </footer>}
    </>}
    {job && pending && <footer role="status">
      <span>{job.status === "waiting" ? "排队中" : job.mode === "preview" ? "生成预览" : "渲染草稿"} · {Math.round(job.progress * 100)}%</span>
      <button disabled={busy} onClick={() => void run("cancel")}>取消任务</button>
    </footer>}
    {job?.status === "done" && job.video && <>
      <video controls playsInline preload="metadata" src={job.video} />
      {stale ? <p>此视频来自旧版时间线，请刷新后重新渲染。</p> : job.mode === "render" &&
        (taken === version ? <p>已取回为独立剪辑草稿。</p> :
          <button disabled={dirty || busy || blocked} onClick={() => void run("take")}>取回本次草稿</button>)}
    </>}
    {job?.status === "cancelled" && <p>任务已取消。</p>}
    {job && ["failed", "missing", "unverified"].includes(job.status) && <p role="alert">导出未通过验证，请检查 OpenFilm 的导出队列和素材。</p>}
    {(error || pollError) && <p role="alert">{error || pollError}</p>}
  </section>;
}
