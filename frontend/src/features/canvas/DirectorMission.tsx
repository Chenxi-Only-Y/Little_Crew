import { useState } from "react";
import { Modal } from "../../shared/ui/primitives";
import { reviewOriginalTask } from "../runs/taskIntent";
import { directorPost, goalLabels, roleLabels, type Assignment, type DirectorGoal, type Feedback,
  type Evaluation } from "./directorMessages";
import "./directorMission.css";

export function AssignmentList({ plan, selected, open, nodeIds }:{
  plan:Assignment; selected?:Set<string>; open:(id:string)=>void; nodeIds:Set<string>;
}) {
  const steps=plan.steps.filter(s=>!selected || selected.has(s.nodeId));
  if (!steps.length) return null;
  return <details className="mission-plan"><summary>{plan.mode==="layout"?"计划分工":"执行分工"} · {steps.length} 个节点</summary>
    <ol>{steps.map(step=><li key={step.nodeId}>
      <span>{step.level}</span>
      <div>{nodeIds.has(step.nodeId)?<button type="button" onClick={()=>open(step.nodeId)}>{step.title}</button>:step.title}
        <small>{roleLabels[step.role]??step.role}</small>
        {!!step.inputCount && <p>接收 {step.inputs.map(i=>i.title).join("、")}
          {step.inputCount>step.inputs.length?" 等 "+step.inputCount+" 项":""}</p>}
      </div>
    </li>)}</ol>
  </details>;
}

const states:Record<string,string>={verified:"已核验",advisory:"可用 · 有建议",failed:"失败",missing:"文件缺失",
  review:"需复核",blocked:"受阻",unverified:"未核验"};

export function MissionHistory({ goals, sessionId, work, close, rate, retry, openNode, nodeIds }:{
  goals:DirectorGoal[]; sessionId:string; work:boolean; close:()=>void;
  rate:(goalId:string,feedback?:Feedback)=>void; retry:(id:string,runId:string,nodeId:string)=>Promise<void>;
  openNode:(id:string)=>void; nodeIds:Set<string>;
}) {
  const [id,select]=useState(goals[0]?.id);
  const goal=goals.find(item=>item.id===id);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  const [editing,edit]=useState(false);
  const [text,write]=useState("");
  const [scope,setScope]=useState<Feedback["scope"]>("session");
  const info=goal?.detail;
  const recovery=info?.recovery;
  async function act(fn:()=>Promise<void>) {
    if (busy) return;
    setBusy(true);setNotice("");
    try { await fn(); } catch (error) {setNotice(error instanceof Error?error.message:"操作失败");}
    finally { setBusy(false); }
  }
  function save(vote:Feedback["vote"]|"clear") {
    void act(async()=>{
      const result=await directorPost<{feedback:Feedback}>(sessionId+"/notes",{action:"feedback",goalId:id,
        vote,scope:vote==="correct"?scope:"session",text:vote==="correct"?text.trim():""});
      rate(id,vote==="clear"?undefined:result.feedback);
      edit(false);
      setNotice(vote==="clear"?"已撤回，不再用于后续对话。":vote==="correct"?"已保存纠正，后续对话生效。":"已记录评价。");
    });
  }
  return <Modal open title="任务与反馈" onOpenChange={value=>{if(!value && !busy) close();}}>
    <div className="mission-history">
      <select aria-label="近期任务" disabled={busy} value={id} onChange={e=>{select(e.target.value);edit(false);setNotice("");}}>
        {goals.map(g=><option key={g.id} value={g.id}>{goalLabels[g.phase]??g.phase} · {(g.detail?.objective||g.detail?.title||g.id).slice(0,50)}</option>)}
      </select>
      {goal && <>
        <p>{info?.objective}</p>
        {(info?.reason||info?.diagnosis?.headline||info?.error) && <p>{info?.reason||info?.diagnosis?.headline||info?.error}</p>}
        {info?.assignment && <AssignmentList plan={info.assignment} open={openNode} nodeIds={nodeIds}/>}
        {info?.deliveries?.map(batch=><section key={batch.runId}>
          <strong>实际交付 · 可用 {batch.accepted} / {batch.expected}</strong>
          {batch.steps.map(step=><div className="mission-outcome" key={step.nodeId}>
            <div>{nodeIds.has(step.nodeId)?<button type="button" onClick={()=>openNode(step.nodeId)}>{step.title}</button>:step.title}
              {step.role && <small>{roleLabels[step.role]??step.role}</small>}</div>
            <span>{states[step.state]??step.state}</span>
            {recovery?.kind==="retry" && recovery.runId===batch.runId && recovery.nodeIds?.includes(step.nodeId) &&
              <button type="button" disabled={busy} onClick={()=>void act(()=>retry(goal.id,batch.runId,step.nodeId))}>预览重试</button>}
          </div>)}
        </section>)}
        {recovery && recovery.kind!=="retry" && <button type="button"
          onClick={()=>{close();reviewOriginalTask(recovery.runId);}}>{recovery.label}</button>}
        {goal.timeline && goal.timeline.length>1 && <details><summary>调度记录</summary>
          <ol>{goal.timeline.map((step,index)=><li key={index}>{goalLabels[step.phase]??step.phase}</li>)}</ol></details>}
        <section>
          <strong>小导理解对了吗？</strong>
          {goal.feedback?.vote==="correct" && <p>{goal.feedback.scope==="work"?"本作品":"本会话"} · {goal.feedback.text}</p>}
          {!editing?<div className="mission-actions">
            <button disabled={busy} type="button" aria-pressed={goal.feedback?.vote==="helpful"} onClick={()=>save("helpful")}>有帮助</button>
            <button disabled={busy} type="button" onClick={()=>{edit(true);setNotice("");write(goal.feedback?.text??"");setScope(goal.feedback?.scope??"session");}}>
              {goal.feedback?.vote==="correct"?"修改纠正":"纠正理解"}</button>
            {goal.feedback && <button type="button" disabled={busy} onClick={()=>save("clear")}>撤回反馈</button>}
          </div>:<>
            <textarea aria-label="纠正内容" rows={3} maxLength={400} placeholder="例如，保留原文场次，不要默认压缩到一分钟" value={text}
              onChange={e=>write(e.target.value)}/>
            <div className="mission-actions">
              <select aria-label="纠正范围" value={scope} onChange={e=>setScope(e.target.value==="work"?"work":"session")}>
                <option value="session">仅本会话</option>{work && <option value="work">本作品所有集</option>}
              </select>
              <button disabled={busy||!text.trim()} type="button" onClick={()=>save("correct")}>保存纠正</button>
              <button disabled={busy} type="button" onClick={()=>edit(false)}>取消</button>
            </div>
          </>}
        </section>
      </>}
      {notice && <p role="status">{notice}</p>}
    </div>
  </Modal>;
}

export function EvaluationSummary({data}:{data:Evaluation}) {
  return <div className="mission-score">
    <p>用户反馈　有帮助 {data.helpful}　纠正 {data.corrections}</p>
    {data.runs>0 && <p>节点运行 {data.runs} 次　可继续 {data.advanced}　待复核 {data.review}　待扩展 {data.expand}　受阻 {data.blocked}</p>}
  </div>;
}
