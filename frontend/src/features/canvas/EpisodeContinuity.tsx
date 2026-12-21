import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Crosshair, FileText, X } from "lucide-react";
import { readJson } from "../../shared/api/client";
import type { EnginePlan } from "./enginePlan";
import { downstream, projectLog, type Receipt, type Report } from "./episodeLedger";
import "./episodeContinuity.css";

type Props = {
  plan?: EnginePlan; workflow?: string; code: string; results: Record<string,Receipt>;
  active: ReadonlySet<EnginePlan["edges"][number]>; running: ReadonlySet<string>;
  close: () => void; locate: (id:string) => void; inspect: (id:string) => void;
  blocked: (id:string) => boolean; rerun: (id:string) => void;
};
export function EpisodeContinuity({ plan, workflow, code, results, active, running, close, locate, inspect, blocked, rerun }: Props) {
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [chosen, setChosen] = useState("");
  const board = plan?.nodes.find(n => n.artifact === "shot.list" && !n.freeCreation);
  const receipt = board && results[board.id];
  const shots = (receipt?.value as { shots?: unknown[] } | undefined)?.shots;
  const ready = !!(board && receipt?.status === "ready" && !receipt.needsUpdate && !receipt.lastAttempt && !running.has(board.id) &&
    shots?.length && workflow);
  const query = useQuery({
    queryKey: ["episode-continuity", workflow, shots], enabled: ready, retry:false, staleTime: 30000, gcTime: 60000,
    queryFn: ({signal}) => readJson<Report>("/v1/episode-continuity", {method:"POST", signal,
      headers:{"Content-Type":"application/json","X-Little-Crew-Workspace":"1"},
      body:JSON.stringify({...JSON.parse(workflow!), shots})}),
  });
  const rows = board && plan && ready && query.data?.planHash === plan.hash ?
    projectLog(query.data,plan.nodes,results,active,running,board.id) : [];
  const count = rows.filter(r => r.issues.length).length;
  const observed = rows.filter(r => r.observations.length).length;
  const matches = rows.filter(r => (filter === "all" || (filter === "issues" ? !!r.issues.length :
    filter === "observed" ? !!r.observations.length : r.scene === filter)) &&
    [r.id, String(r.number), r.scene, r.place.location, ...r.cast, ...Object.values(r.props), ...r.story,
     r.opening, r.ending, ...r.facts.map(f => [f.name, f.label, f.start, f.end, f.design].join(" "))]
      .join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  const row = matches.find(r => r.id === chosen) ?? matches[0];
  const children = downstream(active, row?.targets.map(n => n.id) ?? []);
  const go = (number:number) => {
    const target = rows[number-1];
    if (target) { setSearch(""); setFilter("all"); setChosen(target.id); }
  };
  return <aside className="episode-log" aria-label="整集场记" onKeyDown={e => e.stopPropagation()}>
    <header><strong>整集场记</strong><span>{code}</span>
      {board && <button aria-label="定位镜头表" title="定位镜头表" onClick={() => locate(board.id)}><Crosshair size={16}/></button>}
      <button aria-label="关闭场记" onClick={close}><X size={18}/></button>
    </header>
    {!ready ? <p>{board ? "镜头表待更新，完成后可查看本集衔接。" : "本集还没有镜头表。"}</p>
      : query.isError ? <p role="alert">{query.error.message}</p> : !rows.length ? <p>正在核对本集镜头…</p> : <>
      <div className="log-meta">{rows.length} 镜 · {observed} 镜有观察记录 · {count} 镜待处理</div>
      <div className="log-search">
        <input aria-label="筛选场记" placeholder="找人物、道具、地点或镜号" value={search} onChange={e => setSearch(e.target.value)}/>
        <select aria-label="按场次或状态筛选" value={filter} onChange={e => setFilter(e.target.value)}>
          <option value="all">全片</option><option value="issues">待处理</option><option value="observed">有观察</option>
          {[...new Set(rows.map(r => r.scene))].map(scene => <option key={scene} value={scene}>{scene}</option>)}
        </select>
      </div>
      <div className="log-index" role="group" aria-label="镜头序列">{matches.map(r =>
        <button key={r.id} title={r.opening} aria-pressed={row?.id === r.id} data-alert={r.issues.length > 0}
          onClick={() => setChosen(r.id)}>{String(r.number).padStart(2,"0")}</button>)}</div>
      {!row ? <p>没有匹配的镜头</p> : <section key={row.id}>
        <h3>第 {row.number} 镜 · {row.scene} <small>{row.at}–{+(row.at+row.duration).toFixed(3)} 秒</small></h3>
        <p>{[row.place.location, row.place.version && "v"+row.place.version, row.place.time, row.place.weather,
          row.continuous ? "同场接续" : "新段落"].filter(Boolean).join(" · ")}</p>
        {row.change && <p>剧情变化 · {row.change}</p>}
        {row.issues.map((issue,i) => <div key={i} className="log-issue" data-block={issue.level === "block"}>
          <strong>{issue.level === "block" ? "已拦截" : "待核对"} · {issue.owner}</strong>
          <p>{issue.reason}</p>
          {issue.previous && <button onClick={() => go(issue.previous!)}>对照第 {issue.previous} 镜</button>}
          {issue.node && <button onClick={() => locate(issue.node!)}>定位产物</button>}
        </div>)}
        <h4>分镜计划</h4>
        {row.opening && <p>开场 · {row.opening}</p>}{row.ending && <p>收尾 · {row.ending}</p>}
        {!!row.camera.length && <p>机位 · {row.camera.join("，")}</p>}
        {row.contact && <p>接触 · {row.contact}</p>}
        {row.handsCleared && <p>收尾持物 · 明确空手</p>}
        {!!row.story.length && <p>剧情 · {row.story.join("，")}</p>}
        {!!(row.cast.length || Object.keys(row.props).length || row.facts.length) && <><h4>人物与物件</h4>
          <p>{[...row.cast, ...Object.values(row.props)].join(" · ")}</p>
          <dl>{row.facts.map((f,i) => <div key={i}><dt>{f.name} {f.label}</dt>
            <dd>{f.inherited && "沿用 · "}{f.design ?? [f.start, f.end !== f.start && f.end].filter(Boolean).join(" → ")}
              {f.origin && <button title={"第 "+f.origin+" 镜记录 · "+f.last} onClick={() => go(f.origin!)}>
                {f.last && f.last !== f.start ? f.last + " · " : ""}上次见于 {f.origin} 镜</button>}</dd>
          </div>)}</dl></>}
        <h4>画面观察</h4>
        {row.observations.length ? row.observations.map((o,i) => <p key={i}>{o.name} · {o.text}
          <button onClick={() => locate(o.node)}>{o.label || (o.end ? "视频末帧" : "首帧")} · {o.model || "视觉抽检"}</button></p>) :
          <p>暂无当前版本的可见证据</p>}
        <h4>本镜产物</h4>
        {row.targets.map(n => <div className="log-target" key={n.id}>
          <button onClick={() => locate(n.id)}>{n.title}</button>
          <span>{running.has(n.id) ? "运行中" : results[n.id]?.needsUpdate ? "待更新" : results[n.id]?.status === "ready" ? "已就绪" : "未就绪"}</span>
          {results[n.id]?.status === "ready" && <button onClick={() => inspect(n.id)}>查看</button>}
          <button disabled={blocked(n.id) || running.has(n.id) || row.issues.some(r => r.level === "block" && !r.node)}
            onClick={() => rerun(n.id)}>{n.pairedShot ? "核对合拍重跑" : "核对重跑"}</button>
        </div>)}
        {children.size > 0 && <details><summary>关联下游 · {children.size} <ChevronDown size={13}/></summary>
          {plan?.nodes.filter(n => children.has(n.id)).map(n => <button key={n.id} onClick={() => locate(n.id)}>{n.title}</button>)}
        </details>}
        {board && <button onClick={() => inspect(board.id)}><FileText size={15}/>打开镜头表</button>}
      </section>}
    </>}
  </aside>;
}
