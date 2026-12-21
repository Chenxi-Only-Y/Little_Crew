import { useState } from "react";
import { ArrowRight, Plus, X } from "lucide-react";
import type { StoryBook, StoryEdge } from "./storyBook";

const modes = ["事实","知情","误信","观众已知","计划","废弃"];
const relations = ["事件","持物","结盟","地点","关系","秘密","伏笔","回收","状态","造型"];
const label = (edge:StoryEdge) => [edge.holder+edge.mode,edge.subject,edge.relation,edge.object].join(" · ");

export function StoryGraph({ book, active, select, change }:{
  book:StoryBook; active:string; select:(id:string)=>void; change:(graph:StoryEdge[])=>void;
}) {
  const [view,setView]=useState("all");
  const [editing,setEditing]=useState("");
  const graph=book.graph ?? [];
  const rank=(id:string)=>book.episodes.findIndex(e=>e.id===id);
  const episodes=book.episodes.map(e=><option key={e.id} value={e.id}>{e.season} · {e.code} {e.title}</option>);
  const actors=[...new Set(graph.map(e=>e.holder).filter(Boolean))];
  const inactive=new Set(graph.filter(e=>e.pending || ["计划","废弃"].includes(e.mode)).map(e=>e.id));
  for (let n=0; n<graph.length; n++) {
    const size=inactive.size;
    for (const e of graph) if (e.causes.some(c=>inactive.has(c))) inactive.add(e.id);
    if (inactive.size===size) break;
  }
  const rows=graph.filter(e=>view==="all" || (!inactive.has(e.id) && rank(e.start)<=rank(active)
    && (!e.end || rank(e.end)>=rank(active)) && (view==="episode" || (view==="audience" ?
      e.mode==="观众已知" : "actor:"+e.holder===view))));
  const edit=graph.find(e=>e.id===editing);
  const add=()=>{
    const id=crypto.randomUUID();
    change([...graph,{id,subject:"",object:"",relation:"事件",mode:"事实",holder:"",causes:[],start:active,end:""}]);
    setView("all");setEditing(id);
  };
  const update=(patch:Partial<StoryEdge>)=>change(graph.map(e=>e.id===editing?{...e,...patch}:e));
  function remove(edge:StoryEdge) {
    if (graph.some(e=>e.causes.includes(edge.id))) {
      if(window.confirm("有后续关系引用此项。将其标为废弃，并暂停传递相关结果？")) update({mode:"废弃",holder:""});
      return;
    }
    if (edge.object && !window.confirm("从图谱草稿中移除此项？保存后生效。")) return;
    change(graph.filter(e=>e.id!==editing));setEditing("");
  }
  return <div className="story-graph">
    <div className="story-row">
      <select aria-label="图谱分集" value={active} onChange={e=>{select(e.target.value);setEditing("");}}>{episodes}</select>
      <select aria-label="图谱视角" value={view} onChange={e=>{setView(e.target.value);setEditing("");}}>
        <option value="all">作者 · 全部关系</option><option value="episode">本集生效</option>
        <option value="audience">观众已知</option>
        {actors.map(a=><option key={a} value={"actor:"+a}>{a}的视角</option>)}
      </select>
      <button type="button" disabled={rank(active)<0} onClick={add}><Plus size={14}/> 添加关系</button>
    </div>
    {edit && view==="all" && <div className="story-edge-edit">
      <div className="story-row">
        <label>性质<select value={edit.mode} onChange={e=>update({mode:e.target.value,
          holder:["知情","误信"].includes(e.target.value)?edit.holder:""})}>
          {modes.map(m=><option key={m}>{m}</option>)}</select></label>
        {["知情","误信"].includes(edit.mode) && <label>谁持有这个认识
          <input maxLength={100} value={edit.holder} onChange={e=>update({holder:e.target.value})}/></label>}
        <label>关系<select value={edit.relation} onChange={e=>update({relation:e.target.value})}>
          {relations.map(m=><option key={m}>{m}</option>)}</select></label>
      </div>
      <label>主体<input placeholder="人物、物品或事件" maxLength={100} value={edit.subject}
        onChange={e=>update({subject:e.target.value})}/></label>
      <label>对象或内容<textarea rows={2} maxLength={500} value={edit.object}
        onChange={e=>update({object:e.target.value})}/></label>
      <div className="story-row">
        <label>生效集<select value={edit.start} onChange={e=>update({start:e.target.value})}>{episodes}</select></label>
        <label>截止集（含）<select value={edit.end} onChange={e=>update({end:e.target.value})}>
          <option value="">持续生效</option>{episodes}</select></label>
      </div>
      <select aria-label="添加前因" value="" disabled={edit.causes.length>=12} onChange={e=>update({causes:[...edit.causes,e.target.value]})}>
        <option value="">添加前因</option>
        {graph.filter(e=>e.id!==editing && !edit.causes.includes(e.id) && rank(e.start)<=rank(edit.start))
          .map(e=><option key={e.id} value={e.id}>{label(e).slice(0,65)}</option>)}
      </select>
      {edit.causes.map(c=><button type="button" key={c} onClick={()=>update({causes:edit.causes.filter(id=>id!==c)})}>
        {graph.find(e=>e.id===c)?.subject} <X size={12}/></button>)}
      <div className="story-row">
        <button type="button" onClick={()=>remove(edit)}>移除关系</button>
        {edit.pending && <button type="button" onClick={()=>update({pending:false})}>已核对原文</button>}
        <button type="button" onClick={()=>setEditing("")}>收起</button>
      </div>
    </div>}
    {!rows.length && <p>{graph.length?"此视角还没有生效的关系。":"添加人物、事件与前因，或在「作品」通读剧本后核对草案。"}</p>}
    {rows.map(e=><article key={e.id} className="story-event">
      <div className="story-row"><small>{book.episodes[rank(e.start)]?.season} · {book.episodes[rank(e.start)]?.code}　
        {e.holder}{e.mode}{e.pending?" · 原文待核对":inactive.has(e.id)?" · 不传递":""}</small>
        {view==="all" && <button type="button" onClick={()=>setEditing(e.id)}>编辑关系</button>}</div>
      <div className="story-link"><strong>{e.subject}</strong><span>{e.relation} <ArrowRight size={15}/></span><span>{e.object}</span></div>
      {rows.filter(parent=>e.causes.includes(parent.id)).map(p=><small key={p.id}>前因　{label(p)}</small>)}
    </article>)}
  </div>;
}
