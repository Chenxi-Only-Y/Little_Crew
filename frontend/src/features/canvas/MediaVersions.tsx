import { useEffect, useRef, useState } from "react";
import { FrameInspection } from "./FrameInspection";
import { severityLabel } from "./mediaQuality";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { readJson } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import { GenerationDetails } from "./GenerationDetails";
import { preservationLabel, visualReviewLabels, reviewLabel, type VisualReview, type NodeEdit } from "./engineControls";
import { ModelQuality, VersionFeedback, type Vote } from "./ModelQuality";
import { settingsFor, settingNames, repairLabel, type RepairCheck } from "./mediaQuality";
import "./mediaVersions.css";

export const mediaProducts = new Set(["shot.image", "shot.video", "scene.image", "character.anchor_set", "prop.image", "cover.image"]);

type Opinion = import("./engineControls").FrameOpinion & {
  state: "pending" | "different" | "same" | "unverified"; model: string; seconds?: number;
};
type Reviewer = { id: string; title: string };

type NotifyOpinion = (revision: string, opinion: Opinion) => void;
function CrossReview({ version, request, disabled, repair, keep, notify }: { notify?: NotifyOpinion; repair?: (indices: number[]) => void; keep?: () => void; version: Version; request: object; disabled: boolean }) {
  const [reviewer, setReviewer] = useState("");
  const [confirming, setConfirming] = useState(false);
  const models = version.reviewers;
  const selected = models?.find(m => m.id === reviewer) ?? models?.[0];
  const check = useMutation({
    retry: false,
    onSuccess: data => notify?.(version.id, data),
    mutationFn: (model: string) => readJson<Opinion>("/v1/engine-media-recheck", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Workspace": "1" },
      body: JSON.stringify({ ...request, revision: version.id, reviewer: model, confirmModelUse: true, confirmSecondOpinion: true }),
    }),
  });
  const answer = version.secondOpinion ?? check.data;
  const review = version.value.visualReview;
  const inspection = version.type === "shot.image" && version.value.image && review?.inputs &&
    <FrameInspection image={version.value.image} report={review} other={answer} onRepair={repair} onKeep={keep} />;
  if (!models && !answer) return inspection || null;
  if (answer) return <details open={answer.state !== "same"} className="mv-second">
    <summary>第二意见 · {({ same: review?.contract ? "确认同一问题" : "判定等级相同", different: "结论有分歧", unverified: "需人工核对", pending: "复核中" })[answer.state]}</summary>
    <small>{answer.model}{answer.verdict && " · " + visualReviewLabels[answer.verdict]}</small>
    {answer.error && <p>{answer.error}</p>}
    {inspection || answer.findings?.map((item, i) => <p key={i}>{severityLabel(item)}{item.sample} · {item.problem} {item.suggestion}</p>)}
    {answer.state === "different" && <p>请对照原图和两份意见，再选择要采用的版本。</p>}
  </details>;
  return <>{inspection}<details className="mv-second">
    <summary>交叉复核</summary>
    {!selected ? <p>请在模型设置里配置另一款有审片权限的视觉模型。</p> :
      <div className="mv-second-controls">
        <label>复核模型<select value={selected.id} disabled={check.isPending}
          onChange={e => { setReviewer(e.target.value); setConfirming(false); }}>
          {models?.map(m => <option key={m.id} value={m.id}>{m.title}</option>)}
        </select></label>
        {confirming && <p>将本版图片、原对照素材和镜头要求发给 {selected.title}，按供应商计费。仅复核一次，保留原判，不重新生成。</p>}
        <div className="mv-tools">
          {confirming && !check.isPending && <Button type="button" variant="ghost" onClick={() => setConfirming(false)}>取消</Button>}
          <Button type="button" disabled={disabled || check.isPending} onClick={() =>
            confirming ? check.mutate(selected.id) : setConfirming(true)}>
            {check.isPending ? "复核中…" : confirming ? "确认付费复核" : "获取第二意见"}
          </Button>
        </div>
      </div>}
    {check.error && <p role="alert">{check.error.message}</p>}
  </details></>;
}

type Version = {
  frameCandidate?: { basis: string; score: number | null };
  reviewers?: Reviewer[]; secondOpinion?: Opinion;
  quality?: Vote; settings?: NodeEdit; repairCheck?: RepairCheck;
  id: string; type: string; runId: string; created: number; attempt: number; repairFrom?: string;
  value: { image?: string; video?: string; visualReview?: VisualReview; consistencyReview?: VisualReview };
  evidence?: { provider: string; model: string; engine: string }; costCny?: number; seconds?: number;
};
type Page = { versions: Version[]; total: number };
function history<T>(body: object) {
  return readJson<T>("/v1/engine-media-history", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

function VideoPair({ rows }: { rows: Version[] }) {
  const refs = useRef<(HTMLVideoElement | null)[]>([]);
  const [end, setEnd] = useState(0);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");
  const players = () => refs.current.filter((el): el is HTMLVideoElement => !!el);
  function pause() {
    players().forEach(el => el.pause());
    setPlaying(false);
  }
  function seek(seconds: number) {
    players().forEach(el => { el.currentTime = seconds; });
    setTime(seconds);
  }
  async function toggle() {
    if (playing) return pause();
    if (time >= end) seek(0);
    setError("");
    try {
      setPlaying(true);
      await Promise.all(players().map(el => el.play()));
    } catch {
      pause();
      setError("播放中断，请检查视频文件后重试");
    }
  }
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    function sync() {
      const [a, b] = players();
      if (!a) return;
      const t = Math.min(end, a.currentTime);
      setTime(t);
      if (t >= end || a.ended || b?.ended) { pause(); seek(end); return; }
      if (b && Math.abs(b.currentTime - t) > 0.08 && !b.seeking) b.currentTime = t;
      frame = requestAnimationFrame(sync);
    }
    frame = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(frame);
  }, [playing, end]);
  return <>
    <div className="mv-grid">{rows.map((row, i) =>
      <video key={row.id + i} src={row.value.video} muted={i > 0} playsInline preload="metadata"
        aria-label={i ? "版本 B" : "版本 A"} ref={el => { refs.current[i] = el; }}
        onLoadedMetadata={() => {
          const duration = Math.min(...players().map(el => el.duration));
          if (Number.isFinite(duration)) setEnd(duration);
        }} onError={() => { pause(); setError("视频不可用，请切换版本"); }} />)}</div>
    <div className="mv-tools">
      <Button type="button" disabled={!end} onClick={toggle}>{playing ? "暂停" : rows.length > 1 ? "同步播放" : "播放"}</Button>
      <input type="range" aria-label="播放位置" min={0} max={end} step={0.01} value={time} disabled={!end}
        onChange={e => seek(Number(e.target.value))} />
      <small>{time.toFixed(2)} / {end.toFixed(2)} 秒</small>
    </div>
    {error && <p role="alert">{error}</p>}
  </>;
}

function caption(v: Version) {
  return [new Date(v.created).toLocaleString("zh-CN", { hour12: false }), v.evidence?.model,
    v.attempt ? "返工 " + v.attempt : "", v.runId.slice(-5)].filter(Boolean).join(" · ");
}

export function MediaVersions({ request, onRepair, onOpinion, current, pinned, disabled, onAdopt, onSettings, allowAudio, onClose }: {
  onOpinion?: NotifyOpinion;
  onRepair?: (indices: number[]) => void;
  request: object; current?: string; pinned?: string; disabled: boolean;
  onSettings?: (patch: NodeEdit) => void; allowAudio?: boolean;
  onAdopt: (row: Version) => void; onClose: () => void;
}) {
  const [a, setA] = useState(current);
  const [b, setB] = useState<string>();
  const [wipe, setWipe] = useState(false);
  const [percent, setPercent] = useState(50);
  const pages = useInfiniteQuery({
    queryKey: ["media-history", request], initialPageParam: 0, retry: false, gcTime: 0, refetchOnWindowFocus: false,
    queryFn: ({ pageParam }) => history<Page>({ ...request, offset: pageParam }),
    refetchInterval: query => query.state.data?.pages.some(page =>
      page.versions.some(v => v.secondOpinion?.state === "pending")) ? 3000 : false,
    getNextPageParam: (page, _, at) => at + 16 < page.total ? at + 16 : undefined,
  });
  const adopt = useMutation({
    mutationFn: async (revision: string) => {
      const row = await history<Version>({ ...request, revision });
      onAdopt({ ...row, id: revision });
    },
  });
  const all = pages.data?.pages.flatMap(page => page.versions) ?? [];
  const left = all.find(v => v.id === a) ?? all[0];
  const right = all.find(v => v.id === b && v !== left) ?? all.find(v => v !== left);
  const rows = [left, right].filter((v): v is Version => !!v);
  const images = !!left?.value.image;
  const active = all.find(v => v.id === current) ?? (!current ? left : undefined);
  const comparable = active?.frameCandidate && all.filter(v =>
    v.frameCandidate?.basis === active.frameCandidate?.basis);
  const eligible = comparable?.filter(v => v.frameCandidate?.score != null && v.quality?.rating !== "poor"
    && !v.secondOpinion && (!v.repairCheck || v.repairCheck.status === "sample_pass"))
    .sort((v, w) => w.frameCandidate!.score! - v.frameCandidate!.score!) ?? [];
  const suggested = comparable && comparable.length > 1 && eligible[0]?.frameCandidate?.score !== eligible[1]?.frameCandidate?.score
    ? eligible[0] : undefined;
  return <Modal open className="media-versions" title="产物版本" onOpenChange={open => { if (!open && !adopt.isPending) onClose(); }}>
    <div className="mv-body">
      {pages.isPending && <p>读取版本…</p>}
      {pages.error && <p role="alert">{pages.error.message}</p>}
      {!pages.isPending && !pages.error && !left && <p>暂无可用版本。成功生成的图片和视频会保存在这里。</p>}
      {!!left && <>
        <div className="mv-grid">{rows.map((v, i) => <label key={i}>{i ? "B" : "A"}
          <select aria-label={i ? "版本 B" : "版本 A"} value={v.id} onChange={e => {
            const value = e.target.value;
            if (i) { if (value === left.id) setA(v.id); setB(value); }
            else { if (value === right?.id) setB(v.id); setA(value); }
          }}>{all.map(row => <option key={row.id} value={row.id}>{row.id === current ? "当前 · " : ""}{caption(row)}</option>)}</select>
        </label>)}</div>
        <div className="mv-tools">
          {suggested && <Button type="button" onClick={() => {
            setA(suggested.id);
            setB((active?.id === suggested.id ? eligible[1] ?? comparable?.find(v => v !== suggested) : active)?.id);
          }}>查看首选 · {suggested.frameCandidate!.score} 分</Button>}
          {suggested && <small>按已加载的同要求版本比较，采用后生效</small>}
          {images && right && <Button type="button" onClick={() => setWipe(!wipe)}>{wipe ? "并排对比" : "滑动对比"}</Button>}
          {pages.hasNextPage && <Button type="button" disabled={pages.isFetching} onClick={() => void pages.fetchNextPage()}>更早版本</Button>}
          {current && !all.some(v => v.id === current) && <small>当前版本未在已加载列表中</small>}
        </div>
        {!images ? <VideoPair key={rows.map(v => v.id).join()} rows={rows} />
          : wipe && right ? <div className="mv-wipe">
            <img src={right.value.image} alt="右侧 B" />
            <img src={left.value.image} alt="左侧 A" style={{ clipPath: "inset(0 " + (100 - percent) + "% 0 0)" }} />
            <span style={{ left: percent + "%" }} />
            <input type="range" aria-label="拖动比较 A 和 B" min={0} max={100} value={percent} onChange={e => setPercent(+e.target.value)} />
          </div> : <div className="mv-grid">{rows.map((v, i) => <img key={i} src={v.value.image} alt={i ? "版本 B" : "版本 A"} />)}</div>}
        <div className="mv-grid">{rows.map((v, i) => {
          const patch = settingsFor(v.settings, v.type, allowAudio);
          const review = v.value.visualReview ?? v.value.consistencyReview;
          return <section key={v.id}>
            <div className="mv-tools">
              <Button type="button" disabled={disabled || adopt.isPending || pinned === v.id} onClick={() => adopt.mutate(v.id)}>
                {pinned === v.id ? "已固定" : i ? "采用 B" : "采用 A"}</Button>
              {typeof v.seconds === "number" && <small>{v.seconds.toFixed(1)} 秒</small>}
              {typeof v.costCny === "number" && <small>¥{v.costCny.toFixed(3)}</small>}
            </div>
            {v.quality && <VersionFeedback request={request} revision={v.id} initial={v.quality} side={i ? "B" : "A"} />}
            {onSettings && !pinned && !!Object.keys(patch).length && <details>
              <summary>复用生成参数</summary>
              <div className="mq-params">{Object.entries(patch).map(([key, value]) =>
                <span key={key}>{settingNames[key]}　{value === "silent" ? "静音" : value === "auto" ? "自动" : String(value)}</span>)}</div>
              <Button type="button" disabled={disabled || adopt.isPending} onClick={() => onSettings(patch)}>
                仅填入参数</Button>
            </details>}
            {review?.preservation && <small>对比返工原图 · {preservationLabel(review.preservation)}</small>}
            {review && <details><summary>视觉抽检 · {reviewLabel(review)}</summary>
              <small>{review.model}</small>
              {review.preservation && <p>{review.preservation.reason}</p>}
              {review.visionRecovery?.some(item => item.retried) && <small>已重试一次视觉核验</small>}
              {review.error}{review.findings.map((f,j) => <p key={j}>{review.priority?.assessment?.advisories?.length ? "提示 · " : severityLabel(f)}{f.sample} · {f.problem} {f.suggestion}</p>)}</details>}
            <CrossReview key={v.id} notify={onOpinion} repair={current === v.id && !disabled ? onRepair : undefined}
              keep={disabled || adopt.isPending || pinned === v.id ? undefined : () => adopt.mutate(v.id)} version={v} request={request} disabled={disabled} />
            {v.repairCheck && <small>返工复核 · {repairLabel(v.repairCheck)}</small>}
            <GenerationDetails value={v.value} />
          </section>;
        })}</div>
        <ModelQuality request={request} />
        <small>采用后固定此版本，下游保留原产物并提示更新。恢复生成后可重新调整参数。</small>
      </>}
      {adopt.error && <p role="alert">{adopt.error.message}</p>}
    </div>
  </Modal>;
}
