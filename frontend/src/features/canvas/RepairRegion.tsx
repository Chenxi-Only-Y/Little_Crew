import { useRef, type PointerEvent } from "react";
import { validRegion, type Region } from "./mediaQuality";
import "./repairRegion.css";

type Props = {
  image: string; region?: Region | null; suggestion?: Region; disabled: boolean;
  onChange: (region: Region | null | undefined) => void;
};

export function RepairRegion({ image, region, suggestion, disabled, onChange }: Props) {
  const drag = useRef<{ id: number; x: number; y: number } | undefined>(undefined);
  function position(e: PointerEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const unit = (n: number) => Math.max(0, Math.min(1000, Math.round(n * 1000)));
    return { x: unit((e.clientX - rect.left) / rect.width), y: unit((e.clientY - rect.top) / rect.height) };
  }
  function move(e: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start || start.id !== e.pointerId || disabled) return;
    const { x, y } = position(e);
    onChange([Math.min(start.x, x), Math.min(start.y, y), Math.max(start.x, x), Math.max(start.y, y)]);
  }
  const local = region !== undefined;
  return <div className="repair-region">
    <div role="group" aria-label="修复范围">
      <button type="button" aria-pressed={!local} disabled={disabled} onClick={() => onChange(undefined)}>整图返工</button>
      <button type="button" aria-pressed={local} disabled={disabled}
        onClick={() => onChange(region ?? suggestion ?? null)}>框选修复</button>
      {local && suggestion && <button type="button" disabled={disabled}
        onClick={() => onChange(suggestion)}>使用建议选区</button>}
    </div>
    {local && <>
      <div className="repair-region-image" onPointerDown={e => {
        if (disabled || !e.isPrimary || e.button !== 0) return;
        if (!e.currentTarget.querySelector("img")?.naturalWidth) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { id: e.pointerId, ...position(e) };
        onChange(null);
      }} onPointerMove={move} onPointerUp={e => {
        if (drag.current?.id === e.pointerId) { move(e); drag.current = undefined; }
      }} onPointerCancel={() => { drag.current = undefined; onChange(null); }}>
        <img draggable={false} src={image} alt="在原图上拖动框选要修改的区域" />
        {region && <i style={{ left: region[0] / 10 + "%", top: region[1] / 10 + "%",
          width: (region[2] - region[0]) / 10 + "%", height: (region[3] - region[1]) / 10 + "%" }} />}
      </div>
      <small aria-live="polite">{!region ? "在原图上拖动，框选要修复的部分。" : !validRegion(region)
        ? "选区宽高至少各占 2%，面积最多占画面 80%。"
        : "原图会作为参考发给模型，按整张出图计费。仅合并框内内容，边缘柔化，框外保持原样。"}</small>
    </>}
  </div>;
}
