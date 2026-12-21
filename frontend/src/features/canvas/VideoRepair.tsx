import { useState } from "react";
import type { VideoGuidance } from "../../shared/api/client";
import type { VisualReview } from "./engineControls";

const routes = { note: "创作建议", inspect: "待核对", retake: "单镜重拍", reference: "参考素材",
  storyboard: "分镜师", audio: "对白剪辑", compare: "版本对照", edit: "剪辑" };

export function VideoRepair({ hints, video, report, onRepair, locate, reviewReady }: {
  hints: VideoGuidance[]; video?: string; report?: VisualReview; reviewReady: boolean;
  onRepair?: (index: number) => void; locate: Partial<Record<VideoGuidance["route"], () => void>>;
}) {
  const [playing, setPlaying] = useState<number>();
  const canPlay = video && /^\/v1\/workflow-media\/[0-9a-f]{32}\.mp4$/.test(video);
  return <details className="node-handoff" open={hints.some(h => h.route !== "note")}>
    <summary>镜头检查 · {hints.length} 项</summary>
    <div>{hints.map((hint, pos) => {
      const { startSec, endSec, index, route } = hint;
      const finding = index !== undefined ? report?.findings[index] : undefined;
      const timed = startSec !== undefined && endSec !== undefined && startSec >= 0 && endSec > startSec;
      return <div className="crew-return" key={pos}>
        <strong>{hint.label} · {routes[route]}{timed && ` · ${startSec}–${endSec} 秒`}</strong>
        {finding && <span>{finding.problem}</span>}
        {finding?.evidence && <small>{finding.evidence}</small>}
        <span>{hint.action}</span>
        {timed && canPlay && <button type="button" onClick={() => setPlaying(playing === pos ? undefined : pos)}>
          {playing === pos ? "收起原片" : "回看该时段"}</button>}
        {timed && canPlay && playing === pos &&
          <video controls preload="metadata" style={{ width: "100%" }} src={video + "#t=" + Math.max(0, startSec - .35)} />}
        {locate[route] && <button type="button" onClick={locate[route]}>定位{route === "reference" ? "参考节点" : "镜头表"}</button>}
        {route === "retake" && finding && index !== undefined && onRepair &&
          (reviewReady ? <button type="button" onClick={() => onRepair(index)}>预览单镜重拍</button>
            : <small>请先选用原视觉抽检模型并启用抽检。</small>)}
      </div>;
    })}</div>
  </details>;
}
