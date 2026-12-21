import { useEffect, useState } from "react";
import { Modal } from "../../shared/ui/primitives";
import { storyRequest } from "./storyBook";
import "./documentStudy.css";

export type Library = {revision:string; documents:Array<{id:string; name:string; label:string;
  scope:string; length:number; revision:number; headings?:number; highlightCount?:number}>};
export type Point={documentId:string; title:string; category:string; label:string; line:number; quote:string};
export type SourceRef={documentId:string; line:number};
type Source=SourceRef & {title:string; excerpt:string};
type Study={
  summary:{segments:number;topics:{label:string;count:number}[];missing:number;duplicates:number;conflicts:number};
  conflicts:Array<{id:string;subject:string;field:string;chosen:string;
    alternatives:{id:string;value:string;source:Source}[]}>;
  missing:{reason:string;source:Source}[];
  duplicates:Source[][];
  handoffs:Record<string,Array<SourceRef & {source:string;location:string;fact:string}>>;
};
const names:Record<string,string>={
  "script.draft":"编剧 · 草稿","script.final":"编剧 · 终稿","script.planning":"文学策划",
  "episode.plan":"导演","art.bible":"美术指导","scene.library":"场景设计","shot.list":"分镜师",
  "character.sheet":"角色设计","character.anchor_set":"角色参考图","scene.image":"场景参考图",
  "shot.image":"首帧设计","shot.video":"摄影 · 镜头视频","previs.layouts":"白模预演",
  "lighting.plan":"灯光师","prop.image":"道具设计","shot.voice":"对白剪辑","shot.music":"作曲",
  "review.verdict":"审片","continuity.report":"场记","post.plan":"后期统筹","script.critique":"剧本顾问",
  "review.precompose":"合成检查","compliance.report":"合规","cover.image":"封面设计",
};
export function DocumentStudy({seriesKey,library,board,episode,season,script,onChange,open}:{
  seriesKey:string;library:Library;board:string;episode:string;season:string;script:string;
  onChange:(library:Library)=>void;open:(item:SourceRef)=>void;
}) {
  const [data,setData]=useState<Study>();
  const [error,setError]=useState("");
  const [saving,setSaving]=useState(false);
  const [role,setRole]=useState("shot.list");
  const revision=library.revision;
  useEffect(()=>{
    const controller=new AbortController();
    setData(undefined);
    setError("");
    void storyRequest<Study>(seriesKey,"study",{revision,boardId:board,episodeId:episode,seasonId:season,script},
      controller.signal).then(value=>{
        if (controller.signal.aborted) return;
        setData(value);
        setRole(prev=>value.handoffs[prev]?prev:Object.keys(value.handoffs)[0]??"");
      }).catch(e=>{if(!controller.signal.aborted) setError(e.message);});
    return ()=>controller.abort();
  },[seriesKey,revision,board,episode,season,script]);

  async function choose(issue:string,choice:string){
    if (saving) return;
    setSaving(true);
    try {
      const result=await storyRequest<Library>(seriesKey,"study-resolve",{
        revision,boardId:board,episodeId:episode,seasonId:season,issue,choice,confirmed:true,
      });
      onChange(result);
    } catch(e){setError(e instanceof Error?e.message:"请刷新资料。");}
    finally {setSaving(false);}
  }
  const source=(ref:Source)=><button className="study-source" type="button" onClick={()=>open(ref)}>{ref.title} · 第{ref.line}行</button>;
  const summary=data?.summary;
  return <div className="document-study">
    {error && <p role="alert">{error}</p>}
    {data && summary ? <>
      <div className="study-count"><strong>{episode} · 资料核对</strong><span>本机扫描 {summary.segments.toLocaleString()} 段</span></div>
      <p className="study-topics">{summary.topics.map(r=>r.label+" "+r.count).join("　") || "本集没有可用文本"}</p>
      {!!data.conflicts.length && <details open={summary.conflicts>0}>
        <summary>设定差异 · {summary.conflicts} 项待核对</summary>
        <p>选择后用于后续交接，未选内容暂不传递。原文件保持不变。</p>
        {data.conflicts.map(issue=><article key={issue.id}>
          <strong>{issue.subject} · {issue.field}</strong>
          {issue.alternatives.map(a=><div key={a.id} className="study-option">
            <div><div>{a.value}</div>{source(a.source)}</div>
            <button type="button" disabled={saving} aria-pressed={issue.chosen===a.id}
              onClick={()=>void choose(issue.id,issue.chosen===a.id?"":a.id)}>
              {issue.chosen===a.id?"撤回采用":"采用此项"}</button>
          </div>)}
        </article>)}
      </details>}
      {!!summary.missing && <details><summary>待补充 · {summary.missing}</summary>
        {data.missing.map((m,i)=><article key={i}>{m.reason} {source(m.source)}</article>)}</details>}
      {!!summary.duplicates && <details><summary>重复片段 · {summary.duplicates}</summary>
        {data.duplicates.map(([a,b],i)=><article key={i}>{a.excerpt}<div>{source(a)} {source(b)}</div></article>)}</details>}
      <details>
        <summary>岗位交接预览 · {Object.keys(data.handoffs).length} 类产物</summary>
        {role ? <>
          <select aria-label="查看岗位资料" value={role} onChange={event=>setRole(event.target.value)}>
            {Object.keys(data.handoffs).map(id=><option value={id} key={id}>{names[id]??id}</option>)}
          </select>
          {data.handoffs[role]?.map((row,i)=><article key={i}>
            <div>{row.fact}</div>
            <button className="study-source" type="button" onClick={()=>open(row)}>{row.source} · {row.location}</button>
          </article>)}
        </>:<p>没有匹配本集的岗位资料。请核对文档类别和生效集。</p>}
      </details>
    </>:!error && <p>正在核对本集资料…</p>}
  </div>;
}

export function DocumentOriginal({seriesKey,revision,board,season,source,close}:{
  seriesKey:string;revision:string;board:string;season:string;source:SourceRef;close:()=>void;
}) {
  const [doc,setDoc]=useState<{title:string;lines:string[]}>();
  const [error,setError]=useState("");
  const [line,go]=useState(source.line);
  useEffect(()=>{
    const controller=new AbortController();
    void storyRequest<{title:string;lines:string[]}>(seriesKey,"study-source",{
      revision,boardId:board,seasonId:season,id:source.documentId,line:source.line,
    },controller.signal).then(setDoc).catch(e=>{if(!controller.signal.aborted) setError(e.message);});
    return ()=>controller.abort();
  },[source,seriesKey,revision,board,season]);
  const start=Math.max(0,line-4);
  return <Modal open title={doc?.title??"资料原文"} onOpenChange={value=>{if(!value)close();}}>
    <div className="study-reading">
      {error && <p role="alert">{error}</p>}
      {doc && <>
        <div className="study-count"><button type="button" disabled={line<=1} onClick={()=>go(Math.max(1,line-12))}>上一段</button>
          <span>第 {line} 行 / 共 {doc.lines.length} 行</span>
          <button type="button" disabled={start+18>=doc.lines.length} onClick={()=>go(line+12)}>下一段</button></div>
        <div className="study-lines" key={line}>
          {doc.lines.slice(start,start+18).map((s,i)=><p key={start+i} data-active={start+i+1===source.line}>
            <small>{start+i+1}</small><span>{s}</span></p>)}
        </div></>}
    </div>
  </Modal>;
}
