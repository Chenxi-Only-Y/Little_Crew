import { useEffect, useRef, useState } from "react";
import { jianyingCommand } from "../../shared/api/externalEditors";
import { Dock, message, type DockProps } from "./ExternalEditors";
import { buildTimeline, initialTimeline, type TimelineEdit, type TimelineSource } from "./TimelineEditor";

type Receipt = {
  status: "prepared" | "running" | "completed" | "attention" | "not_submitted" | "failed" | "unknown" | "exporting" | "preview";
  batch?: number; total?: number; completed?: number; refs?: number[];
  message: string; ticket: string; request: string; notes: string[]; seconds: number; count: number;
  projectId?: string; taskId?: string; video?: string; duration?: number; answer?: string; labels?: string[]; pollAfter?: number;
};

export default function JianyingDock(props: DockProps & {
  scope: string; saved?: TimelineEdit; sources: TimelineSource[]; blocked: boolean;
  brief?: string; editorTask?: string; onImport: (timeline: TimelineEdit) => Promise<void>;
}) {
  const { scope, editorTask } = props;
  const key = "lc:jy:" + JSON.stringify([scope, editorTask]);
  const [initial] = useState(() => JSON.stringify([props.saved, props.sources]));
  const changed = initial !== JSON.stringify([props.saved, props.sources]);
  const [receipt, setReceipt] = useState<Receipt>();
  const [brief, setBrief] = useState(props.brief ?? "");
  const [pace, setPace] = useState("normal");
  const [batchLimit, setBatchLimit] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [restored, setRestored] = useState(false);
  const [storageWarning, setStorageWarning] = useState("");
  const locked = busy || props.blocked;
  const canSubmit = useRef(false);
  canSubmit.current = !props.blocked && !changed;
  useEffect(() => {
    let ticket: string | null;
    try { ticket = localStorage.getItem(key); }
    catch { setStorageWarning("无法读取上次任务，请先在剪映核对草稿，避免重复提交。"); return; }
    if (!ticket) return;
    let alive = true;
    setBusy(true);
    jianyingCommand<Receipt>({ scope, editorTask, ticket, action: "read" }).then(data => {
      if (alive) { setReceipt(data); setRestored(true); }
    }).catch(e => { if (alive) setError(message(e)); }).finally(() => { if (alive) setBusy(false); });
    return () => { alive = false; };
  }, [key, scope, editorTask]);

  async function run(action: "prepare" | "resume" | "submit" | "progress" | "export" | "collect" | "import") {
    if (busy) return;
    setBusy(true); setError("");
    let sent = false;
    try {
      if (action === "import" && receipt?.video && receipt.duration) {
        await props.onImport(initialTimeline([{ source: receipt.video, kind: "video", seconds: receipt.duration, label: "剪映草稿" }], true));
        props.onClose();
        return;
      }
      const timeline = action === "prepare" || action === "submit" ? props.saved ?? await buildTimeline(props.sources) : undefined;
      if (timeline && !canSubmit.current) throw new Error("画布状态已变化，请重新打开剪辑面板。");
      const params = action === "prepare" ? { brief, pace, batchLimit, timeline }
        : { ticket: receipt?.ticket, batch: receipt?.batch, confirmed: ["submit","resume","export"].includes(action), request: receipt?.request, timeline };
      sent = true;
      const next = await jianyingCommand<Receipt>({ action, scope, editorTask, ...params });
      sent = false;
      setReceipt(next); setRestored(false);
      try { localStorage.setItem(key, next.ticket); setStorageWarning(""); }
      catch { setStorageWarning("无法保存恢复记录，请保留当前面板并记下任务号。"); }
    } catch (e) {
      setError(message(e));
      if (sent && receipt && (action === "submit" || action === "export")) {
        // Read the durable receipt. Never replay a potentially accepted operation.
        try {
          const saved = await jianyingCommand<Receipt>({ action: "read", scope, editorTask, ticket: receipt.ticket });
          setReceipt(saved);
        } catch {
          setReceipt({ ...receipt, status: "unknown", message: "未取得回执，请先在剪映核对原任务。" });
        }
      }
    } finally { setBusy(false); }
  }

  const media = receipt?.video && /^\/v1\/workflow-media\/[a-f0-9]{32}\.mp4$/.test(receipt.video) ? receipt.video : undefined;
  useEffect(() => {
    if (!receipt?.pollAfter || receipt.status !== "running" || busy || error) return;
    const timer = window.setTimeout(() => void run("progress"), receipt.pollAfter);
    return () => window.clearTimeout(timer);
  }, [receipt, busy, error]);
  return <Dock title="剪辑师 · 剪映专业版" onClose={props.onClose}>
    {!receipt ? <>
      <div><span>剪辑节奏</span><select value={pace} disabled={locked} onChange={e => setPace(e.target.value)}>
        <option value="preserve">保留节奏</option><option value="normal">自然</option><option value="brisk">紧凑</option>
      </select></div>
      <textarea className="jy-brief" aria-label="剪辑要求" rows={4} maxLength={500} value={brief} disabled={locked}
        placeholder="剪辑要求（选填）" onChange={e => setBrief(e.target.value)} />
      <div><span>每批最多</span><select aria-label="每批素材数" value={batchLimit} disabled={locked} onChange={e => setBatchLimit(Number(e.target.value))}>
        {[10, 8, 5, 3, 2, 1].map(n => <option key={n} value={n}>{n} 个素材</option>)}
      </select></div>
      <p>{props.saved ? "沿用已保存的时间线" : "按本集镜头顺序装配"} · 分批追加到同一草稿</p>
      <button className="primary" disabled={locked || changed} onClick={() => void run("prepare")}>本地分析剪点</button>
      <button disabled={locked} onClick={props.onInternal}>调整时间线</button>
    </> : <>
      {restored && <small>上次剪映任务</small>}
      {receipt.taskId && <small>任务号 · {receipt.taskId}</small>}
      <strong>{receipt.count} 个素材 · 计划 {receipt.seconds} 秒</strong>
      {!!receipt.total && receipt.total > 1 && <p>第 {receipt.batch} / {receipt.total} 批 · 已完成 {receipt.completed} 批</p>}
      <p role="status">{receipt.message}</p>
      {receipt.answer && <p>剪映助手 · {receipt.answer}</p>}
      <details open={receipt.status === "prepared"}><summary>剪辑方案与素材</summary>
        {receipt.labels?.map((label, i) => <p key={i}>{i + 1} · {label}{receipt.refs?.includes(i + 1) && " · 本批发送"}</p>)}
        <pre className="jy-plan">{receipt.request}</pre>
        {receipt.notes.map((note, i) => <p key={i}>{note}</p>)}
      </details>
      {receipt.status === "prepared" && <>
        <p>确认后将本次要求和所列本地素材交给剪映，剪映会使用必要的账号和设备信息，并消耗剪映积分。实际用量见剪映账单。</p>
        <button className="primary" disabled={locked || changed} onClick={() => void run("submit")}>
          {receipt.completed ? "确认使用积分并追加本批" : "确认使用积分并新建草稿"}</button>
      </>}
      {receipt.status === "not_submitted" && <button disabled={locked || changed} onClick={() => void run("resume")}>重新核对未提交批次</button>}
      {["running", "attention", "unknown"].includes(receipt.status) && receipt.taskId &&
        <button disabled={busy} onClick={() => void run("progress")}>查询原任务</button>}
      {["unknown", "attention"].includes(receipt.status) && !receipt.taskId && <p>未收到任务号，请在剪映核对草稿和积分记录，避免重复提交。</p>}
      {receipt.status === "completed" &&
        <button className="primary" disabled={locked} onClick={() => void run("export")}>确认从剪映导出预览 MP4</button>}
      {receipt.status === "exporting" && <button disabled={busy} onClick={() => void run("collect")}>取回本次导出</button>}
      {media && <><video controls src={media} />
        <button disabled={locked} onClick={() => void run("import")}>作为独立草稿放回画布</button></>}
      {(["prepared", "completed", "preview", "failed", "unknown", "not_submitted"].includes(receipt.status)
        || (receipt.status === "attention" && !receipt.taskId)) && <button disabled={busy}
        onClick={() => { setReceipt(undefined); setError(""); }}>{receipt.status === "prepared" ? "修改要求" : "返回剪辑设置"}</button>}
    </>}
    {changed && <p>画布素材已更新，请重新打开剪辑面板后再提交。</p>}
    {busy && <small role="status">处理中…</small>}
    {storageWarning && <p role="alert">{storageWarning}</p>}
    {error && <p role="alert">{error}</p>}
  </Dock>;
}
