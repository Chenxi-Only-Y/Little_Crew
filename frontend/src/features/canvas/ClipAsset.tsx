import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Scissors } from "lucide-react";
import { updateSeriesAssets, type SeriesAsset } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";

export function ClipAsset({ asset, seriesKey, episode, done, close }: {
  asset: SeriesAsset; seriesKey: string; episode: string; done: (duplicate: boolean) => void; close: () => void;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const [title, setTitle] = useState(asset.title.slice(0, 230) + " · 动作");
  const [duration, setDuration] = useState(0);
  const [range, setRange] = useState([0, 0]);
  const [start, end] = range;
  const valid = start >= 0 && end <= duration && end - start >= .2 && title.trim();
  const [playing, setPlaying] = useState(false);
  const save = useMutation({ mutationFn: () => updateSeriesAssets({ seriesKey, episode, clipId: asset.id, title, start, end }),
    onSuccess: result => done(!!result.duplicate) });
  return <Modal open title="截取动作" description={asset.title} onOpenChange={open => { if (!open && !save.isPending) close(); }}>
    <div className="clip-fields">
      <video ref={video} src={asset.url} controls playsInline preload="metadata" onLoadedMetadata={e => {
        const seconds = Math.floor(e.currentTarget.duration * 100) / 100;
        if (Number.isFinite(seconds)) { setRange([0, seconds]); setDuration(seconds); }
      }} onTimeUpdate={e => { if (playing && e.currentTarget.currentTime >= end) { e.currentTarget.pause(); setPlaying(false); } }} />
      <input aria-label="动作名称" maxLength={240} value={title} onChange={e => setTitle(e.target.value)} />
      {["起点", "终点"].map((label, index) => {
        const update = (v: number) => setRange(index ? [start, v] : [v, end]);
        return <div key={index} className="binding-row">
          <label>{label}（秒） <input aria-label={label} type="number" min={0} max={duration} step={0.01}
            value={Number.isFinite(range[index]) ? range[index] : ""} onChange={e => update(e.target.valueAsNumber)} /></label>
          <button type="button" onClick={() => update(Number((video.current?.currentTime ?? 0).toFixed(2)))}>取当前时间</button>
        </div>;
      })}
      {save.error && <p role="alert">{save.error.message}</p>}
      <div className="form-actions">
        <Button type="button" disabled={!valid} onClick={() => {
          if (video.current) { video.current.currentTime = start; setPlaying(true); void video.current.play(); }
        }}>预览{valid ? " " + (end - start).toFixed(2) + " 秒" : ""}</Button>
        <Button type="button" variant="primary" disabled={!valid || save.isPending} onClick={() => save.mutate()}>
          <Scissors size={15} />{save.isPending ? "截取中…" : "另存为动作片段"}</Button>
      </div>
    </div>
  </Modal>;
}
