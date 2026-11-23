import { Download, FileText } from "lucide-react";
import type { NodeWorkflowResult } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import type { BoardItem } from "../../shared/workspace";
import { statusLabel } from "../../shared/workspace";
import { workflowArtifact } from "../canvas/workflowArtifact";
import { workflowClip } from "../canvas/nodeWorkflow";
import { firstFrameDesigner } from "../canvas/workflowContracts";

const frameSources: Record<string, string> = {
  sample: "采用示例图", linked: "采用上游图片", uploaded: "采用上传图片", generated: "由出图服务生成",
};

export function WorkflowProductPreview({ item, result, full = false }: {
  item: BoardItem; result?: NodeWorkflowResult["nodes"][string]; full?: boolean;
}) {
  const clip = workflowClip(result);
  const view = workflowArtifact(result);
  const imageMeta = result?.value as { scene?: { space?: string }; sheet?: { name?: string; promptFragment?: string };
    shot?: { description?: string; shotId?: string }; frameSource?: string; shotNumber?: number } | undefined;
  const mediaUrl = item.media?.video || item.media?.image || item.workflowAudio;
  const frameDetails = item.artifactType === "shot.image"
    ? [item.roleId === firstFrameDesigner ? "首帧设计师交付" : item.roleId ? "分镜师交付" : "素材来源",
      imageMeta?.shotNumber ? `镜头 ${imageMeta.shotNumber}` : undefined,
      imageMeta?.frameSource ? frameSources[imageMeta.frameSource]
        : item.workflowFrame?.startsWith("demo:") ? "示例图片" : item.workflowFrame ? "上传图片" : undefined].filter(Boolean).join(" · ")
    : undefined;
  if (mediaUrl) return <div className={`workflow-media-preview${full ? " workflow-media-preview--full" : ""}`}>
    {item.media ? <MediaPreview key={mediaUrl} media={item.media} eager={full} />
      : <audio key={mediaUrl} src={mediaUrl} controls preload="metadata" aria-label={item.title} />}
    <div className="workflow-media-caption">
      <span>{clip ? [clip.shotNumber && `镜头 ${clip.shotNumber}`, `${clip.seconds.toFixed(2)} 秒`, `${clip.fps} FPS`].filter(Boolean).join(" · ")
        : frameDetails || imageMeta?.sheet?.name || item.label}</span>
      <a className="button button--ghost" download href={mediaUrl} aria-label="下载产物"><Download size={14} />下载</a>
    </div>
    {(imageMeta?.scene?.space || imageMeta?.shot?.description || imageMeta?.sheet?.promptFragment) && <p>
      {imageMeta.scene?.space || imageMeta.shot?.description || imageMeta.sheet?.promptFragment}
    </p>}
    {!!clip?.timeline?.length && <ol className="workflow-result-rows workflow-clip-timeline" aria-label="成片组接顺序">
      {clip.timeline.map((shot, i) => <li key={i}>
        <div className="workflow-result-row-heading">
          <strong>{shot.shotNumber ? `镜头 ${shot.shotNumber}` : `片段 ${i + 1}`}</strong>
          <span>{shot.start.toFixed(2)} – {shot.end.toFixed(2)} 秒</span>
        </div>
        {shot.sceneId && <p>{shot.sceneId}</p>}
      </li>)}
    </ol>}
    {full && result?.value != null && <RawResult value={result.value} />}
  </div>;

  if (view) {
    const largest = Math.max(1, ...view.rows.map(row => row.seconds ?? 0));
    return <div className="workflow-product-view">
      {!!view.metrics.length && <dl className="workflow-result-metrics">{view.metrics.map(({ value, label }) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
      {view.note && <p className="workflow-result-note">{view.note}</p>}
      {!!view.rows.length && <ol className="workflow-result-rows">{view.rows.map((row, i) =>
        <li key={i} data-tone={row.tone}>
          <div className="workflow-result-row-heading">
            <strong>{row.title}</strong>
            {row.seconds !== undefined && <span>{row.seconds} 秒</span>}
          </div>
          {row.detail && <p>{row.detail}</p>}
          {!!row.positions?.length && <div className="workflow-blocking-layout" aria-label="预演站位">
            {row.positions.map((point, index) => <span key={index} title={point.name} style={{ left: `${point.x}%`, top: `${point.y}%` }}>
              {point.name}
            </span>)}
          </div>}
          {!!row.tags?.length && <ul className="workflow-result-tags">{row.tags.map((tag, index) => <li key={index}>{tag}</li>)}</ul>}
          {row.seconds !== undefined && <div className="workflow-shot-duration" aria-hidden="true">
            <i style={{ width: `${row.seconds / largest * 100}%` }} />
          </div>}
        </li>)}</ol>}
      <RawResult value={result?.value} />
    </div>;
  }
  if (item.document?.trim()) return <p className="workflow-text-preview">{item.document}</p>;
  return <div className="workflow-empty-result"><FileText size={23} />
    <strong>{result?.error ? statusLabel[item.status] : "产物将在运行后显示"}</strong>
    {result?.error && <p>{result.error}</p>}
  </div>;
}

function RawResult({ value }: { value: unknown }) {
  return <details className="workflow-raw-result">
    <summary>完整原始数据</summary>
    <pre aria-label="节点原始数据">{JSON.stringify(value, null, 2)}</pre>
  </details>;
}
