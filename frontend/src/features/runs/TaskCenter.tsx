import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, ChevronLeft, ChevronRight, Download, ListVideo, Pause, Play, RefreshCw, Square, X } from "lucide-react";
import { readJson, type RunState } from "../../shared/api/client";
import { readProjects } from "../../app/workspace/projects";
import { runLabels } from "./useRuns";
import { onTaskReview, sendTaskIntent, type TaskRecovery } from "./taskIntent";
import "./taskCenter.css";
import { ProductionProgress, type Production } from "./ProductionProgress";

type Job = {
  nodeId: string; title: string; model: string; channel: string; phase: string; canResolveH3?: boolean;
  mediaKind?: "image"; taskId?: string; canRetrieve: boolean; media?: string; versionSaved?: boolean; retrieval?: RunState;
};
type Task = {
  production?: Production;
  runId: string; kind: string; state: RunState; title?: string; episodeId?: string;
  seriesKey?: string; boardId?: string; director: boolean; active: string[]; stage: string;
  ready: number; retrievedCount?: number; total?: number; createdAt: number; finishedAt: number; costCny?: number; error?: string;
  canControl: boolean; pauseRequested?: boolean; paused?: boolean; cancelRequested?: boolean;
  models: string[]; recovery?: TaskRecovery; failures: {nodeId: string; title: string; reason: string}[]; jobs: Job[]; versionSaved?: boolean;
};
type Page = { running: number; tasks: Task[]; nextOffset: number | null };
type Action = { id: string; op: "pause" | "resume" | "cancel" | "retrieve" | "resolve-h3"; nodeId?: string };
const phases: Record<string, string> = {
  cancelled: "已撤出队列", queued: "已排队", rendering: "出图中", waiting: "等待模型", preparing: "准备素材", unverified: "提交待核对", polling: "查询中",
  downloading: "下载中", processing: "转码中", ready: "已保存", rejected: "供应商未完成",
};
const kinds: Record<string, string> = { episode: "整集制作", "engine-workflow": "画布任务", "media-retrieval": "取回原产物" };
const filters = ["全部", "进行中", "异常记录"];
const limit = 20;
const live = (t: Task) => t.state === "running" || t.state === "pending";
function status(t: Task) {
  if (!live(t)) return t.production?.replan && t.state === "succeeded" ? "待确认新计划" : runLabels[t.state];
  return t.cancelRequested ? "停止中" : t.paused ? "已暂停" : t.pauseRequested ? "暂停中" : runLabels[t.state];
}

function duration(task: Task) {
  const seconds = Math.max(0, Math.round((task.finishedAt || Date.now() / 1000) - task.createdAt));
  if (!task.finishedAt && !live(task)) return "";
  return seconds < 60 ? seconds + " 秒" : Math.floor(seconds / 60) + " 分 " + seconds % 60 + " 秒";
}

function Tasks({ navigate, close, focus }: { focus: string; navigate: (url: string) => void; close: () => void }) {
  const client = useQueryClient();
  const [group, setGroup] = useState(focus ? 3 : 0);
  const original = group === 3 ? focus : "";
  const [offset, setOffset] = useState(0);
  const [stopping, setStopping] = useState("");
  const tasks = useQuery({
    queryKey: ["task-center", group, offset, original],
    queryFn: ({ signal }) => readJson<Page>(original ? "/v1/tasks/" + original : `/v1/tasks?limit=${limit}&offset=${offset}&group=${group}`, { signal }),
    retry: false, refetchInterval: query => query.state.data?.running ? 1800 : 9000,
  });
  // A completed retrieval changes the original director card without reopening its event stream.
  const recoveredIds = tasks.data?.tasks.filter(t => t.retrievedCount || t.kind === "media-retrieval" && t.state === "succeeded")
    .map(t => t.runId).join(",");
  useEffect(() => {
    if (recoveredIds) void client.invalidateQueries({ queryKey: ["director-task"] });
  }, [client, recoveredIds]);
  const action = useMutation({
    mutationFn: ({ id, op, nodeId }: Action) => readJson<{runId?: string}>(
      `/v1/tasks/${encodeURIComponent(id)}/${op}`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" },
        body: JSON.stringify(op === "resolve-h3" ? { nodeId, confirmedUnaccepted: true } : nodeId ? { nodeId } : {}),
      }),
    onSuccess: (_, command) => {
      setStopping("");
      if (command.op === "retrieve") { setOffset(0); setGroup(0); }
    },
    onSettled: (_, __, command) => {
      void client.invalidateQueries({ queryKey: ["task-center"] });
      void client.invalidateQueries({ queryKey: ["engine-run", command.id] });
      void client.invalidateQueries({ queryKey: ["run", command.id] });
    },
  });
  const projects = readProjects();
  return <>
    <header>
      <Dialog.Title>任务中心</Dialog.Title>
      <button aria-label="刷新任务" onClick={() => void tasks.refetch()}><RefreshCw size={16} /></button>
      <Dialog.Close aria-label="关闭任务中心"><X size={19} /></Dialog.Close>
    </header>
    <div className="tc-tabs">
      {(focus ? [...filters, "原任务"] : filters).map((filter, i) => <button key={filter} aria-pressed={group === i}
        onClick={() => { setGroup(i); setOffset(0); setStopping(""); }}>
        {filter}{i === 1 && tasks.data ? " " + tasks.data.running : ""}
      </button>)}
    </div>
    {action.error && <p role="alert">{action.error.message}</p>}
    {tasks.error && <p role="alert">{tasks.error.message}</p>}
    <div className="tc-scroll">
      {tasks.isPending && <p role="status">正在读取任务…</p>}
      {tasks.data?.tasks.length === 0 && <p className="tc-empty">{offset ? "本页暂无任务" : ["暂无任务", "没有正在运行的任务", "暂无异常记录", "未找到原任务"][group]}</p>}
      {tasks.data?.tasks.map(task => {
        const project = projects.find(p => p.id === task.seriesKey);
        const episode = task.boardId ? project?.episodes.find(e => e.id === task.boardId)
          : project?.episodes.find(e => e.code === task.episodeId);
        const failure = task.failures[0];
        const id = task.runId;
        const busy = action.isPending;
        function jump(nodeId?: string, versions = false, recovery?: TaskRecovery) {
          if (!project || !episode) return;
          close();
          navigate("/workspace?" + new URLSearchParams({ project: project.id, episode: episode.id }));
          sendTaskIntent({ project: project.id, episode: episode.code, nodeId, versions, recovery: recovery && { ...recovery, runId: id } });
        }
        return <article key={id} data-state={task.state}>
          <div className="tc-title">
            <strong>{task.kind === "media-retrieval" ? "取回 · " : ""}{task.title || kinds[task.kind] || task.kind}</strong>
            <span>{status(task)}</span>
          </div>
          <div className="tc-meta">{[project?.title, task.episodeId, task.director && "小导",
            new Date(task.createdAt * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }),
            duration(task), task.total && `${task.ready}/${task.total} 就绪`,
            task.retrievedCount && `已取回 ${task.retrievedCount} 项`,
            !task.production && task.costCny != null && "¥" + task.costCny].filter(Boolean).join(" · ")}</div>
          {live(task) && <p role="status">{task.active.join("、") || task.stage}</p>}
          {task.production && <ProductionProgress data={task.production} locate={episode ? key => jump(key) : undefined} />}
          {task.error && <p className="tc-error">{task.error}</p>}
          {task.jobs.map(job => {
            const image = job.mediaKind === "image";
            const available = job.media && (image ? /^\/v1\/workflow-media\/[a-f0-9]{32}\.png$/
              : /^\/v1\/workflow-media\/[\w.-]+\.mp4$/).test(job.media);
            const phase = available ? "已保存" : !live(task) && job.phase === "downloading" ? "下载未完成"
              : !live(task) && ["queued", "rendering", "polling"].includes(job.phase) ? "等待核对"
              : !live(task) && job.phase === "processing" ? (image ? "图片处理未完成" : "转码未完成")
              : !live(task) && ["waiting", "preparing"].includes(job.phase) ? "未提交"
              : image && job.phase === "waiting" ? "等待本机空闲"
              : image && job.phase === "processing" ? "保存图片中" : phases[job.phase];
            return <div className="tc-job" key={job.nodeId}>
              <div>{job.title} · {job.channel} · {job.model}</div>
              <span>{phase}{job.taskId && " · " + job.taskId}</span>
              {image && live(task) && job.taskId && <p>暂停会保留任务编号，ComfyUI 中已提交的任务仍可能继续。</p>}
              {job.retrieval && ["running", "pending"].includes(job.retrieval) && <p role="status">正在取回原产物…</p>}
              {job.phase === "unverified" && !live(task) && <p>未收到任务编号，请先核对渠道记录，避免重复计费。</p>}
              {job.canResolveH3 && <button disabled={busy} onClick={() => {
                if (window.confirm("已核对本机 H3 未接单？解除标记后可以手动重试，本次不会重新提交。"))
                  action.mutate({ id, op: "resolve-h3", nodeId: job.nodeId });
              }}>确认本机未接单</button>}
              {job.canRetrieve && <button disabled={busy} onClick={() => action.mutate({ id, op: "retrieve", nodeId: job.nodeId })}>
                <Download size={14} />{image ? "取回原图" : "取回原视频"}</button>}
              {available && image && <a href={job.media} target="_blank" rel="noreferrer"><img className="tc-preview" src={job.media} loading="lazy" alt="查看原图" /></a>}
              {available && <div className="tc-actions"><a download href={job.media}><Download size={14} />{image ? "下载图片" : "下载视频"}</a>
                {episode && (task.versionSaved || job.versionSaved) &&
                  <button onClick={() => jump(job.nodeId, true)}>查看节点版本</button>}</div>}
              {task.kind === "media-retrieval" && available && !task.versionSaved && !live(task) && <p>已取回，未写入节点版本。</p>}
            </div>;
          })}
          {task.canControl && stopping === id && <div className="tc-stop">
            <p>停止本地任务？已提交的云端任务可能继续计费。</p>
            <button onClick={() => setStopping("")}>返回</button>
            <button disabled={busy} onClick={() => action.mutate({ id, op: "cancel" })}>确认停止</button>
          </div>}
          <div className="tc-actions">
            {task.canControl && !task.cancelRequested && stopping !== id && <>
              <button disabled={busy} onClick={() => action.mutate({ id, op: task.pauseRequested ? "resume" : "pause" })}>
                {task.pauseRequested ? <><Play size={14} />继续</> : <><Pause size={14} />暂停</>}</button>
              <button disabled={busy} onClick={() => setStopping(id)}><Square size={13} />停止</button>
            </>}
            {episode && task.recovery && <button onClick={() => jump(task.recovery?.scope.target, false, task.recovery)}>
              <RefreshCw size={14} />{task.retrievedCount ? "复用原产物并续跑…" : task.state === "failed" ? "重试计划…" : "续跑计划…"}</button>}
            {episode && <button onClick={() => jump(failure?.nodeId)}>{failure ? "定位失败节点" : "打开画布"}<ArrowUpRight size={14} /></button>}
          </div>
          <details><summary>运行编号 · {id}</summary>
            {task.models.length > 0 && <p>调用模型 · {task.models.join("、")}</p>}
            {task.failures.map(item => <p key={item.nodeId}>{item.title} · {item.reason}</p>)}
            {task.failures.length === 0 && <p>{task.stage || "暂无阶段记录"}</p>}
          </details>
        </article>;
      })}
    </div>
    {(offset > 0 || tasks.data?.nextOffset != null) && <footer>
      <button aria-label="上一页" disabled={!offset} onClick={() => setOffset(offset - limit)}><ChevronLeft size={16} /></button>
      {offset / limit + 1}
      <button aria-label="下一页" disabled={tasks.data?.nextOffset == null} onClick={() => setOffset(offset + limit)}><ChevronRight size={16} /></button>
    </footer>}
  </>;
}

export function TaskCenter({ navigate }: { navigate: (url: string) => void }) {
  const [open, setOpen] = useState(false);
  const [focus, setFocus] = useState("");
  useEffect(() => onTaskReview(id => { setFocus(id); setOpen(true); }), []);
  return <Dialog.Root open={open} onOpenChange={show => { setOpen(show); if (!show) setFocus(""); }}>
    <Dialog.Trigger type="button" className="app-nav-link tc-trigger" aria-label="任务中心" title="任务中心">
      <ListVideo size={18} />
    </Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="tc-backdrop" />
      <Dialog.Content className="tc-drawer" aria-describedby={undefined}>
        <Tasks key={focus} focus={focus} navigate={navigate} close={() => { setOpen(false); setFocus(""); }} />
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
