import { useState } from "react";
import type { CharacterComparison, VisualReview } from "./engineControls";
import { categories, validRegion } from "./mediaQuality";
import { Button } from "../../shared/ui/primitives";
import "./frameInspection.css";

type Props = {
  image: string; report: VisualReview; other?: Partial<VisualReview>;
  onRepair?: (indices: number[]) => void; onKeep?: () => void;
};

function Track({ name, value }: { name: string; value: CharacterComparison["actors"][number]["identity"] }) {
  const score = value.score == null ? "证据不足" : value.score + " 分";
  return <div className="fi-track">
    <span>{name}<small>{value.same.length > 0 && "相符 · " + value.same.join("、")}</small>
      {value.diff.length > 0 && <small>差异 · {value.diff.join("、")}</small>}</span>
    <strong>{score}</strong>
  </div>;
}

function CharacterEvidence({ data, local, select }: {
  data: CharacterComparison; local?: VisualReview["faceRatios"]; select: (index: number) => void;
}) {
  return <details className="fi-score fi-character">
    <summary>人物与画风对照{data.hold.length > 0 ? " · 待核实" : ""}</summary>
    {data.actors.map(a => <section key={a.name}>
      <div><b>{a.name} · {a.view}</b>
        <button type="button" onClick={() => select(a.ref - 2)}>对照图 {a.ref}</button></div>
      <Track name="人物身份" value={a.identity} />
      <Track name="造型连续性" value={a.wardrobe} />
      <small>{a.note}</small>
    </section>)}
    {data.style && <section><Track name="画风一致性" value={data.style} /><small>{data.style.note}</small></section>}
    {data.hold.map(reason => <p key={reason}>{reason}</p>)}
    {local && <section>
      <small>本地测量 · {local.summary}</small>
      {local.ratios?.map(v => <div key={v.label}><span>{v.label}</span>
        <span>本镜 {v.frame}% · 参考 {v.reference}%</span></div>)}
    </section>}
    <small>仅按可见特征加权。分项分数和本地测量供核对，不重复计入成片评分。</small>
  </details>;
}

export function FrameInspection({ image, report, other, onRepair, onKeep }: Props) {
  const [selected, setSelected] = useState<number[]>([]);
  const [reference, setReference] = useState(0);
  const [alternate, setAlternate] = useState(false);
  other ??= report.secondOpinion;
  const review = alternate && other ? other : report;
  const [showPose, setShowPose] = useState(false);
  const proof = !alternate ? report.priority?.assessment?.evidenceCheck : undefined;
  const arms = (proof?.facts ?? []).flatMap(f => [f.arm, f.otherArm]).filter(points => points?.length === 3);
  const cues = review.localGeometry?.composition;
  const pixels = review.pixelGeometry;
  const diag = review.reviewDiagnostics;
  const [left, top, right, bottom] = pixels?.viewport ?? review.localGeometry?.viewport ?? [0,0,1000,1000];
  const drawable = !!(arms.length || pixels?.lines.length || cues?.crossings?.length || Object.keys(cues?.points ?? {}).length);
  const stages: Record<string, string> = { request: "读取与调用", decode: "回复解析", schema: "字段校验", evidence: "证据核对" };
  const rows = review.findings ?? [];
  const assessment = report.priority?.assessment;
  const rating = assessment?.rating;
  const partial = rating?.score == null ? assessment?.partialBreakdown : undefined;
  const relationNote = (i: number) => alternate ? undefined : assessment?.relationNotes?.[i];
  const tips = !alternate && assessment?.advisories?.length ? assessment.advisories : undefined;
  const blockers = !alternate && assessment?.blockers?.length ? assessment.blockers : undefined;
  const rule = report.contract?.scoring;
  const refs = report.inputs?.images.slice(1).filter(r => /^[a-f0-9]{32}\.(png|jpg|webp)$/.test(r.file)) ?? [];
  const ref = refs[reference];
  const blocked = !!tips || !!report.error || !!report.samplingIssues?.length || report.geometry?.state === "conflict"
    || report.geometry?.state === "unknown";
  const needsVideo = (i: number) => !alternate && assessment?.motionReview?.includes(i);
  const canSelect = (i: number) => !blocked && !proof?.conflicts.length && !needsVideo(i) && !relationNote(i) && !assessment?.blockedZoom?.[i] && !alternate && onRepair && ["reject", "revise"].includes(report.verdict)
    && rows[i]?.sample === "待审镜头首帧" && rows[i].severity !== "uncertain"
    && (assessment?.levels[i] !== "U" || rows[i].visibility === "visible")
    && rows[i].visibility !== "hidden" && rows[i].visibility !== "unknown" && rows[i].impact !== "U";
  function toggle(i: number) {
    setSelected(s => s.includes(i) ? s.filter(j => j !== i) : [...s, i].sort((a,b) => a-b));
  }
  return <section className="frame-inspect" aria-label="逐镜核对">
    <div className="fi-actions">
      {other && <><button type="button" aria-pressed={!alternate} onClick={() => setAlternate(false)}>主审</button>
        <button type="button" aria-pressed={alternate} onClick={() => setAlternate(true)}>独立复核</button></>}
      <small>{review.model}</small>
      {ref && <select value={reference} aria-label="对照素材" onChange={e => setReference(Number(e.target.value))}>
        {refs.map((r,i) => <option key={r.file + i} value={i}>{r.label === "返工原图" ? r.label : report.contract?.references[i] || r.label}</option>)}
      </select>}
    </div>
    {tips && <div className="fi-decision" role="status">
      <strong>保留原图，继续制作</strong>
      <span>{tips.join(" · ")}</span>
      <small>以下意见仅供参考，不会自动返工。</small>
    </div>}
    {blockers && <div className="fi-decision fi-decision--hold" role="status">
      <strong>暂缓制作，请核对首帧</strong>
      {blockers.map(text => <span key={text}>{text}</span>)}
    </div>}
    {proof && <details className="fi-score" open={!!proof.conflicts.length}>
      <summary>持物证据 · 可辨 {proof.covered}/{proof.total}</summary>
      {proof.facts.map(f => <p key={f.target}>{f.character} · {f.prop} · {
        ({left: "左手", right: "右手", both: "双手", unknown: "手别无法确认"})[f.hand]}
        {f.tipSide && f.tipSide !== "unknown" && (f.tipSide === "left" ? " · 端点朝左" : " · 端点朝右")}
        {diag?.observations?.[f.target - 1] && diag.observations[f.target - 1] !== "visible" && f.hand === "unknown" &&
          <small> · {({missing: "未返回持物记录", unbound: "图号或目标编号未匹配", duplicate: "重复记录",
            occluded: "手臂被遮挡", incomplete: "手臂或接触依据不全"} as Record<string, string>)[diag.observations[f.target - 1]]}</small>}
        {f.evidence && <small>　{f.evidence}</small>}</p>)}
      {!tips && proof.notes.map((note, i) => <p key={i}>{note}</p>)}
    </details>}
    {review.characterComparison && <CharacterEvidence data={review.characterComparison}
      local={report.faceRatios} select={setReference} />}
    {!alternate && rating && rule && <details className="fi-score">
      <summary>{rule.label} · {partial?.length ? `仅有 ${partial.length} 项参考，无总分` : rating.score == null ? "证据不足，未评分" : rating.score + " 分"}
        {report.contract?.releasePolicy ? " · 参考评分" : " · 通过线 " + rule.threshold + " 分"}</summary>
      {rating.score != null && !tips && !blockers && <p>{rating.band} · {report.priority?.label}</p>}
      {rating.reasons.length > 0 && <p>{rating.reasons.join(" · ")}</p>}
      {(partial ?? rating.breakdown).map(item => <div key={item.key}>
        <span>{item.label}{item.finding != null && <small> · 问题 {item.finding + 1}</small>}</span>
        <span>{item.weight - item.loss} / {item.weight}</span>
      </div>)}
      <small>{partial?.length ? "仅列出有可见依据的扣分项。其余项未计分，不计入通过率。" : "按主审证据评分，同一维度取最高扣分。硬性要求优先于分数，仅用于首帧制作。"}</small>
    </details>}
    {diag && (diag.code !== "ok" || diag.localConflict) && <details className="fi-score">
      <summary>{tips ? "观测说明" : "待核实"} · {diag.localConflict ? "本地测量冲突" : stages[diag.stage] ?? "审片"}</summary>
      <p>{review.error || "关键证据不足，请核对下方意见。"}</p>
      <small>{[diag.code, diag.field, diag.kind, diag.httpStatus, diag.responseHash?.slice(0,12)].filter(Boolean).join(" · ")}</small>
    </details>}
    {review.geometry && <small>视觉模型观测 · {review.geometry.summary}
      {review.geometry.state === "conflict" && (tips ? " · 观测有分歧" : " · 与抽检意见不一致，请复核")}
    </small>}
    {review.localGeometry && <small>本地检测 · {review.localGeometry.summary}</small>}
    {pixels && <small>像素测量 · {pixels.summary}</small>}
    {review.pixelGeometryUnavailable && <small>竖边测量不可用</small>}
    {(cues || drawable) && <div className="fi-actions">
      {drawable && <button type="button" aria-pressed={showPose}
        onClick={() => setShowPose(v => !v)}>{showPose ? "隐藏测量" : "查看测量"}</button>}
      {!!arms.length && <small>虚线为模型标注的肩、肘、腕，供对照原图。</small>}
      <small>{cues?.notes.join(" · ")}</small>
    </div>}
    <div className="fi-images">
      <div className="fi-frame"><img src={image} alt="当前版本首帧" />
        {showPose && drawable && <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden="true"
          style={{position:"absolute", inset:0, width:"100%", height:"100%", pointerEvents:"none"}}>
          <g transform={`translate(${left} ${top}) scale(${(right-left)/1000} ${(bottom-top)/1000})`}>
          {pixels?.lines.map(x => <line key={"bar"+x} x1={x*1000/pixels.width} x2={x*1000/pixels.width}
            y1={160} y2={840} stroke="#ffca62" strokeWidth={3} />)}
          {cues?.crossings?.map(([x1,y1,x2,y2],i) => <line key={i} x1={x1} y1={y1} x2={x2} y2={y2}
            stroke="#ffca62" strokeWidth={4} />)}
          {[...Object.values(cues?.points ?? {}), ...(review.localGeometry?.irises ?? [])].map(([x,y],i) =>
            <circle key={i} cx={x} cy={y} r={9} fill="#64ffe4" stroke="#112d36" strokeWidth={3}/>)}
          </g>
          {arms.map((points,i) => <g key={i} stroke="#fcd073">
            <polyline fill="none" strokeDasharray="10 7" strokeWidth={5}
              points={points.map(p => p.join(",")).join(" ")} />
            {points.map(([x,y],j) => <circle key={j} cx={x} cy={y} r={j === 2 ? 10 : 7}
              strokeWidth={3} fill="#352818" />)}
          </g>)}
        </svg>}
        {rows.map(({region, problem}, i) => region && validRegion(region) && <button type="button" key={i}
          className="fi-mark" aria-label={"定位问题 " + (i+1)} title={problem}
          aria-pressed={!alternate && selected.includes(i)} disabled={!canSelect(i)} onClick={() => toggle(i)}
          style={{left: region[0]/10+"%", top: region[1]/10+"%", width: (region[2]-region[0])/10+"%", height: (region[3]-region[1])/10+"%"}}>
          <span>{i+1}</span></button>)}
      </div>
      {ref && <img src={"/v1/workflow-media/" + ref.file} alt={ref.label} />}
    </div>
    {rows.map((row, i) => <button type="button" key={i} className="fi-issue" disabled={!canSelect(i)}
      aria-pressed={!alternate && selected.includes(i)} onClick={() => toggle(i)}>
      <strong>{i+1} · {relationNote(i) ? "仅供参考" : needsVideo(i) ? "待视频核对" : (!alternate && assessment?.levels[i]) || row.impact || ""} {categories[row.category ?? ""] ?? row.sample}</strong>
      {row.problem}
      {(row.area || row.evidence) && <small>{[row.area, row.evidence].filter(Boolean).join(" · ")}</small>}
      {relationNote(i) ? <small>{relationNote(i)}，不据此返工。</small> : needsVideo(i) ? <small>单张首帧无法确认运动方向或时序，保留此意见供视频审查。</small>
        : !alternate && assessment?.blockedZoom?.[i]
        ? <small>暂不调整景别 · {assessment.blockedZoom[i]}</small>
        : row.suggestion && <small>{row.suggestion}</small>}
    </button>)}
    {!!review.cropObservations?.length && <details>
      <summary>画外观察 · {review.cropObservations.length} 项，不参与返工</summary>
      {review.cropObservations.map((row, i) => <p key={i}>{row.problem}</p>)}
    </details>}
    {!alternate && assessment?.repairBlocked && !assessment.blockedZoom &&
      <small role="status">暂停自动返工 · {assessment.repairBlocked}</small>}
    {!tips && !!rows.length && review.error && <small role="status">{review.error}</small>}
    {!tips && !blockers && !rows.length && (!review.cropObservations?.length || review.error) && <small>{review.error || (review.verdict === "pass" ? "未发现问题" : "没有可定位的意见")}</small>}
    {onRepair && !alternate && selected.length > 0 && assessment?.action === "inspect" &&
      <small>此项尚无一致结论。请对照原图人工核实，确认后按你的选择返工。</small>}
    {onRepair && !alternate && !!rows.length && <div className="fi-actions">
      {onKeep && <Button type="button" variant="ghost" onClick={onKeep}>保留原图</Button>}
      <Button type="button" disabled={!selected.length || !selected.every(canSelect)} onClick={() => onRepair(selected)}>
        {selected.length > 1 ? "合并 " + selected.length + " 项返工" : "返工所选问题"}</Button>
      <small>{selected.length > 1 ? "整图生成一次，保留原版" : "选中一项可框选修复，提交前确认"}</small>
    </div>}
  </section>;
}
