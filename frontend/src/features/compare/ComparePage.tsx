import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { CompareGroup, CompareSide, ParamValues, ParamsSchema } from "../../shared/api/client";
import { artifactUrl, cancelCompare, getCompare, getParamsSchema, promoteCompare, readJson } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import {
  compareMetricRows, compareParamRows, compareStateLabel, formatParamValue, planDiffSummary,
} from "./compareFormat";

type ComparePageProps = { groupId: string; onBack: () => void; onOpenRun: (runId: string) => void };

const sides = ["a", "b"] as const;

function stateDot(state?: string) {
  if (state === "succeeded") return "ready";
  if (state === "failed") return "failed";
  if (state === "cancelled") return "failed";
  if (state === "running") return "active";
  return "waiting";
}

function TailFrames({ runId }: { runId: string }) {
  const query = useQuery({
    queryKey: ["compare-tails", runId], retry: false,
    queryFn: () => readJson<{ frames?: Array<{ shotId?: string; file?: string }> }>(artifactUrl(runId, "tails.json")),
  });
  const frames = (query.data?.frames || []).filter(frame => !!frame.file).slice(0, 6);
  if (!frames.length) return null;
  return <div className="compare-tails" aria-label="尾帧预览">
    {frames.map((frame, index) => <a key={frame.shotId || frame.file || index} href={artifactUrl(runId, String(frame.file))}
      target="_blank" rel="noreferrer" title={frame.shotId || "尾帧"}>
      <img src={artifactUrl(runId, String(frame.file))} alt={frame.shotId || "尾帧"} loading="lazy" />
    </a>)}
  </div>;
}

function CompareSidePanel({ sideKey, side, params, schema, chosen, canceling, promoting,
  onCancel, onOpenRun, onPromote }: {
  sideKey: "a" | "b";
  side?: CompareSide;
  params: { a: ParamValues; b: ParamValues };
  schema?: ParamsSchema;
  chosen: "" | "a" | "b";
  canceling: boolean;
  promoting: boolean;
  onCancel: () => void;
  onOpenRun: () => void;
  onPromote: () => void;
}) {
  const state = side?.state;
  const active = state === "pending" || state === "running";
  const runId = side?.runId;
  const artifacts = side?.artifacts || [];
  const has = (name: string) => artifacts.includes(name);
  const rows = compareParamRows(params, schema);
  const metrics = compareMetricRows(side);

  return <section className={"compare-side glass" + (chosen === sideKey ? " compare-side--chosen" : "")} aria-label={`版本 ${sideKey.toUpperCase()}`}>
    <header className="compare-side-head">
      <h2>{sideKey.toUpperCase()}</h2>
      <span className={"state-dot state-dot--" + stateDot(state)} aria-hidden="true" />
      <span className="compare-side-state">{compareStateLabel(state)}</span>
      {side?.stage && <span className="compare-side-stage">{side.stage}</span>}
      {chosen === sideKey && <span className="view-badge compare-chosen">已选为交付</span>}
    </header>

    {side?.error && <p className="form-error compare-side-error" role="alert">{side.error}</p>}

    <div className="compare-section">
      <h3>参数</h3>
      <dl className="compare-params">
        {rows.map(row => <div key={row.key} className={"compare-param" + (row.diff ? " compare-param--diff" : "")}>
          <dt>{row.label}</dt>
          <dd>{formatParamValue(sideKey === "a" ? row.a : row.b)}</dd>
        </div>)}
      </dl>
    </div>

    {metrics.length > 0 && <div className="compare-section">
      <h3>指标</h3>
      <div className="compare-metrics">
        {metrics.map(metric => <div key={metric.label}><span>{metric.label}</span><strong>{metric.value}</strong></div>)}
      </div>
    </div>}

    <div className="compare-section compare-artifacts">
      <h3>产物</h3>
      {runId && has("episode.master.mp4") && <video className="compare-video" controls preload="metadata"
        src={artifactUrl(runId, "episode.master.mp4")} aria-label="交付成片" />}
      {runId && has("cover.png") && <img className="compare-cover" src={artifactUrl(runId, "cover.png")} alt="封面" loading="lazy" />}
      {runId && has("tails.json") && <TailFrames runId={runId} />}
      {artifacts.length > 0 ? <ul className="compare-files">
        {artifacts.map(name => <li key={name}>
          <a href={runId ? artifactUrl(runId, name) : undefined} download>{name}</a>
        </li>)}
      </ul> : <p className="compare-empty">暂无产物</p>}
    </div>

    <div className="compare-actions">
      <Button type="button" onClick={onCancel} disabled={!active || canceling}>
        {canceling ? "取消中…" : "取消该版"}
      </Button>
      <Button type="button" onClick={onOpenRun} disabled={!runId}>查看该运行</Button>
      <Button variant="primary" type="button" onClick={onPromote} disabled={!side || chosen === sideKey || promoting}>
        {promoting ? "提升中…" : "提升为交付"}
      </Button>
    </div>
  </section>;
}

export function ComparePage({ groupId, onBack, onOpenRun }: ComparePageProps) {
  const client = useQueryClient();
  const schema = useQuery({ queryKey: ["param-schema"], queryFn: getParamsSchema, retry: false });
  const group = useQuery({
    queryKey: ["compare", groupId],
    queryFn: () => getCompare(groupId),
    retry: false,
    refetchInterval: current => {
      const data = current.state.data as CompareGroup | undefined;
      const running = sides.some(side => {
        const state = data?.sides?.[side]?.state;
        return state === "pending" || state === "running";
      });
      return running ? 2500 : false;
    },
  });
  const cancelMutation = useMutation({
    mutationFn: (side: "a" | "b") => cancelCompare(groupId, side),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["compare", groupId] }),
  });
  const promoteMutation = useMutation({
    mutationFn: (side: "a" | "b") => promoteCompare(groupId, side),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["compare", groupId] }),
  });
  const data = group.data;
  const missing = group.isError && /未知对比组|HTTP 404|请求失败（HTTP 404）/.test(group.error?.message || "");
  const actionError = cancelMutation.error || promoteMutation.error;

  return <main className="compare-page">
    <header className="compare-header">
      <div className="compare-header-main">
        <Button type="button" variant="secondary" className="compare-back" onClick={onBack}>← 返回工作台</Button>
        <div className="compare-heading">
          <h1>A/B 对比</h1>
          <p>{data ? `集号 ${data.episodeId || "—"} · 组 ${data.groupId}` : `组 ${groupId}`}</p>
        </div>
      </div>
      {data && <p className="compare-plan-summary">{planDiffSummary(data.planDiff)}</p>}
    </header>

    {group.isLoading && <p className="compare-loading">正在读取对比组…</p>}

    {missing && <section className="compare-missing glass" aria-label="对比组不存在">
      <strong>对比组不存在（服务可能重启过），请重新发起</strong>
      <p>返回工作台，在「运行本集」弹窗里重新点「A/B 对比」。</p>
      <Button type="button" variant="primary" onClick={onBack}>返回工作台</Button>
    </section>}

    {!missing && group.isError && <section className="compare-missing glass" aria-label="读取对比组失败">
      <strong>读取对比组失败</strong>
      <p>{group.error?.message}</p>
      <Button type="button" onClick={onBack}>返回工作台</Button>
    </section>}

    {data && <div className="compare-grid">
      {sides.map(side => {
        const value = data.sides?.[side];
        return <CompareSidePanel key={side} sideKey={side} side={value} params={data.params} schema={schema.data}
          chosen={data.chosen}
          canceling={cancelMutation.isPending && cancelMutation.variables === side}
          promoting={promoteMutation.isPending && promoteMutation.variables === side}
          onCancel={() => cancelMutation.mutate(side)}
          onOpenRun={() => { if (value?.runId) onOpenRun(value.runId); }}
          onPromote={() => promoteMutation.mutate(side)} />;
      })}
    </div>}

    {actionError && <p className="form-error compare-action-error" role="alert">{actionError.message}</p>}
    {data && <p className="compare-created">创建于 {typeof data.createdAt === "number"
      ? new Date(data.createdAt * 1000).toLocaleString() : String(data.createdAt || "—")}
      {data.chosen ? ` · 已选 ${data.chosen.toUpperCase()}` : " · 尚未选择交付版本"}</p>}
    <p className="compare-note">对比组只保存在后端内存里；服务重启后会失效，需要重新发起。</p>
  </main>;
}
