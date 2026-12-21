import { Download, ExternalLink } from "lucide-react";
import type { EngineNode } from "./enginePlan";
import { workflowAudio, workflowClip, workflowImage } from "./nodeWorkflow";
import { workflowArtifact } from "./workflowArtifact";
import { qualityIssues, repairChoices, type VisualRepair } from "./mediaQuality";
import { registryVideoPrefix, visualReviewLabels, type NodeEdit } from "./engineControls";
import { CrewHandoff } from "./CrewHandoff";
import { mediaLink } from "../../shared/webUrl";
import {
  type DirectorResult,
  type DirectorSource,
  type CardNode,
  type CardData,
  roleLabels,
  products,
  states,
  verdicts,
  valueText
} from "./directorMessages";

export function SourceList({ sources, onOpen }: { sources: DirectorSource[]; onOpen: (id: string) => void }) {
  return <details className="director-sources" open>
    <summary>引用来源 · {sources.length}</summary>
    <ol>{sources.map(source => <li key={source.id}>
      <strong>【{source.id}】{source.title}</strong>
      <small>{source.location}</small>
      <p>{source.excerpt}</p>
      {source.nodeId && <button type="button" onClick={() => onOpen(source.nodeId!)}>打开节点</button>}
      {mediaLink(source.mediaUrl) && <a href={mediaLink(source.mediaUrl)} target="_blank" rel="noreferrer">查看资产</a>}
    </li>)}</ol>
  </details>;
}

function downloadDocument(node: CardNode, result: DirectorResult) {
  const file = new Blob([JSON.stringify({ source: result.evidence ?? products[node.artifact]?.provider,
    product: node.artifact, data: result.value }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = node.title.replace(/[<>:"/\\|?*]/g, "-") + ".json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ResultCard({ card, onOpen }: { card: CardData; onOpen: (id: string) => void }) {
  const { node, result, active, variant } = card;
  const value = result?.value as {
    verdict?: string; effectiveVerdict?: string; status?: string; risk?: string; visualSampleCount?: number;
    findings?: unknown[]; issues?: unknown[]; unchecked?: string[];
  } | undefined;
  const image = workflowImage(result);
  const clip = workflowClip(result)?.video;
  const audio = workflowAudio(result);
  const view = workflowArtifact(result);
  const media = clip || image || audio;
  const review = node.artifact.startsWith("review.") || node.artifact === "compliance.report";
  const agent = result?.evidence?.provider ?? (node.source !== undefined ? "uploaded_script" : products[node.artifact]?.provider);
  const source = agent ? roleLabels[agent.replace("-", "_")] ?? agent : undefined;
  const decision = (value?.effectiveVerdict || value?.verdict)?.trim().toLowerCase();
  const findings = value?.findings ?? value?.issues;
  const status = active ? "执行中" : result ? states[result.status] ?? result.status : "待执行";
  return <article className="director-result">
    <div className="director-card-title">
      <strong>{variant && <span className="director-variant">{variant} </span>}{node.title}</strong>
      <small>{status}</small>
    </div>
    {source && <small>{review ? "审核来源" : "来源"} · {source}{result?.evidence?.model && " · " + result.evidence.model}</small>}
    {clip ? <video controls preload="metadata" src={clip} poster={image} />
      : image ? <img src={image} loading="lazy" alt={node.title} /> : audio ? <audio controls src={audio} /> : null}
    {!!result?.error && <p className="director-error">{result.error}</p>}
    {review && result?.status === "ready" && <div className="director-review">
      {(decision || value?.risk) && <strong>{decision ? verdicts[decision] ?? decision : "风险 · " + value?.risk}</strong>}
      {value?.visualSampleCount !== undefined && <small>抽检 {value.visualSampleCount} 项</small>}
      {Array.isArray(findings) && findings.slice(0, 4).map((row, index) => <p key={index}>{valueText(row)}</p>)}
      {Array.isArray(value?.unchecked) && !!value.unchecked.length && <small>未验证 · {value.unchecked.join("、")}</small>}
    </div>}
    {!media && view?.note && <p>{view.note}</p>}
    {!media && !!view?.rows.length && <details><summary>产物列表 · {view.rows.length}</summary>
      {view.rows.slice(0, 12).map((row, index) => <p key={index}>
        <strong>{row.title}</strong>{row.detail && " · " + row.detail}
      </p>)}
    </details>}
    {result?.status === "ready" && <small className="director-run-meta">
      {result.seconds !== undefined ? `${result.seconds.toFixed(1)} 秒` : "耗时未记录"} ·
      {result.costCny == null ? "费用未核验" : ` ¥${result.costCny.toFixed(2)}`}
      {result.cacheHit ? " · 缓存命中" : ""}
    </small>}
    <CrewHandoff data={result?.handoff} />
    {!!result?.evidence?.implementations?.length && <details><summary>执行证据</summary>
      <small>{result.evidence.implementations.join("、")}</small>
    </details>}
    <footer>
      <button type="button" onClick={() => onOpen(node.id)}><ExternalLink size={13} />打开节点</button>
      {media && node.artifact !== "episode.master" && <a href={media} download><Download size={13} />下载</a>}
      {!media && result?.status === "ready" && result.value != null && <button type="button" onClick={() => downloadDocument(node, result)}>
        <Download size={13} />下载文档
      </button>}
    </footer>
  </article>;
}

export function VisualNotices({ nodes, edits, results, active, open, onRepair, disabled }: {
  edits: Record<string, NodeEdit>; onRepair: (pointer: VisualRepair, title: string) => void; disabled: boolean;
  nodes: EngineNode[]; results: Record<string, DirectorResult>; active?: Set<string>; open: (id: string) => void;
}) {
  const issues = qualityIssues(nodes, results, active);
  if (!issues.length) return null;
  return <details className="director-quality">
    <summary>视觉抽检 · {issues.length} 个节点待核对</summary>
    {issues.map(row => {
      const node = nodes.find(item => item.id === row.id);
      const edit = edits[row.id];
      const unsupported = node?.artifact === "shot.video" &&
        !(edit?.videoModel || node.params.videoModel)?.startsWith(registryVideoPrefix);
      const choices = unsupported ? [] : repairChoices(row.id, results[row.id], edit);
      return <section key={row.id}>
        <button type="button" onClick={() => open(row.id)}>
          <strong>{row.title} · {visualReviewLabels[row.verdict]} ↗</strong>
          {!choices.length && <span>{row.problem} · {row.source || "视觉模型"}</span>}
          {(results[row.id].repairAttempt ?? 0) >= 2 && <small>已返工两次，请打开节点人工调整。</small>}
        </button>
        {choices.map(({ pointer, sample, problem, category, source }) =>
          <button className="director-repair-choice" key={pointer.report + pointer.index} type="button"
            disabled={disabled} onClick={() => onRepair(pointer, row.title)}>
            <span>{sample} · {category} · {problem}</span>
            <small>{pointer.report === "visualReview" ? "视觉审片" : "一致性检查"} · {source}</small>
            <strong>预览返工</strong>
          </button>)}
      </section>;
    })}
  </details>;
}

export function EpisodeProgress({ nodes, results, active }: {
  nodes: EngineNode[]; results: Record<string, DirectorResult>; active?: Set<string>;
}) {
  if (!nodes.length) return <h2>当前画布暂无节点</h2>;
  const counts = { ready: 0, active: 0, failed: 0, stale: 0, blocked: 0, confirm: 0, waiting: 0 };
  const labels = { ready: "已就绪", active: "运行中", failed: "失败", stale: "待更新", blocked: "受阻", confirm: "待确认", waiting: "待执行" };
  for (const node of nodes) {
    const result = results[node.id];
    if (active?.has(node.id)) counts.active++;
    else if (result?.lastAttempt || result?.status === "failed") counts.failed++;
    else if (result?.status === "blocked") counts.blocked++;
    else if (result?.status === "awaiting_confirmation") counts.confirm++;
    else if (result?.needsUpdate) counts.stale++;
    else if (node.source !== undefined || result?.status === "ready") counts.ready++;
    else counts.waiting++;
  }
  const keys = (Object.keys(counts) as (keyof typeof counts)[]).filter(key => counts[key]);
  return <section className="director-progress" aria-label="本集节点进度">
    <svg aria-hidden="true" width="78" height="78" viewBox="0 0 80 80" fill="none" strokeWidth="6">
      <circle cx="40" cy="40" r="35" stroke="currentColor" opacity=".09" />
      {counts.ready > 0 && <circle cx="40" cy="40" r="35" stroke="currentColor" pathLength="100"
        strokeDasharray={100 * counts.ready / nodes.length + " 100"} strokeLinecap="round" transform="rotate(-90 40 40)" />}
    </svg>
    <h2>本集节点 <span className="lc-number">{counts.ready} <small>/ {nodes.length} 已就绪</small></span></h2>
    <ul>{keys.map(key => <li key={key}><i data-state={key} />{labels[key]} <span className="lc-number">{counts[key]}</span></li>)}</ul>
  </section>;
}
