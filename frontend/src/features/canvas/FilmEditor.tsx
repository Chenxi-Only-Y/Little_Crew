import { useEffect, useRef, useState } from "react";
import type { CanvasModelChoice } from "../../shared/api/client";
import { filmCommand } from "../../shared/api/externalEditors";

export type EditorContext = { models: CanvasModelChoice[]; script: string; shots: string;
  brief?: string; editorTask?: string; workflow?: object; reviewers?: CanvasModelChoice[]; retake?: (nodeId: string, reason: string) => void };
type Request = { scope: string; project: string; studio: string; rev: string };
type Cut = { id: string; label: string; head: number; tail: number; reason: string;
  at?: number; position?: number; role?: string; fade?: boolean; beat?: number | null };
export type Plan = { rev: string; changes: object[]; undo: object[]; items: Cut[]; warnings: string[];
  ticket?: string;
  deep?: { hits: number; beats: number; captions: number; audio: number; moved: number;
    mix?: { label: string; db: number; regions: number }[];
    transcript: { at: number; text: string }[] };
  before: number; after: number; calls: number; model: string };
type Review = { job?: string; count: number; issues: string[]; repair?: Plan };
type Props = {
  request: Request; context?: EditorContext; count: number; disabled: boolean; preview?: string;
  openCopy: (project: string, auto: boolean, mix: string) => void;
  reviewPolicy?: { job: string; auto: boolean; mix: string };
  onBusy: (value: boolean) => void;
  apply: (changes: object[], preview: boolean) => Promise<string>;
};
const message = (e: unknown) => e instanceof Error ? e.message : "剪辑分析未完成，请刷新时间线。";

export function FilmEditor({ request, context, count, disabled, preview, onBusy, openCopy, reviewPolicy, apply }: Props) {
  const [model, setModel] = useState("");
  const [brief, setBrief] = useState("");
  const [deep, setDeep] = useState(false);
  const [story, setStory] = useState("auto");
  const [mix, setMix] = useState("soft");
  const [auto, setAuto] = useState(false);
  const automatic = useRef("");
  const [order, setOrder] = useState("keep");
  const [transition, setTransition] = useState("auto");
  const [speech, setSpeech] = useState(false);
  const [beats, setBeats] = useState(true);
  const [pace, setPace] = useState("normal");
  const [confirmation, confirm] = useState("");
  const [result, setResult] = useState<Plan>();
  const [undo, setUndo] = useState<{ rev: string; changes: object[] }>();
  const [feedback, setFeedback] = useState<Review>();
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const [working, setWorking] = useState("");
  const chosen = context?.models.find(m => m.id === model && m.configured);
  const calls = Math.ceil(count / 8);
  const key = JSON.stringify([request, model, pace, brief, count, deep, order, transition, speech, beats, story, mix, context?.script, context?.shots]);
  const plan = result?.rev === request.rev ? result : undefined;
  const policy = reviewPolicy?.job === preview ? reviewPolicy : undefined;
  const allowed = !disabled && !working && (!model || !!chosen);

  useEffect(() => {
    setFeedback(undefined); setChecking(!!preview);
    if (!preview) return;
    let closed = false;
    filmCommand<Review>({ ...request, action: "editor_review", job: preview, copyMode: !!policy, mix: policy?.mix ?? "off" })
      .then(data => { if (!closed) setFeedback({ ...data, job: preview }); })
      .catch(e => { if (!closed) setError(message(e)); })
      .finally(() => { if (!closed) setChecking(false); });
    return () => { closed = true; };
  }, [preview, request.rev, request.project, request.studio, request.scope, policy]);

  useEffect(() => {
    const repair = feedback?.repair;
    if (!policy?.auto || !preview || feedback?.job !== preview || !repair?.ticket || repair.rev !== request.rev || disabled ||
        working || automatic.current === preview || policy.job !== preview) return;
    automatic.current = preview;
    void createCopy(repair, true);
  }, [feedback, preview, policy, disabled, working, request.rev]);

  function reset() { setAuto(false); setResult(undefined); confirm(""); setError(""); }
  async function analyze() {
    if (!allowed) return;
    if (chosen && confirmation !== key) { confirm(key); return; }
    reset(); onBusy(true); setWorking(deep ? (speech ? "正在分析画面、配乐并离线识别对白…" : "正在分析画面与音轨…") : chosen ? "正在抽帧并分析画面…" : "正在本机检查剪点…");
    try {
      setResult(await filmCommand<Plan>({ ...request, action: "editor_plan", pace, model,
        ...(deep ? { deep: { order, transition, beats, speech, story, mix } } : {}),
        ...(chosen ? { brief, script: context?.script, shots: context?.shots, maxCalls: calls, confirmModelUse: true } : {}) }));
    } catch (e) { setError(message(e)); }
    finally { setWorking(""); onBusy(false); }
  }

  async function createCopy(selected: Plan, automaticRepair = false) {
    if (!selected.ticket || disabled || working) return;
    const repairing = selected === feedback?.repair;
    setError(""); onBusy(true); setWorking(automaticRepair ? "正在返修黑场并另存副本…" : "正在创建精剪副本…");
    try {
      const copy = await filmCommand<{ project: string }>({ ...request, action: "editor_copy", ticket: selected.ticket });
      openCopy(copy.project, !repairing && auto, repairing ? policy?.mix ?? "off" : mix);
    } catch (e) { setError(message(e)); }
    finally { setWorking(""); onBusy(false); }
  }

  async function commit(revert: boolean) {
    const changes = revert ? undo?.rev === request.rev && undo.changes : plan?.changes;
    if (!changes || !changes.length || disabled || working) return;
    setError(""); onBusy(true); setWorking(revert ? "正在恢复剪点…" : "正在应用剪点…");
    try {
      const rev = await apply(changes, !revert);
      setUndo(!revert && plan ? { rev, changes: plan.undo } : undefined);
      reset();
    } catch (e) { setError(message(e)); }
    finally { setWorking(""); onBusy(false); }
  }

  return <details className="film-agent" open>
    <summary>剪辑师 · {count} 镜</summary>
    <div className="film-agent-body">
      <div className="film-mode">
        <button aria-pressed={!deep} disabled={disabled} onClick={() => { reset(); setDeep(false); }}>剪点调整</button>
        <button aria-pressed={deep} disabled={disabled} onClick={() => { reset(); setDeep(true); }}>多轨精剪</button>
      </div>
      <label>分析方式
        <select disabled={disabled} value={model} onChange={e => { reset(); setModel(e.target.value); if (!e.target.value && order === "model") setOrder("keep"); }}>
          <option value="">本机抽帧 · 免费</option>
          {context?.models.map(m => <option key={m.id} disabled={!m.configured} value={m.id}>
            {m.title}{!m.configured && " · 未配置"}</option>)}
        </select>
      </label>
      <label>节奏
        <select disabled={disabled} value={pace} onChange={e => { reset(); setPace(e.target.value); }}>
          <option value="preserve">保留停顿 · 只清黑场</option>
          <option value="normal">自然</option>
          <option value="brisk">紧凑</option>
        </select>
      </label>
      {deep && <>
        <div className="film-choices">
          <label>镜头顺序
            <select disabled={disabled} value={order} onChange={e => { reset(); setOrder(e.target.value); }}>
              <option value="keep">原顺序</option>
              <option value="motion">动势递增</option>
              {chosen && <option value="model">按剧情重排</option>}
            </select>
          </label>
          <label>转场
            <select disabled={disabled} value={transition} onChange={e => { reset(); setTransition(e.target.value); }}>
              <option value="auto">自动</option>
              <option value="keep">保留原样</option>
              <option value="cut">硬切</option>
              <option value="fade">淡入淡出</option>
            </select>
          </label>
        </div>
        <div className="film-choices">
          <label>叙事节奏
            <select value={story} disabled={disabled} onChange={e => { reset(); setStory(e.target.value); }}>
              <option value="auto">逐镜适配</option>
              <option value="hold">情绪留白</option>
              <option value="drive">紧张推进</option>
              <option value="off">跟随节奏</option>
            </select>
          </label>
          <label>对白时配乐
            <select value={mix} disabled={disabled} onChange={e => { reset(); setMix(e.target.value); }}>
              <option value="soft">降低 9 dB</option>
              <option value="strong">降低 15 dB</option>
              <option value="off">不调整</option>
            </select>
          </label>
        </div>
        <div className="film-options">
          <button role="switch" aria-checked={beats} disabled={disabled}
            onClick={() => { reset(); setBeats(!beats); }}>配乐卡点</button>
          <button role="switch" aria-checked={speech} disabled={disabled}
            onClick={() => { reset(); setSpeech(!speech); }}>离线识别对白</button>
        </div>
        {story !== "off" && <p>{chosen ? "结合可用的剧本、分镜和画面判断每镜作用。" : "本机按对白、镜头位置与画面变化调节停顿。"}</p>}
        {order === "model" && count > 8 && <p>按剧情在每组 8 镜内调整顺序。</p>}
        {speech && <p>本机 Faster Whisper 识别，已有字幕会保留。</p>}
      </>}
      {chosen && <label>剪辑要求
        <input disabled={disabled} maxLength={500} value={brief} placeholder="如，保留转身前的停顿"
          onChange={e => { reset(); setBrief(e.target.value); }} />
      </label>}
      {chosen && confirmation === key && <p role="status">
        将向 {chosen.title} 发送 {count} 镜的抽帧、片名、剪辑要求{context?.script && "、剧本节选"}{context?.shots && "、分镜节选"}。
        最多 {calls} 次调用，按服务商计费，暂无可靠报价。
      </p>}
      <footer>
        <button disabled={!allowed} onClick={() => void analyze()}>
          {chosen && confirmation === key ? "确认分析" : deep ? "生成精剪方案" : "分析剪点"}</button>
        {undo?.rev === request.rev && <button disabled={disabled} onClick={() => void commit(true)}>撤销剪辑</button>}
      </footer>
      {working && <p role="status">{working}</p>}
      {plan && <>
        <strong>{plan === feedback?.repair ? "预览返修" : plan.model ? chosen?.title : "本机分析"} · {plan.items.length} 镜</strong>
        <strong>视频净时长 {plan.before} → {plan.after} 秒</strong>
        {plan.deep && <>
          <p>重排 {plan.deep.moved} 镜 · 对齐 {plan.deep.hits} 处重拍 · {plan.deep.audio} 段音频 · {plan.deep.captions} 条字幕</p>
          {plan.deep.mix?.map((m, i) => <p key={i}>{m.label} · {m.regions} 段对白期间降低 {m.db} dB</p>)}
          {plan.deep.transcript.length > 0 && <details>
            <summary>识别对白 · {plan.deep.transcript.length} 条</summary>
            <div className="film-agent-list">{plan.deep.transcript.map((s, i) => <p key={i}>{s.at} 秒　{s.text}</p>)}</div>
          </details>}
        </>}
        <div className="film-agent-list">
          {plan.items.map((row, i) => <div key={row.id}>
            <span>{plan.deep && (i + 1) + "　"}{row.label}{row.role && " · " + row.role}</span>
            {plan.deep && <p>{row.at} 秒 · {row.fade ? "淡入淡出" : "硬切"}
              {row.position !== i + 1 && " · 原第 " + row.position + " 镜"}
              {row.beat != null && " · " + row.beat + " 秒卡点"}</p>}
            <p>{row.reason}</p>
            {(row.head > 0 || row.tail > 0) && <p>去头 {row.head} 秒 · 去尾 {row.tail} 秒</p>}
          </div>)}
        </div>
        {plan.warnings.map(text => <p key={text}>{text}</p>)}
        {plan.ticket && plan !== feedback?.repair && <div className="film-options film-repair">
          <button role="switch" aria-checked={auto} disabled={disabled}
            onClick={() => setAuto(!auto)}>预览有残余黑场时自动返修一次</button>
          {auto && <p>另存返修副本并复查，不再调用模型。</p>}
        </div>}
        {plan.ticket ? <button className="primary" disabled={disabled} onClick={() => void createCopy(plan)}>
          {plan === feedback?.repair ? "另存返修副本并预览" : "新建精剪副本并预览"}</button>
          : plan.changes.length > 0 ? <button className="primary" disabled={disabled} onClick={() => void commit(false)}>应用并预览</button>
          : <p>时间线保持原样。</p>}
      </>}
      {checking && <p role="status">正在复查预览剪点…</p>}
      {feedback && <div>
        <strong>预览复查 · {feedback.count} 镜</strong>
        {!feedback.issues.length && <p>未检出首尾黑场或片段超时。</p>}
        {feedback.issues.map((issue, i) => <p key={i}>{issue}</p>)}
        {feedback.repair && plan !== feedback.repair && <button disabled={disabled} onClick={() => {
          reset(); setResult(feedback.repair);
        }}>查看黑场返修方案</button>}
      </div>}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
