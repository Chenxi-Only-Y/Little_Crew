import { useEffect, useState } from "react";
import { storyRequest } from "./storyBook";

type Config = {provider:string; base?:string; embedding?:string; rerank?:string; format?:string};
type Settings = {config:Config; providers:{id:string;name:string;base:string}[]};

export function SemanticSettings({ seriesKey }:{seriesKey:string}) {
  const [data,setData]=useState<Settings>();
  const [status,setStatus]=useState("");
  const [saving,setSaving]=useState(false);
  useEffect(()=>{
    const controller=new AbortController();
    storyRequest<Settings>(seriesKey,"retrieval",{},controller.signal).then(setData)
      .catch(()=>{if (!controller.signal.aborted) setStatus("读取检索设置失败");});
    return ()=>controller.abort();
  },[seriesKey]);
  const config=data?.config;
  const update=(patch:Partial<Config>)=>{
    if (data) setData({...data,config:{...data.config,...patch}});
    setStatus("");
  };
  async function save() {
    if (!config || saving) return;
    const cloud=!["off","local"].includes(config.provider);
    if (config.provider!=="off" && !window.confirm("允许小导和资料检索将问题及可见资料片段发送到 "+config.base+
        (cloud?"？云端可能按用量收费。":"？请确认本机服务可信。"))) return;
    setSaving(true);
    try {
      setData(await storyRequest<Settings>(seriesKey,"save-retrieval",{config,confirmed:true}));
      setStatus("已保存本作品的检索设置");
    } catch (e) { setStatus(e instanceof Error?e.message:"保存失败"); }
    finally { setSaving(false); }
  }
  return <details className="story-semantic">
    <summary>检索设置</summary>
    {config && data && <fieldset disabled={saving}>
      <label>检索服务<select value={config.provider} onChange={e=>{
        const provider=e.target.value;
        update({provider,base:provider==="local"?"http://127.0.0.1:8000/v1":data.providers.find(p=>p.id===provider)?.base});
      }}>
        <option value="off">本机关键词与图谱</option><option value="local">本机模型服务</option>
        {data.providers.map(p=><option key={p.id} value={p.id}>{p.name} · {p.base}</option>)}
      </select></label>
      {config.provider!=="off" && <>
        {config.provider==="local" && <label>服务地址<input value={config.base??""}
          onChange={e=>update({base:e.target.value})}/></label>}
        <div className="story-row">
          <label>向量模型<input placeholder="兼容 OpenAI Embeddings" value={config.embedding??""}
            onChange={e=>update({embedding:e.target.value.trim()})}/></label>
          <label>重排模型<input placeholder="可选" value={config.rerank??""}
            onChange={e=>update({rerank:e.target.value.trim()})}/></label>
        </div>
        {config.rerank && <label>重排协议<select value={config.format??"standard"} onChange={e=>update({format:e.target.value})}>
          <option value="standard">Cohere 兼容</option><option value="dashscope">百炼原生</option></select></label>}
        <p>每次检索最多发送 27 条向量候选、16 条重排候选。云端服务可能收费。</p>
      </>}
      <button type="button" onClick={()=>void save()}>保存检索设置</button>
    </fieldset>}
    <p role="status">{status}</p>
  </details>;
}
