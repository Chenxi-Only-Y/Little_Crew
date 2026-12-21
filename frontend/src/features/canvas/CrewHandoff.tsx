import type { NodeHandoff } from "../../shared/api/client";

const storyFields: Record<string,string> = {documents:"作品资料",theme:"主线", world:"世界规则", cast:"人物设定", season:"本季目标",
  episode:"本集剧情", previousScript:"前集原文", confirmedOpening:"已核实收场", events:"连续性事项", visual:"画风", sound:"声音"};
const labels = { produced: "产物已生成", needs_revision: "有修改意见", verify_review: "需核对审片结果",
  waiting_input: "等待上游", check_node: "检查当前节点" };
const reuse = { reuse: "复用已有产物", revision: "采用指定版本", upload: "采用上传素材", execute: "执行" };
const actions = { verify: "建议核对", preserve: "建议保留", coordinate: "需要协调", adjust: "建议调整" };
const checks = { checked: "自检", attention: "待核对", blocked: "交付已暂停" };

function assetLabel({ assets }: Pick<NodeHandoff, "assets">) {
  const scene = assets?.sceneBinding;
  const ids = [assets?.seriesAssetId, ...(assets?.seriesReferenceIds || [])].filter(Boolean);
  return [scene && [scene.location || scene.id, scene.version && "v" + scene.version, scene.time, scene.weather].filter(Boolean).join(" "),
    ...ids.map(id => "资产 " + id?.slice(0, 8))].filter(Boolean).join(" · ");
}

export function CrewHandoff({ data, locate }: { data?: NodeHandoff; locate?: (id: string) => void }) {
  if (!data) return null;
  const fit = data.productionFit;
  const note = fit?.recommendation;
  const routes = data.coordination ?? [];
  return <details className="node-handoff">
    <summary>制作记录 · {data.name}{routes.some(row => row.needsDecision) ? " · 配额待决定" :
      routes.length ? ` · ${routes.length} 项待核对` : data.selfCheck && data.selfCheck.status !== "checked" ? ` · ${checks[data.selfCheck.status]}` : note ? ` · ${actions[note.kind]}` :
      !!fit?.advice.length && ` · ${fit.advice.length} 条建议`}</summary>
    <div>
      <span>{data.decision === "produced" && data.mode !== "execute" ? reuse[data.mode] : labels[data.decision]}
        {data.shotId ? " · " + data.shotId : ""}</span>
      {assetLabel(data) && <span>{assetLabel(data)}</span>}
      {data.story && <span>作品圣经 · {[...data.story.fields.map(key => storyFields[key] ?? key),
        data.story.style && "画风 " + data.story.style.slice(0,8), data.story.voices.length ? `${data.story.voices.length} 份声线` : ""].filter(Boolean).join("、")}</span>}
      {data.story?.documents?.map(doc=><span key={doc.source+doc.location}>{doc.source} · {doc.location}</span>)}
      {data.storyWarning && <span>{data.storyWarning}</span>}
      {!!fit?.facts.length && <span>{fit.facts.join(" · ")}</span>}
      {data.selfCheck && <span>{checks[data.selfCheck.status]} · {data.selfCheck.detail}</span>}
      {routes.map((row, index) => <div key={index} className="crew-return">
        <strong>{[row.shotId || row.sceneId, row.reviewer === row.name ? row.name : row.reviewer + " → " + row.name,
          row.needsDecision && "待决定"].filter(Boolean).join(" · ")}</strong>
        <span>{row.reason}。{row.action}</span>
        {locate && row.nodeId !== data.nodeId &&
          <button type="button" onClick={() => locate(row.nodeId)}>定位{row.name}节点</button>}
      </div>)}
      {note && <span>{note.basis}。{note.action}</span>}
      {fit?.advice.filter(text => !note || !text.includes(note.action)).map(text => <span key={text}>{text}</span>)}
      {data.inputs.map(source => <span key={source.nodeId} title={source.nodeId}>
        {source.name} → {data.name} · {source.status === "ready" ? source.version?.slice(0, 8) || "已就绪" : "待处理"}
        {assetLabel(source) && " · " + assetLabel(source)}
      </span>)}
      {data.job?.workflow && <span title={data.job.workflow}>ComfyUI · {data.job.model} · {data.job.workflow.slice(-8)} · 输出节点 {data.job.output}</span>}
      {data.job?.taskId && <span>任务 {data.job.taskId}</span>}
      {data.job?.requestHash && <span title={data.job.requestHash}>请求指纹 {data.job.requestHash.slice(0, 16)}</span>}
      {data.reviews.map(r => <span key={r.kind}>{r.model || "审查"} · {r.verdict} · {r.fingerprint.slice(0, 8)}</span>)}
      <span>运行 {data.runId}{data.version && " · 版本 " + data.version.slice(0, 8)}</span>
    </div>
  </details>;
}
