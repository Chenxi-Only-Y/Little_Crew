import { useEffect, useRef, useState } from "react";
import type { EditorContext, Plan } from "./FilmEditor";
import { filmCommand } from "../../shared/api/externalEditors";

type Source = { project: string; studio: string; rev: string; scope: string };
type Job = Source & { job: string };
type Render = { id: string; video?: string; seconds?: number; status: string; progress: number; stale?: boolean };
type Review = { findings: {id: string; label: string; reason: string; action: "keep" | "trim" | "retake"}[]; repair?: Plan };
type NativePlan = Plan & { bindings: string[]; batches: number };
type Run = { pause?: boolean; resume?: () => void; task: string; cancelled: boolean; job?: Job; native?: boolean; done?: boolean };
type Props = { onProgress: (text: string) => void; request: Source; context?: EditorContext; count: number; disabled: boolean; onBusy: (busy: boolean) => void;
  openCopy: (project: string, auto: boolean, mix: string, ready?: boolean) => void };

export function FilmPilot({ onProgress, request, context, count, disabled, onBusy, openCopy }: Props) {
  const [brief, setBrief] = useState(context?.brief || "");
  const [model, setModel] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [effort, setEffort] = useState("auto");
  const [plan, setPlan] = useState<NativePlan>();
  const [copy, setCopy] = useState("");
  const [video, setVideo] = useState<Render>();
  const [review, setReview] = useState<Review>();
  const [errors, setErrors] = useState("");
  const [progress, setProgress] = useState("");
  const [pause, setPause] = useState<"pending" | "paused" | "">("");
  const [stopping, setStopping] = useState(false);
  const [needsReview, setNeedsReview] = useState(false);
  const [checked, setChecked] = useState(false);
  useEffect(() => { onProgress(progress); }, [progress, onProgress]);
  const [armed, setArmed] = useState("");
  const run = useRef<Run | null>(null);
  const target = useRef<Job | null>(null);
  const live = useRef(true);
  const calls = Math.ceil(count / 8);
  const key = JSON.stringify([request, brief, model, reviewer, effort, count, context?.script, context?.shots]);
  const locked = disabled || !!progress;
  const configured = context?.models.some(m => m.id === model && m.configured) &&
    (!reviewer || context?.reviewers?.some(m => m.id === reviewer && m.configured));

  function togglePause() {
    const step = run.current;
    if (!step || step.cancelled) return;
    step.pause = !step.pause;
    setPause(step.pause ? "pending" : "");
    if (!step.pause) step.resume?.();
  }

  function stop() {
    const step = run.current;
    if (!step) return;
    step.cancelled = true;
    step.resume?.();
    if (live.current) setStopping(true);
    if (live.current) setProgress("正在停止，已提交的模型请求可能计费…");
    const cancel = step.native ? { ...request, action: "native_cancel", task: step.task }
      : step.job && !step.done ? { ...step.job, action: "cancel" } : null;
    if (cancel) void filmCommand(cancel).catch(() => {
      if (live.current) setErrors("停止请求未能送达，请检查 OpenFilm 任务。");
    });
  }

  const latestStop = useRef(stop);
  latestStop.current = stop;
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; latestStop.current(); };
  }, []);

  async function start() {
    if (locked || run.current || !configured) return;
    if (armed !== key) { setArmed(key); return; }
    const step: Run = { task: crypto.randomUUID(), cancelled: false, native: true };
    run.current = step; onBusy(true); setArmed(""); setProgress("正在分析素材与剪点…");
    setNeedsReview(!!reviewer); setChecked(false); setStopping(false); setPause(""); target.current = null;
    setPlan(undefined); setReview(undefined); setCopy(""); setVideo(undefined); setErrors("");
    const check = () => {
      if (!live.current || step.cancelled) throw new Error("已停止后续步骤。已提交的请求仍可能计费。");
    };
    async function checkpoint(next: string) {
      check();
      if (step.pause) {
        setProgress("已暂停 · 下一步" + next);
        setPause("paused");
        await new Promise<void>(resolve => { step.resume = resolve; });
        step.resume = undefined;
        check();
      }
      setProgress(next + "…");
    }
    const timer = setInterval(async () => {
      if (!step.native || !live.current || step.cancelled) return;
      try {
        const s = await filmCommand<{ active: boolean; stage: string; completed: number }>({
          ...request, action: "native_status", task: step.task });
        if (s.active && run.current === step && step.native && !step.cancelled)
          setProgress(s.stage + " · 完成 " + s.completed + "/" + calls + " 批");
      } catch { /* The actual request remains authoritative. */ }
    }, 1200);
    try {
      const editorTask = context?.editorTask;
      const decision = await filmCommand<NativePlan>({ ...request, editorTask, action: "editor_native", task: step.task,
        model, effort, brief, script: context?.script, shots: context?.shots, workflow: context?.workflow,
        pace: "normal", deep: { order: "keep", transition: "auto", speech: false, beats: true, story: "auto", mix: "soft" },
        maxCalls: calls, confirmModelUse: true });
      step.native = false; check();
      if (!decision.ticket || decision.rev !== request.rev || decision.batches !== calls) throw new Error("原生方案未通过版本校验。");
      setPlan(decision); await checkpoint("另存多轨副本");
      const { project } = await filmCommand<{project: string}>({ ...request, editorTask, action: "editor_copy", ticket: decision.ticket });
      setCopy(project); check();
      const scope = request.scope;
      const { studio } = await filmCommand<{studio?: string}>({ scope, project, action: "reopen" });
      check();
      if (!studio) throw new Error("副本已创建，等待 OpenFilm 连接。");
      const fresh = { scope, project, studio };
      const { rev, clips } = await filmCommand<{rev: string; clips: {id:string; label:string}[]}>({ ...fresh, action: "timeline" });
      check();
      if (decision.items.some((c, i) => clips.find(s => s.id === "video-" + i)?.label !== c.label))
        throw new Error("工程片段已变化，请核对副本。");
      await checkpoint("渲染预览");
      const job = await filmCommand<Render>({ ...fresh, rev, action: "preview" });
      const query = { ...fresh, rev, job: job.id };
      target.current = step.job = query;
      if (step.cancelled) stop();
      while (true) {
        check();
        const status = await filmCommand<Render>({ ...query, editorTask, action: "status" });
        check();
        if (status.stale) throw new Error("OpenFilm 副本已变化，请重新核对。");
        if (status.status === "done" && status.video) {
          step.done = true; setVideo(status);
          break;
        }
        if (!["waiting", "running"].includes(status.status)) throw new Error("预览未完成，请核对导出队列。");
        setProgress("渲染副本 · " + Math.round(status.progress * 100) + "%");
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
      await checkpoint("检查时长和黑场");
      const local = await filmCommand<{issues: string[]}>({ ...query, action: "editor_review" });
      check();
      setChecked(true);
      if (local.issues.length) setErrors(local.issues.join(" · "));
      if (reviewer) {
        await checkpoint("独立审片员复核");
        const notes = await filmCommand<Review>({ ...query, editorTask, action: "editor_verdict", model: reviewer, maxCalls: calls, confirmModelUse: true });
        check(); setReview(notes);
      }
    } catch (e) { if (live.current) setErrors(e instanceof Error ? e.message : "原生剪辑未完成。"); }
    finally {
      clearInterval(timer); run.current = null;
      if (live.current) { onBusy(false); setProgress(""); setPause(""); setStopping(false); }
    }
  }
  async function fix() {
    if (!target.current || !review?.repair?.ticket || locked) return;
    onBusy(true); setErrors("");
    try {
      const saved = await filmCommand<{project:string}>({ ...target.current, action: "editor_copy", ticket: review.repair.ticket });
      if (live.current) openCopy(saved.project, false, "soft");
    } catch (e) { setErrors(e instanceof Error ? e.message : "返修副本创建失败。"); }
    finally { if (live.current) onBusy(false); }
  }
  return <details className="film-agent" open>
    <summary>自动剪辑</summary>
    <div className="film-agent-body">
      {(progress || plan || video) && <div className="film-process">
        {["分析", "副本", "预览", "检查", ...(needsReview ? ["复核"] : [])].map((name, i) =>
          <span key={name} data-done={!![plan, copy, video, checked, review][i]}>{name}</span>)}
      </div>}
      {progress && <><p role="status">{progress}</p><footer>
        <button disabled={stopping} onClick={togglePause}>{pause === "paused" ? "继续" : pause ? "取消暂停" : "本步后暂停"}</button>
        <button disabled={stopping} onClick={stop}>停止剪辑</button>
      </footer></>}
      {errors && <p role="alert">{errors}</p>}
      {video && <video controls preload="metadata" playsInline aria-label="剪辑预览" src={video.video}/>}
      {video && <p>{video.seconds} 秒预览{context?.editorTask && " · 已回传小导对话"}{checked && !errors && " · 本机检查通过"}</p>}
      {copy && <button disabled={locked} onClick={() => openCopy(copy, false, "soft", true)}>查看副本并调整剪点</button>}
      {!progress && <>
      <label>剪辑要求<input disabled={locked} value={brief} maxLength={500} placeholder="前半段留白，结尾加快节奏"
        onChange={e => setBrief(e.target.value)}/></label>
      <div className="film-choices">
        <label>剪辑师<select disabled={locked} value={model} onChange={e => setModel(e.target.value)}>
          <option value="">选择视觉模型</option>
          {context?.models.map(m => <option key={m.id} disabled={!m.configured} value={m.id}>{m.title}</option>)}
        </select></label>
        <label>推理强度<select value={effort} disabled={locked} onChange={e => setEffort(e.target.value)}>
          <option value="auto">自动</option><option value="low">低</option><option value="medium">中</option><option value="high">高</option>
        </select></label>
      </div>
      <label>预览复核<select disabled={locked} value={reviewer} onChange={e => setReviewer(e.target.value)}>
        <option value="">仅本机检查</option>
        {context?.reviewers?.map(m => <option key={m.id} value={m.id} disabled={!m.configured}>独立审片 · {m.title}</option>)}
      </select></label>
      {armed === key && <p>将发送 {count} 镜采样帧、剪辑要求和可用的剧本、分镜摘要，剪辑师最多调用 {calls} 次。
        {reviewer && "另发预览采样帧给审片员，最多调用 " + calls + " 次。"}按供应商计费。自动另存、预览，不覆盖原片。</p>}
      <button className="primary" disabled={!configured || locked} onClick={() => void start()}>
        {armed === key ? "确认剪辑并预览" : "交给剪辑师"}</button>
      </>}
      {plan && <details><summary>剪辑清单 · {plan.before} → {plan.after} 秒</summary>
        {plan.items.map(c => <p key={c.id}>{c.label} · 首尾减 {c.head} / {c.tail} 秒　{c.reason}</p>)}
        {plan.warnings.map(w => <p key={w}>{w}</p>)}
      </details>}
      {review && <>
        <strong>独立审片意见 · 仅供返修</strong>
        {review.findings.map(f => {
          const node = plan?.bindings[Number(f.id.slice(6))];
          return <div key={f.id}><p>{f.label} · {f.action === "keep" ? "保留" : f.action === "retake" ? "补拍" : "调整剪点"}　{f.reason}</p>
            {f.action === "retake" && (node && context?.retake ?
              <button disabled={locked} onClick={() => context.retake?.(node, f.reason)}>发给小导 · 补拍草稿</button>
              : <p>未匹配唯一来源，请手动核对补拍节点。</p>)}</div>;
        })}
        {review.repair?.ticket && <button disabled={locked} onClick={() => void fix()}>另存返修副本并预览 · {review.repair.after} 秒</button>}
      </>}
    </div>
  </details>;
}
