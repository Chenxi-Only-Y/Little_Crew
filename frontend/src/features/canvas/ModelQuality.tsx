import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { readJson } from "../../shared/api/client";
import { categories, fraction } from "./mediaQuality";

const ratings = { good: "好用", fair: "一般", poor: "不合适" };
const strategies: Record<string, string> = {
  original: "原始", smart: "智能优化", faithful: "精准还原", vision: "参考图解读",
  explore1: "叙事表演", explore2: "空间构图", explore3: "光影质感", unknown: "策略未记录",
};
type Rating = keyof typeof ratings;
export type Vote = { rating: Rating | null; userIssues: string[] | null };
type Score = {
  mode: string; model: string; choice?: string; rated: number; good: number; poor: number; count: number;
  checked: number; passed: number; unverified: number; recommended: boolean;
  issues: Record<string, number>; visualIssues: Record<string, number>;
  medianSeconds: number | null; medianCostCny: number | null;
  strategies: Record<string, {good: number; rated: number}>;
};
type Report = { scope: "series" | "board"; rows: Score[] };
const post = (payload: object) => ({
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
});

export function VersionFeedback({ request, revision, initial, side }: {
  request: object; revision: string; initial: Vote; side: string;
}) {
  const client = useQueryClient();
  const save = useMutation({
    mutationFn: (vote: Vote) => readJson<Vote>("/v1/engine-media-feedback",
      post({ ...request, revision, rating: vote.rating, issues: vote.userIssues ?? [] })),
    onSuccess: next => {
      void client.invalidateQueries({ queryKey: ["model-quality"] });
      client.setQueryData<{ pages: {versions: {id: string; quality?: Vote}[]}[] }>(["media-history", request],
        old => old && ({ ...old, pages: old.pages.map(page => ({...page, versions: page.versions.map(row =>
          row.id === revision ? {...row, quality: {...row.quality, ...next}} : row) })) }));
    },
  });
  const saved = initial;
  const change = (vote: Vote) => save.mutate(vote);
  const tags = saved.userIssues ?? [];
  return <div className="mq-vote">
    <div role="group" aria-label={side + " 版本评价"}>
      {(Object.keys(ratings) as Rating[]).map(rate => <button key={rate} type="button"
        aria-pressed={saved.rating === rate} disabled={save.isPending}
        onClick={() => change({ rating: saved.rating === rate ? null : rate,
          userIssues: saved.rating === rate || rate === "good" ? [] : tags })}>{ratings[rate]}</button>)}
    </div>
    {(saved.rating === "fair" || saved.rating === "poor") && <div role="group" aria-label={side + " 问题类型"}>
      {Object.entries(categories).map(([id, name]) => <button key={id} type="button" disabled={save.isPending}
        aria-pressed={tags.includes(id)} onClick={() => change({ rating: saved.rating,
          userIssues: tags.includes(id) ? tags.filter(v => v !== id) : [...tags, id] })}>{name}</button>)}
    </div>}
    {save.error && <small role="alert">{save.error.message}</small>}
  </div>;
}

function issues(groups: Record<string, number>) {
  return Object.entries(groups).sort((a, b) => b[1] - a[1]).map(([k, n]) => categories[k] + " " + n).join("、");
}
export function ModelQuality({ request }: { request: object }) {
  const [open, setOpen] = useState(false);
  const report = useQuery({
    queryKey: ["model-quality", request], enabled: open, retry: false, gcTime: 0, refetchOnWindowFocus: false,
    queryFn: ({signal}) => readJson<Report>("/v1/engine-model-quality", { ...post(request), signal }),
  });
  return <details className="mq-report" onToggle={e => {
    if (e.target === e.currentTarget) setOpen(e.currentTarget.open);
  }}>
    <summary>同类模型表现</summary>
    {open && (report.isError ? <p role="alert">{report.error.message}</p> : report.isPending ? <small>正在读取记录…</small>
      : !report.data.rows.length ? <small>还没有同类生成记录。可在「版本与对比」中评价已有版本。</small> : <>
        <small>{report.data.scope === "series" ? "本系列" : "本画布"} · 同一产物和取材方式下，至少 3 份人工评价且好评达到 2/3 才推荐。</small>
        {report.data.rows.map(row => <details className="mq-row" key={JSON.stringify([row.mode, row.model, row.choice])}>
          <summary><span>{row.model}　{row.mode}</span>
            {row.recommended && <strong>推荐</strong>}<span>好评 {fraction(row.good, row.rated)}</span>
          </summary>
          <div className="mq-params">
            {row.choice && <small>{row.choice}</small>}
            <span>共 {row.count} 版　好用 {row.good}　一般 {row.rated - row.good - row.poor}　不合适 {row.poor}</span>
            {row.rated > 0 && <span>各策略好评　{Object.entries(row.strategies).map(([key, v]) =>
              (strategies[key] ?? key) + " " + fraction(v.good, v.rated)).join("　")}</span>}
            {!!issues(row.issues) && <span>人工标记　{issues(row.issues)}</span>}
            <span>抽检通过 {fraction(row.passed, row.checked)}　未能确认 {row.unverified}</span>
            {!!issues(row.visualIssues) && <span>抽检问题　{issues(row.visualIssues)}</span>}
            <span>耗时中位数 {row.medianSeconds == null ? "—" : row.medianSeconds + " 秒"}　费用中位数 {row.medianCostCny == null ? "—" : "¥" + row.medianCostCny}</span>
          </div>
        </details>)}
      </>)}
  </details>;
}
