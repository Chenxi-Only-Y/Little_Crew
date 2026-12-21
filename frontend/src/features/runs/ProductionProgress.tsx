import { useState } from "react";

const labels: Record<string, string> = {
  ready: "就绪", running: "执行中", waiting: "等上游", queued: "排队", blocked: "受阻", failed: "失败",
  recovered: "已取回", pending: "未执行", reconcile: "待核对", awaiting_confirmation: "待确认",
};
const price = (amount:number) => "¥" + amount.toLocaleString("zh-CN", {maximumFractionDigits:8});
const number = (n:number) => n.toLocaleString("zh-CN");
export type Production = {
  parallelism: number; reused: number; roots: string[]; counts: Record<string,number>; replan: boolean; fromRunId?: string;
  coverage: {artifact:string; total:number; ready:number; missing:number[]}[];
  costs: { confirmedCny:number; attempts:number; unknown:number; calls:number; input:number; output:number; cached:number; complete:boolean };
  episodeCosts?: { runs:number; confirmedCny:number; legacy:number; unknown:number; input:number; output:number };
  nodes: {nodeId:string; title:string; status:string; reused:boolean; causes:string[]; shots:number[];
    seconds?:number; costCny?:number|null; usage?:{input:number;output:number;reportedCny:number}}[];
};

export function ProductionProgress({ data, locate }: {data: Production; locate?: (key:string) => void}) {
  const [filter,setFilter] = useState("all");
  const {costs, counts} = data;
  const titles = new Map(data.nodes.map(row => [row.nodeId,row.title]));
  const focus = new Set(["failed","blocked","reconcile"]);
  const rows = data.nodes.filter(row => filter === "all" || (filter === "issues" ? focus.has(row.status) :
    filter === "reused" ? row.reused : row.status === filter));
  return <div className="tc-production">
    <div>{["running","queued","waiting","failed","blocked","reconcile","pending"].map(key =>
      counts[key] ? <span key={key}>{labels[key]} {counts[key]}</span> : null)}
      {!!data.reused && <span>复用 {data.reused}</span>}
      {data.nodes.length > 1 && <span>并发上限 {data.parallelism}</span>}
    </div>
    {data.coverage.map(c => <div className="tc-coverage" key={c.artifact}>
      <span>{c.artifact === "shot.image" ? "首帧" : "视频"}</span>
      <progress aria-label={c.artifact === "shot.image" ? "首帧进度" : "视频进度"} value={c.ready} max={c.total}/>
      <span>{c.ready}/{c.total} 镜</span>
    </div>)}
    <div className="tc-costs">
      <span>{costs.attempts > 1 ? "含续跑 " + costs.attempts + " 次" : "本次"} · {costs.unknown && !costs.confirmedCny ?
        "费用未齐" : (costs.unknown ? "已知 " : "") + price(costs.confirmedCny)}</span>
      {costs.unknown > 0 && <span>{costs.unknown} 项费用待核对</span>}
      {!costs.complete && <span>缺少部分历史记录</span>}
    </div>
    {costs.calls > 0 && <small>模型回执 {costs.calls} 次 · 输入 {number(costs.input)} / 输出 {number(costs.output)} tokens
      {costs.cached > 0 && " · 命中缓存 " + number(costs.cached)}</small>}
    {data.replan && <p>编排已更新，确认新计划后再继续。</p>}
    {counts.reconcile > 0 && <p>先核对原任务，取回产物前不重新派发。</p>}
    <details>
      <summary>执行明细 · {data.nodes.length} 个节点</summary>
      <div className="tc-detail-filters">{[["all","全部"],["issues","异常"],["running","执行中"],["reused","复用"]].map(([k,name]) =>
        <button key={k} aria-pressed={filter===k} onClick={() => setFilter(k)}>{name}</button>)}</div>
      {data.fromRunId && <small>上次运行 {data.fromRunId}</small>}
      {data.episodeCosts && <p>本集已记录 {data.episodeCosts.runs} 次画布运行 · 已知 {price(data.episodeCosts.confirmedCny)}
        {data.episodeCosts.unknown > 0 && ` · ${data.episodeCosts.unknown} 项待核对`}
        {" · "}{number(data.episodeCosts.input + data.episodeCosts.output)} tokens
        {data.episodeCosts.legacy > 0 && ` · 另有 ${data.episodeCosts.legacy} 次旧记录未计入`}</p>}
      <div className="tc-node-log">
        {!rows.length && <p>没有符合条件的节点</p>}
        {rows.map(row => <div key={row.nodeId}>
          <button disabled={!locate} onClick={() => locate?.(row.nodeId)}>{row.title}</button>
          <span>{row.reused ? "已复用" : labels[row.status] ?? row.status}</span>
          <small>{[row.seconds != null && row.seconds + " 秒",
            row.costCny != null ? price(row.costCny) : row.usage?.reportedCny ? "已知 " + price(row.usage.reportedCny) :
              row.costCny === null && "费用待核对",
            row.usage && number(row.usage.input + row.usage.output) + " tokens"].filter(Boolean).join(" · ")}</small>
          {row.causes.length > 0 && <small>{row.causes.includes(row.nodeId) ? "优先检查此处" :
            "受阻于 " + row.causes.map(k=>titles.get(k) || k).join("、")}</small>}
        </div>)}
      </div>
    </details>
  </div>;
}
