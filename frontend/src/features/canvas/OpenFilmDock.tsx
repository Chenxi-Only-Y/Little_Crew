import { useEffect, useRef, useState } from "react";
import { Dock, message, type DockProps } from "./ExternalEditors";
import { filmCommand } from "../../shared/api/externalEditors";
import { buildTimeline, type TimelineEdit, type TimelineSource } from "./TimelineEditor";
import { FilmGateway } from "./FilmGateway";
import { OpenFilmControls } from "./OpenFilmControls";

type Project = { latest?: string; studio?: string; project: string; file: string; path: string };
type Cut = { video: string; seconds: number };

export default function OpenFilmDock(props: DockProps & {
  cliOnly?: boolean;
  editor?: import("./FilmEditor").EditorContext;
  scope: string; saved?: TimelineEdit; sources: TimelineSource[]; blocked: boolean;
  origin?: { project: string; revision: string };
  onImport: (timeline: TimelineEdit, project: string, revision: string) => Promise<void>;
}) {
  // Freeze the export at click time so background results never relaunch a project.
  const [input] = useState(() => ({ background: !props.cliOnly, scope: props.scope, sources: props.sources, saved: props.saved, origin: props.origin }));
  const [branch, setBranch] = useState<string[]>([]);
  const autoPreview = useRef("");
  const reviewPolicy = useRef({ project: "", job: "", auto: false, mix: "off" });
  const [project, setProject] = useState<Project>();
  const [revision, setRevision] = useState("");
  const [taken, setTaken] = useState(props.origin?.revision ?? "");
  const [activity, setActivity] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);
  const [copied, setCopied] = useState(false);
  const live = useRef(false);
  useEffect(() => {
    live.current = true;
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function connect() {
      setError(""); setProject(undefined); setRevision("");
      const selected = branch[branch.length - 1] ?? input.origin?.project;
      const timeline = selected ? undefined : input.saved ?? await buildTimeline(input.sources);
      if (closed) return;
      const result = await filmCommand<Project>(selected
        ? { action: "reopen", scope: input.scope, project: selected, background: input.background }
        : { action: "open", scope: input.scope, timeline, background: input.background });
      if (closed) return;
      if (result.studio && autoPreview.current === result.project) {
        autoPreview.current = "";
        const request = { scope: input.scope, project: result.project, studio: result.studio };
        try {
          const { rev } = await filmCommand<{ rev: string }>({ ...request, action: "timeline" });
          if (!closed) {
            const job = await filmCommand<{ id: string }>({ ...request, action: "preview", rev });
            if (!closed && reviewPolicy.current.project === result.project) reviewPolicy.current.job = job.id;
          }
        } catch (e) { if (!closed) setError("精剪副本已保存，预览未启动。" + message(e)); }
      }
      if (closed) return;
      setProject(result);
      let previous = "";
      async function poll() {
        if (closed) return;
        try {
          const state = await filmCommand<{ revision?: string }>({ action: "poll", scope: input.scope, project: result.project });
          if (closed) return;
          setRevision(state.revision === previous ? previous : "");
          previous = state.revision ?? "";
          timer = setTimeout(poll, 1800);
        } catch (e) { setError(message(e)); }
      }
      void poll();
    }
    void Promise.resolve().then(connect).catch(e => { if (!closed) setError(message(e)); });
    return () => { closed = true; live.current = false; clearTimeout(timer); };
  }, [input, attempt, branch]);

  // Use current canvas state after the file has been checked, never a captured older plan.
  const current = useRef(props);
  current.current = props;
  async function take(rendered?: Cut, version = revision) {
    if (!project || pending || !version) return;
    setPending(true); setError("");
    try {
      const cut = rendered ?? await filmCommand<Cut>({ action: "import", scope: input.scope, project: project.project, revision });
      if (!live.current) return;
      if (current.current.blocked || input.scope !== current.current.scope) throw new Error("画布已变化，请重新打开工程。");
      await current.current.onImport({ ratio: input.saved?.ratio ?? "16:9", resolution: input.saved?.resolution ?? "1080p", fps: input.saved?.fps ?? 24, audio: [], captions: [],
        clips: [{ id: crypto.randomUUID(), source: cut.video, label: "OpenFilm 剪辑草稿",
          start: 0, end: cut.seconds, volume: 1, fade: false }] }, project.project, version);
      setTaken(version);
    } catch (e) { setError(message(e)); }
    finally { setPending(false); }
  }
  async function openDesktop() {
    if (!project || activity || pending) return;
    setPending(true); setError("");
    try {
      await filmCommand({ action: "reopen", scope: input.scope, project: project.project, background: false });
    } catch (e) { setError(message(e)); }
    finally { setPending(false); }
  }
  return <Dock title="剪辑师" activity={activity} onClose={props.onClose}>
    {branch.length > 0 && <button disabled={!!activity || pending || props.blocked || (!project && !error)} onClick={() => {
      autoPreview.current = ""; reviewPolicy.current.auto = false; setBranch(prev => prev.slice(0, -1));
    }}>返回上版工程</button>}
    {project ? <>
      {project.latest && <button disabled={!!activity || pending || props.blocked}
        onClick={() => setBranch(prev => [...prev, project.latest!])}>打开上次精剪副本</button>}
      {project.studio && <OpenFilmControls key={project.project} onActivity={setActivity}
        reviewPolicy={reviewPolicy.current.project === project.project ? reviewPolicy.current : undefined}
        openCopy={(next, auto, mix, ready) => {
        if (!live.current || current.current.scope !== input.scope) return;
        setProject(undefined);
        reviewPolicy.current = { project: next, job: "", auto, mix };
        autoPreview.current = ready ? "" : next; setBranch(prev => [...prev, next]);
      }} editor={branch.length && props.editor ? { ...props.editor, brief: undefined, editorTask: undefined } : props.editor} scope={input.scope} project={project.project} studio={project.studio}
        blocked={props.blocked || pending} taken={taken} onTake={take} />}
      {(!project.studio || revision) && <p role="status">{revision ? taken === revision ? "已添加独立剪辑草稿，原时间线已保留。" : "已检测到导出文件，可取回为单片段草稿。"
        : "在 OpenFilm 中导出到工程目录，文件名为 " + project.file}</p>}
      <div>{project.studio && <button disabled={!!activity || pending} onClick={() => void openDesktop()}>在 OpenFilm 打开</button>}
        <button title={project.path} onClick={() => navigator.clipboard.writeText(project.path)
        .then(() => setCopied(true)).catch(() => setError(project.path))}>{copied ? "已复制" : "复制工程路径"}</button>
        {(!project.studio || revision) && <button className="primary" disabled={!revision || taken === revision || pending || props.blocked} onClick={() => void take()}>
          {pending ? "正在取回…" : project.studio ? "取回手动导出" : "取回剪辑草稿"}</button>}</div>
    </> : !error && <p role="status">{input.background ? "正在准备后台剪辑…" : "正在打开 OpenFilm…"}</p>}
    <FilmGateway context={props.editor}/>
    {error && <p role="alert">{error}</p>}
    <div><button disabled={!!activity || pending} onClick={props.onInternal}>内置剪辑台</button>
      {(project || error) && <button disabled={!!activity || pending} onClick={() => { reviewPolicy.current.auto = false; retry(n => n + 1); }}>重新连接</button>}</div>
  </Dock>;
}
