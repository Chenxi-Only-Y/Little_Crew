import { useEffect, useRef, useState } from "react";
import { filmCommand } from "../../shared/api/externalEditors";
import type { EditorContext, Plan } from "./FilmEditor";

type Request = { scope: string; project: string; studio: string; rev: string };
type Inventory = { token: string; clips: number; candidates: number; calls: number };
type Take = { id: string; version: string; score: number; issue: string; excluded: boolean; evidence: string };
type Shot = { role?: string; id: string; node: string; label: string; retake: boolean; duplicate: boolean; selected: string; versions: Take[] };
type Comparison = { report: Shot[]; plans: Plan[]; identical: boolean; model: string };
type Preview = Request & { job: string; video: string };
type Notes = { model: string; findings: { id: string; action: "keep" | "trim" | "retake"; label: string; reason: string }[]; repair?: Plan };
type Job = { id: string; progress: number; stale?: boolean; status: string; video?: string };
type Props = {
  request: Request; context?: EditorContext; disabled: boolean;
  openCopy: (project: string, auto: boolean, mix: string, ready?: boolean) => void;
  onBusy: (busy: boolean) => void;
};
const titles = ["A · 留白", "B · 紧凑"];
const decisions = { keep: "保留", trim: "调整剪点", retake: "补拍" };

export function FilmLab({ request, context, disabled, openCopy, onBusy }: Props) {
  const [inventory, setInventory] = useState<Inventory>();
  const [model, setModel] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [comparison, setComparison] = useState<Comparison>();
  const [previews, setPreviews] = useState<Record<number, Preview>>({});
  const [copies, setCopies] = useState<Record<number, string>>({});
  const [notes, setNotes] = useState<Record<number, Notes>>({});
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const live = useRef(true);
  const working = useRef(false);
  const active = useRef<object | undefined>(undefined);
  const [rendering, setRendering] = useState(false);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  const locked = disabled || !!status;
  const workflow = context?.workflow;
  const calls = Math.ceil((comparison?.report.length ?? 0) / 8);

  async function run(label: string, work: () => Promise<void>) {
    if (disabled || working.current) return;
    working.current = true;
    setError(""); setStatus(label); onBusy(true);
    try {
      await work();
    } catch (e) {
      if (live.current) setError(e instanceof Error ? e.message : "处理失败，请刷新时间线。");
    } finally {
      working.current = false; active.current = undefined;
      if (live.current) { setRendering(false); setStatus(""); onBusy(false); }
    }
  }
  function clear() {
    setComparison(undefined); setCopies({}); setPreviews({}); setNotes({}); setError("");
  }
  async function scan() {
    clear(); setInventory(undefined);
    setInventory(await filmCommand<Inventory>({ ...request, action: "editor_inventory", workflow }));
  }
  async function select() {
    if (!inventory) return;
    clear();
    setComparison(await filmCommand<Comparison>({ ...request, action: "editor_select", inventory: inventory.token,
      model, workflow, script: context?.script, shots: context?.shots, confirmModelUse: !!model, maxCalls: inventory.calls }));
  }
  async function preview(plan: Plan, index: number) {
    const scope = request.scope;
    const project = copies[index] ?? (await filmCommand<{project: string}>({ ...request, action: "editor_copy", ticket: plan.ticket })).project;
    if (!live.current) return;
    setCopies(prev => ({ ...prev, [index]: project }));
    const { studio } = await filmCommand<{studio?: string}>({ scope, project, action: "reopen" });
    if (!studio) throw new Error("副本已保存，请连接 OpenFilm 桌面版。");
    const target = { scope, project, studio };
    const { rev, job, clips } = await filmCommand<{rev: string; job?: Job; clips: {id: string; label: string}[]}>({ ...target, action: "timeline" });
    if (!live.current) return;
    if (plan.items.some((c, i) => clips.find(row => row.id === "video-" + i)?.label !== c.label))
      throw new Error("副本镜头已变化，请重新选片。");
    const task = job && ["waiting", "running"].includes(job.status) ? job :
      await filmCommand<Job>({ ...target, rev, action: "preview" });
    const query = { ...target, rev, job: task.id };
    active.current = query; setRendering(true);
    while (live.current) {
      const result = await filmCommand<Job>({ ...query, action: "status" });
      if (result.stale) throw new Error("副本已更改，请重新分析。");
      if (result.status === "done" && result.video) {
        setPreviews(prev => ({ ...prev, [index]: { ...query, video: result.video! } }));
        return;
      }
      if (result.status === "cancelled") return;
      if (!["waiting", "running"].includes(result.status)) throw new Error("预览未通过验证，请检查导出队列。");
      setStatus(titles[index] + " · 渲染 " + Math.round(100 * result.progress) + "%");
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  }
  async function review(index: number) {
    const result = await filmCommand<Notes>({ ...previews[index], action: "editor_verdict", model: reviewer,
      maxCalls: calls, confirmModelUse: true });
    setNotes(prev => ({ ...prev, [index]: result }));
  }
  async function repair(index: number) {
    const { project } = await filmCommand<{project: string}>({ ...previews[index], action: "editor_copy", ticket: notes[index].repair?.ticket });
    if (live.current) openCopy(project, false, "soft");
  }
  function retake(shot: Shot | undefined, reason: string) {
    return shot?.node && context?.retake
      ? <button disabled={locked} onClick={() => context.retake?.(shot.node, reason)}>发给小导 · 补拍草稿</button>
      : <p>未匹配唯一画布节点，请手动指定补拍镜头。</p>;
  }
  return <details className="film-agent">
    <summary>智能选片与 A/B</summary>
    <div className="film-agent-body">
      <button disabled={locked} onClick={() => void run("核对画布和素材版本…", scan)}>{inventory ? "刷新候选" : "读取候选"}</button>
      {inventory && <>
        <label>{inventory.clips} 镜 · {inventory.candidates} 个候选
          <select aria-label="选片模型" value={model} disabled={locked} onChange={e => setModel(e.target.value)}>
            <option value="">本机抽帧 · 黑场、静止与重复</option>
            {context?.models.map(m => <option key={m.id} value={m.id} disabled={!m.configured}>{m.title}</option>)}
          </select>
        </label>
        {model && <p>将发送候选采样帧、剧本与分镜摘要，按模型服务商计费。</p>}
        <button className="primary" disabled={locked || (!!model && !context?.models.some(m => m.id === model && m.configured))}
          onClick={() => void run("逐镜比较素材…", select)}>{model ? "确认选片 · " + inventory.calls + " 次调用" : "本机选片"}</button>
      </>}
      {comparison && <>
        <strong>选片依据 · {comparison.model || "本机"}</strong>
        <div className="film-agent-list">{comparison.report.map(shot =>
          <details key={shot.id} open={shot.retake}>
            <summary>{shot.label}{shot.role && " · " + shot.role} · {shot.retake ? "建议补拍" : shot.duplicate ? "疑似重复" :
              shot.selected === shot.versions[0].id ? "保留当前" : "采用历史版本"}</summary>
            {shot.versions.map((v, i) => <p key={v.id}>
              {v.excluded ? "排除" : v.id === shot.selected ? "入选" : "备选"} · {i ? v.version : "当前"} · {v.score} 分 · {v.issue}<br/>{v.evidence}
            </p>)}
            {shot.retake && retake(shot, shot.versions.map(v => v.issue + "，" + v.evidence).join("；"))}
          </details>)}</div>
        {!comparison.plans.length && <p>有镜头缺少可用版本，请补拍或更换素材后重新选片。</p>}
        {comparison.identical && <p>两版转场相同、剪点差异不足 1/30 秒，合并预览。</p>}
        {Object.keys(previews).length > 0 && <label>独立审片 · 仅供返修
          <select aria-label="独立审片模型" value={reviewer} disabled={locked} onChange={e => setReviewer(e.target.value)}>
            <option value="">选择审片模型</option>
            {context?.reviewers?.map(m => <option key={m.id} disabled={!m.configured} value={m.id}>{m.title}</option>)}
          </select>
          {reviewer && <span>发送预览采样帧，按模型服务商计费。</span>}
        </label>}
        {comparison.plans.slice(0, comparison.identical ? 1 : 2).map((plan, i) => {
          const draft = previews[i], result = notes[i];
          return <div className="film-agent-body" key={i}>
            <header><strong>{titles[i]} · {plan.after} 秒</strong>
              {draft ? <button disabled={locked} onClick={() => openCopy(draft.project, false, "soft", true)}>打开副本</button>
              : <button disabled={locked} onClick={() => void run("准备预览…", () => preview(plan, i))}>
                {copies[i] ? "重试预览" : "另存并预览"}</button>}
            </header>
            <details><summary>剪点 · {plan.deep?.hits ?? 0} 处卡点</summary>
              {plan.items.map(c => <p key={c.id}>{c.label} · 首尾减 {c.head} / {c.tail} 秒 · {c.reason}</p>)}
              {plan.warnings.map(w => <p key={w}>{w}</p>)}
            </details>
            {draft && <>
              <video controls playsInline src={draft.video} preload="metadata" aria-label={titles[i]}/>
              {reviewer && <button disabled={locked || !context?.reviewers?.some(m => m.configured && m.id === reviewer)}
                onClick={() => void run("独立审片中…", () => review(i))}>确认审片 · {calls} 次调用</button>}
            </>}
            {result && <>
              <strong>审片员 · {result.model}</strong>
              {result.findings.map(f => <div key={f.id}>
                <p>{f.label} · {decisions[f.action]}　{f.reason}</p>
                {f.action === "retake" && retake(comparison.report[Number(f.id.slice(6))], f.reason)}
              </div>)}
              {result.repair ? <>
                {result.repair.items.filter(c => c.head || c.tail).map(c =>
                  <p key={c.id}>{c.label} · 首尾减 {c.head} / {c.tail} 秒</p>)}
                <button disabled={locked} onClick={() => void run("生成返修副本…", () => repair(i))}>
                  另存返修副本并预览 · {result.repair.after} 秒</button>
              </> : result.findings.some(f => f.action === "trim") && <p>存在补拍意见或剪点受保护，请人工复核。</p>}
            </>}
          </div>;
        })}
      </>}
      {status && <p role="status">{status}</p>}
      {rendering && <button onClick={() => active.current && void filmCommand({ ...active.current, action: "cancel" })
        .catch(() => setError("取消请求未完成，请核对任务状态。"))}>取消预览</button>}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
