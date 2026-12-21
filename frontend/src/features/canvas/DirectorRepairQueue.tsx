import { ListVideo, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useDirectorTask } from "./DirectorTaskCard";
import { repairOutcome, type RepairTicket } from "./mediaQuality";

type Queue = { items: RepairTicket[]; total: number; passed: number; manual: number; card?: string };
type Receipt = { id: string; type: string; state?: string; proposalId?: string; runId?: string; value?: unknown };

export function DirectorRepairQueue({ candidates, messages, disabled, prepare }: {
  candidates: RepairTicket[]; messages: Receipt[]; disabled: boolean;
  prepare: (ticket: RepairTicket) => Promise<string | undefined>;
}) {
  const [queue, setQueue] = useState<Queue>();
  const [notice, setNotice] = useState("");
  const preparing = useRef(false);
  const proposal = queue?.card && messages.find(m => m.id === queue.card && m.type === "proposal");
  const runId = queue?.card && messages.find(m => m.type === "task" && m.proposalId === queue.card)?.runId;
  const task = useDirectorTask(runId);
  const head = queue?.items[0];
  const current = head && candidates.find(item => item.nodeId === head.nodeId);
  const waitingForSync = !!(head && task.data && repairOutcome(head, task.data) === "retry"
    && (!current || current.revision === head.revision));
  const stop = (reason: string) => { setQueue(undefined); setNotice(reason); };

  useEffect(() => {
    if (!waitingForSync) return;
    const timer = window.setTimeout(() => stop("新版尚未同步，请核对节点后重新开始。"), 12000);
    return () => window.clearTimeout(timer);
  }, [waitingForSync, runId]);

  useEffect(() => {
    if (!queue || !head || disabled || preparing.current) return;
    if (!queue.card) {
      if (current?.revision !== head.revision || current.attempt !== head.attempt) {
        stop("待修首帧已变化，请重新检查队列。");
        return;
      }
      preparing.current = true;
      void prepare(head).then(card => {
        if (!card) stop("未能生成方案，请核对当前画布。");
        else setQueue(previous => previous === queue ? { ...queue, card } : previous);
      }).catch(() => stop("返工方案暂不可用。")).finally(() => { preparing.current = false; });
      return;
    }
    if (!proposal || (proposal.value as { stale?: boolean })?.stale || (proposal.state && proposal.state !== "applied")) {
      stop("队列已停止，未继续准备其他首帧。");
      return;
    }
    if (!runId) {
      if (proposal.state === "applied") stop("缺少运行回执，请到任务中心核对。");
      return;
    }
    if (task.isError) { stop("未能核对任务，请先查看原任务。"); return; }
    if (!task.data) return;
    const outcome = repairOutcome(head, task.data);
    if (outcome === "wait") return;
    if (outcome === "stop") { stop("缺少可比的复核结果，已停止队列。"); return; }
    if (outcome === "retry") {
      const revision = task.data.steps[0].repairRevision;
      if (!current || waitingForSync) return;
      if (current.revision !== revision || current.attempt !== head.attempt + 1) {
        stop("当前版本与复核回执不一致，请重新核对。");
        return;
      }
      setQueue({ ...queue, items: [current, ...queue.items.slice(1)], card: undefined });
      return;
    }
    const passed = queue.passed + Number(outcome === "pass");
    const manual = queue.manual + Number(outcome === "manual");
    if (queue.items.length > 1) setQueue({ ...queue, items: queue.items.slice(1), card: undefined, passed, manual });
    else stop(`复核结束 · ${passed} 镜通过${manual ? " · " + manual + " 镜需人工调整" : ""}`);
  }, [queue, head, disabled, current, waitingForSync, prepare, proposal, runId, task.data, task.isError]);

  if (!head && !candidates.length && !notice) return null;
  const label = "开始首帧返工队列";
  return <div className="director-repair-queue">
    <div role="status">{queue && head ? <>
      <strong>{queue.total - queue.items.length + 1} / {queue.total}　{head.title}</strong>
      <small>第 {head.attempt + 1} 次 · {head.count} 条意见 · {runId ? "等待复核" : queue.card ? "等待确认" : "准备方案"}</small>
    </> : <>
      <strong>{notice || `${candidates.length} 镜可返工`}</strong>
      {candidates.length > 0 && <small>首帧按镜合并意见，逐镜确认费用</small>}
    </>}</div>
    {queue ? <button type="button" title="停止后续提案，保留当前卡片和已提交任务" onClick={() => stop("已停止后续提案，当前卡片和任务保留。")}>
      停止队列</button> : candidates.length ? <button type="button" className="director-queue-start" aria-label={label}
        title={label} disabled={disabled} onClick={() => {
          setNotice(""); setQueue({ items: candidates, total: candidates.length, passed: 0, manual: 0 });
        }}><ListVideo size={18} aria-hidden="true" /></button> :
      <button type="button" aria-label="关闭返工提示" onClick={() => setNotice("")}><X size={16} /></button>}
  </div>;
}
