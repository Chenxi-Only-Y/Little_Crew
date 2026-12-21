import { useState } from "react";
import { ArrowRight, ChevronLeft, Plus } from "lucide-react";
import "./crewPanel.css";

type Participant = { id: string; role: string; title: string; name: string; independent: boolean };
type Entry = { from: string; source: string; type: string; message: string; at: number; model?: string; runId?: string };
export type CrewThread = {
  id: string; fromNode: string; toNode: string; status: string; revision: number; turns: number;
  trigger?: string; suggestion?: { nodeId: string; instruction: string };
  messages: Entry[]; updated: number; discussionId?: string;
};
export type CrewState = {
  participants: Participant[]; threads: CrewThread[]; planVersion: string;
  shared: { episode: string; thread: string; note: string }[];
};
export type CrewLine = Pick<CrewThread, "id" | "fromNode" | "toNode" | "status">;
export const crewActive = (t: CrewLine) => !["stopped", "resolved", "stale"].includes(t.status);
export const crewLabels: Record<string, string> = {
  stale: "产物已更新", open: "待讨论", discussing: "讨论中", escalated: "待协调", rework: "建议返工",
  agreed: "意见一致", resolved: "已归档", paused: "已暂停", stopped: "已结束",
};

export function CrewPanel({ crew, selectedId, modelId, series, onChange, onDraft, onOpenNode, onClose }: {
  crew: CrewState; selectedId?: string | null; modelId: string; series: boolean;
  onChange: (action: Record<string, unknown>) => Promise<CrewState>;
  onDraft: (thread: CrewThread) => void; onOpenNode: (id: string) => void; onClose: () => void;
}) {
  const { participants, threads, shared } = crew;
  const [current, setCurrent] = useState(threads.length ? "" : "new");
  const [source, setSource] = useState(selectedId ?? "");
  const [target, setTarget] = useState("");
  const [draft, setDraft] = useState("");
  const [share, setShare] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [pay, setPay] = useState("");
  const node = (id: string) => participants.find(p => p.id === id);
  const name = (id: string) => node(id)?.title ?? id;
  const t = threads.find(item => item.id === current);
  const a = node(t?.fromNode ?? source) ?? participants[0];
  const others = participants.filter(p => p.role !== a?.role);
  const b = others.find(p => p.id === (t?.toNode ?? target)) ?? others[0];
  const running = t?.status === "discussing";
  const locked = a?.independent || b?.independent;
  const feeKey = [current, t?.revision, modelId].join("/");
  function select(id: string) {
    setCurrent(id); setPay(""); setError(""); setDraft(""); setShare(false);
  }
  async function act(op: string) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      const next = await onChange({ op, ...(t ? { threadId: t.id, revision: t.revision, discussionId: t.discussionId } : { fromNode: a.id, toNode: b.id }),
        ...(["ask", "comment", "resolve"].includes(op) ? { message: draft.trim(), share: op === "resolve" && share } : {}),
        ...(op === "discuss" ? { modelId, confirmPaid: pay === feeKey } : {}) });
      const selected = t?.id ?? next.threads[0]?.id;
      if (selected) select(selected);
    } catch (e) {
      setError(e instanceof Error ? e.message : "协作状态更新失败");
    } finally { setBusy(false); }
  }
  const choose = (label: string, list: Participant[], id: string, update: (id: string) => void) =>
    <label>{label}<select aria-label={label} value={id} onChange={e => update(e.target.value)}>
      {list.map(p => <option key={p.id} value={p.id}>{p.title} · {p.name}{list.some(q => q.id !== p.id && q.title === p.title) ? " · " + p.id.slice(-6) : ""}</option>)}
    </select></label>;
  return <section className="crew-panel" aria-label="剧组动态">
    <header>
      <button type="button" disabled={busy} onClick={() => current ? select("") : onClose()}><ChevronLeft size={15} />{current ? "全部讨论" : "回到对话"}</button>
      <strong>剧组动态</strong>
      <button type="button" disabled={busy || current === "new"} onClick={() => { setSource(selectedId ?? ""); select("new"); }}><Plus size={14} />发起</button>
    </header>
    {current === "new" && (b ? <div className="crew-pick">
      {choose("问题节点", participants, a.id, setSource)}
      {choose("咨询对象", others, b.id, setTarget)}
    </div> : <p>在画布添加两个不同职业的节点后，即可发起协作。</p>)}
    {!current && <>
      {!threads.length && <p>当前画布还没有讨论。选择两个职业发起问题，或等待节点运行反馈。</p>}
      {threads.map(item => <button type="button" key={item.id} className="crew-row" onClick={() => select(item.id)}>
        <span><strong>{name(item.fromNode)} → {name(item.toNode)}</strong><small>{crewLabels[item.status]}</small></span>
        <span>{item.trigger && item.status === "open" ? item.messages[0]?.message : item.messages.at(-1)?.message}</span>
      </button>)}
      {!!shared.length && <h4>同系列已共享</h4>}
      {shared.map(r => <p key={r.thread}>{r.episode} · {r.note}</p>)}
    </>}
    {t && <>
      <div className="crew-pair">
        <button type="button" onClick={() => onOpenNode(t.fromNode)}>{name(t.fromNode)}</button>
        <ArrowRight size={14} /><button type="button" onClick={() => onOpenNode(t.toNode)}>{name(t.toNode)}</button>
      </div>
      <div className="crew-progress" role="status">{crewLabels[t.status]} · {Math.ceil(t.turns / 2)} / 3 轮</div>
      <ol aria-live="polite">{t.messages.map((m, i) => <li key={i}>
        <div><b>{m.source === "runtime" ? "运行记录" : m.source === "user" ? "你" :
          m.source === "external" ? "外部 · " + m.from : participants.find(p => p.role === m.from)?.name + " · " + m.model}</b>
          <time title={m.runId}>{new Date(m.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time></div>
        {m.message}
      </li>)}</ol>
    </>}
    {((current === "new" && b) || (t && crewActive(t))) && <fieldset disabled={busy}>
      {t?.suggestion && !locked && ["agreed", "rework"].includes(t.status) && <div className="crew-suggestion">
        <strong>{name(t.suggestion.nodeId)} · 追加描述</strong>
        <p>{t.suggestion.instruction}</p>
        <button type="button" className="crew-main" disabled={!!draft.trim()} onClick={() => void act("propose")}>预览修改方案</button>
        <small>确认后只更新描述，不会自动重跑。</small>
      </div>}
      {locked && <p>独立审核仅引用原有记录，可补充意见或请小导协调。</p>}
      {!running && <textarea rows={2} maxLength={800} aria-label="协作内容" placeholder={t ? "补充信息，或写下归档结论" : "希望两位同事核对什么？"}
        value={draft} onChange={e => setDraft(e.target.value)} />}
      {t && !running && series && !!draft.trim() && <label><input type="checkbox" checked={share} onChange={e => setShare(e.target.checked)} /> 归档时把这条结论共享至同系列</label>}
      <div className="crew-actions">
        {!t ? <button className="crew-main" disabled={!draft.trim()} onClick={() => void act("ask")}>发起讨论</button> : <>
          {running ? <button className="crew-main" onClick={() => void act("pause")}>暂停</button> : <>
            {!!draft.trim() && <button className="crew-main" onClick={() => void act("comment")}>补充意见</button>}
            {!locked && t.turns < 6 && !draft.trim() && <button className="crew-main" onClick={() => setPay(feeKey)}>{t.turns ? "继续讨论" : "让两位讨论"}</button>}
            <button onClick={() => onDraft(t)}>{t.status === "rework" && !t.suggestion ? "拟局部返工方案" : "交给小导"}</button>
            <button onClick={() => void act("resolve")}>归档</button>
          </>}
          <button onClick={() => void act("stop")}>结束讨论</button>
        </>}
      </div>
      {t && pay === feeKey && !running && !draft.trim() && <div className="crew-fee" role="group" aria-label="确认讨论费用">
        {modelId ? <>
          <p>将向 {modelId} 发送两节点资料、剧本节选和讨论记录。最多再调用 {6 - t.turns} 次，每次最多 480 输出 tokens，费用以供应商计费为准。仅生成意见。</p>
          <button className="crew-main" onClick={() => void act("discuss")}>确认付费讨论</button>
        </> : <p>请先在下方选择小导模型。</p>}
        <button onClick={() => setPay("")}>取消</button>
      </div>}
    </fieldset>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
