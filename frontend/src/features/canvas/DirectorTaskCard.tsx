import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { readJson } from "../../shared/api/client";

type Diagnosis = {
  kind: string; runId: string; headline: string;
  failedSteps?: Array<{ nodeId: string; title: string; artifact: string; error: string }>;
  reviewFindings?: Array<{ nodeId: string; title: string; verdict: string; findings: string[]; unchecked: string[] }>;
  quickRerunNodeId?: string | null;
  suggestedPrompt: string;
};
type Task = {
  state: string; stage?: string; error?: string; seconds?: number; planHash: string; followup: string;
  steps: Array<{ id: string; title: string; status: string; error?: string; cacheHit?: boolean; verdict?: string;
    seconds?: number; costCny?: number | null; evidence?: { provider?: string; model?: string } }>;
  trace: Array<{ at: number; stage: string; nodeStatus?: string }>;
  diagnosis?: Diagnosis;
};

const live = new Set(["pending", "running", "pause-requested", "paused", "stop-requested"]);
const states: Record<string, string> = {
  pending: "等待执行", waiting: "待执行", running: "运行中", verified: "已验证",
  "pause-requested": "等待当前节点结束", paused: "已暂停", "stop-requested": "正在停止派发", stopped: "已停止",
  "needs-confirmation": "新计划待确认", unverified: "待核验", failed: "失败", blocked: "等待上游",
};
const verdicts: Record<string, string> = { pass: "通过", reject: "退回", revise: "需修改", unverified: "待人工核验" };

export function DirectorTaskCard({ runId, onOpen, send, onState }: {
  runId: string; onOpen: (id: string) => void; send: (text: string) => void; onState?: (status: { runId: string; state: string }) => void;
}) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["director-task", runId],
    queryFn: ({ signal }) => readJson<Task>("/v1/director/tasks/" + encodeURIComponent(runId), { signal }),
    refetchInterval: query => live.has(query.state.data?.state ?? "") ? 1800 : false,
    retry: 1,
  });
  const task = query.data;
  const state = task?.state ?? (query.isError ? "failed" : "pending");
  useEffect(() => { onState?.({ runId, state }); }, [onState, runId, state]);
  const streaming = !!task && live.has(task.state);
  useEffect(() => {
    if (!streaming) return;
    const events = new EventSource("/v1/runs/" + encodeURIComponent(runId) + "/events");
    events.onmessage = event => {
      void client.invalidateQueries({ queryKey: ["director-task", runId] }, { cancelRefetch: false });
      if (/^\{"state":/.test(event.data)) events.close();
    };
    return () => events.close();
  }, [client, runId, streaming]);
  if (!task) return <section className="director-response" aria-label="任务进度">
    <p role={query.isError ? "alert" : "status"}>{query.isError ? "任务状态暂时不可用" : "正在核对执行状态…"}</p>
    {query.isError && <button type="button" onClick={() => void query.refetch()}>重新检查</button>}
  </section>;
  const done = task.steps.filter(step => step.status === "verified").length;
  const failed = task.steps.find(step => step.status === "failed");
  const canContinue = task.state === "stopped" || task.state === "needs-confirmation" &&
    (task.followup === "运行全图" || task.followup.endsWith(" 下游"));
  return <section className="director-proposal director-task" aria-label="任务清单">
    <h3>任务清单 <small>{done}/{task.steps.length} 已验证</small></h3>
    <p role="status">{states[task.state] ?? task.state}{streaming && task.stage ? ` · ${task.stage}` : ""}</p>
    <ol>{task.steps.map(step => <li key={step.id}>
      <button type="button" onClick={() => onOpen(step.id)}>{step.title}</button><span>{states[step.status] ?? step.status}</span>
      {(step.error || step.evidence || step.cacheHit || step.verdict) && <small>
        {[step.error, step.evidence?.provider, step.evidence?.model, step.cacheHit && "缓存命中",
          step.verdict && (verdicts[step.verdict.toLowerCase()] ?? step.verdict),
          step.costCny == null ? undefined : `¥${step.costCny}`].filter(Boolean).join(" · ")}
      </small>}
    </li>)}</ol>
    {task.error && <p className="director-error">{task.error}</p>}
    {!streaming && task.diagnosis && <div className="director-diagnosis">
      <strong>{task.diagnosis.headline}</strong>
      {(task.diagnosis.reviewFindings ?? []).flatMap(item => item.findings).slice(0, 3).map((item, idx) =>
        <p key={idx}>{item}</p>)}
    </div>}
    <details><summary>执行轨迹 · {task.planHash.slice(0, 8)}</summary>
      <div className="director-estimate">{task.seconds == null ? "执行中" : `耗时 ${task.seconds} 秒`}</div>
      <ul>{task.trace.map((event, index) => <li key={index}>{new Date(event.at * 1000).toLocaleTimeString()} · {event.stage}
        {event.nodeStatus && ` · ${states[event.nodeStatus] ?? event.nodeStatus}`}</li>)}</ul>
    </details>
    {(streaming || failed || canContinue || (!streaming && task.diagnosis)) && <footer>
      {streaming && task.state !== "stop-requested" && <>
        <button type="button" onClick={() => send(task.state.startsWith("pause") ? "继续" : "暂停")}>
          {task.state.startsWith("pause") ? "继续" : "暂停"}
        </button>
        <button type="button" onClick={() => send("停止")}>停止</button>
      </>}
      {failed && !streaming && <button type="button" onClick={() => send(`重跑 ${failed.id}`)}>预览重跑</button>}
      {!streaming && task.diagnosis && <button type="button" className="director-confirm"
        onClick={() => send(task.diagnosis!.suggestedPrompt)}>小导深度诊断并出返修方案</button>}
      {canContinue && <button type="button" onClick={() => send(task.followup)}>检查并继续</button>}
    </footer>}
  </section>;
}
