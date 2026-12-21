import { useEffect, useRef, useState } from "react";
import { Play, Scissors, StepBack, StepForward } from "lucide-react";
import { mediaSizeError, type CanvasModelChoice, type MotionReference } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import "./motionClip.css";

const scopes = { performance: "动作与节奏", action: "只借动作", timing: "只借节奏" };
const stamp = (ms: number) => Number((ms / 1000).toFixed(3));

export function MotionSummary({ value, change, disabled }: {
  value: MotionReference; change: (next: MotionReference) => void; disabled: boolean;
}) {
  return <div className="motion-summary">
    <small>原片 {stamp(value.startMs)}–{stamp(value.endMs)} 秒
      {value.beatMs != null && ` · 片段落点 ${stamp(value.beatMs - value.startMs)} 秒`}</small>
    <Scope value={value.mode} disabled={disabled} change={mode => change({ ...value, mode })} />
  </div>;
}

function Scope({ value, change, disabled }: {
  value: MotionReference["mode"]; change: (mode: MotionReference["mode"]) => void; disabled: boolean;
}) {
  return <div className="motion-scope" role="group" aria-label="动作取材">
    {(Object.keys(scopes) as MotionReference["mode"][]).map(mode =>
      <button type="button" key={mode} aria-pressed={mode === value} disabled={disabled}
        onClick={() => change(mode)}>{scopes[mode]}</button>)}
  </div>;
}

export function MotionClip({ models, model, disabled, onApply }: {
  models: CanvasModelChoice[]; model?: string; disabled: boolean;
  onApply: (file: File, motion: MotionReference, model: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File>();
  const sizeError = file && mediaSizeError(file, "video");
  return <>
    <Button variant="ghost" type="button" disabled={disabled} onClick={() => input.current?.click()}>
      <Scissors size={15} />动作参考
    </Button>
    <input hidden ref={input} type="file" accept=".mov,.mp4,video/mp4,video/quicktime" aria-label="选择动作参考视频"
      onChange={event => { setFile(event.target.files?.[0]); event.target.value = ""; }} />
    {file && <Modal open title="动作参考" className="motion-dialog" onOpenChange={open => { if (!open) setFile(undefined); }}>
      {sizeError ? <p role="alert">{sizeError}</p>
        : <ClipEditor file={file} models={models} initialModel={model} disabled={disabled}
          apply={(clip, id) => { onApply(file, clip, id); setFile(undefined); }} />}
    </Modal>}
  </>;
}

function ClipEditor({ file, models, initialModel, disabled, apply }: {
  file: File; models: CanvasModelChoice[]; initialModel?: string; disabled: boolean;
  apply: (clip: MotionReference, model: string) => void;
}) {
  const ref = useRef<HTMLVideoElement>(null);
  const [model, setModel] = useState(models.find(m => m.id === initialModel && m.configured !== false)?.id ?? "");
  const [length, setLength] = useState(0);
  const [startMs, setStart] = useState(0);
  const [endMs, setEnd] = useState(0);
  const [beatMs, setBeat] = useState<number>();
  const [mode, setMode] = useState<MotionReference["mode"]>("performance");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(false);
  const [cursor, setCursor] = useState(0);
  useEffect(() => {
    const element = ref.current!;
    const url = URL.createObjectURL(file);
    element.src = url;
    return () => { element.pause(); URL.revokeObjectURL(url); };
  }, [file]);
  useEffect(() => {
    if (!preview) return;
    const video = ref.current!;
    let frame = 0;
    function tick() {
      if (video.currentTime * 1000 >= endMs) { video.pause(); setPreview(false); }
      else frame = requestAnimationFrame(tick);
    }
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [preview, endMs]);
  function position() {
    const video = ref.current!;
    video.pause();
    return Math.round(video.currentTime * 1000);
  }
  function step(direction: number) {
    // The delivered motion reference has a 24 fps timebase, irrespective of source fps.
    const video = ref.current!;
    video.pause();
    video.currentTime = Math.max(0, Math.min(video.duration, video.currentTime + direction / 24));
  }
  const duration = endMs - startMs;
  const issue = error || (!length ? "" : duration < 2000 || duration > 15000 || startMs < 0 || endMs > length
    ? "请在原片内选择 2–15 秒连续动作。"
    : beatMs != null && (beatMs < startMs || beatMs >= endMs) ? "落点在片段外，请重新标记或清除。" : "");
  const validModel = models.some(m => m.id === model && m.configured !== false);
  return <div className="motion-editor">
    <video ref={ref} muted playsInline controls aria-label="动作原片"
      onTimeUpdate={e => setCursor(Math.round(e.currentTarget.currentTime * 1000))}
      onSeeked={e => setCursor(Math.round(e.currentTarget.currentTime * 1000))}
      onPause={() => setPreview(false)}
      onError={() => setError("无法预览原片，请选用可播放的 MP4 或 MOV。")}
      onLoadedMetadata={e => {
        const ms = Math.round(e.currentTarget.duration * 1000);
        if (!Number.isFinite(ms) || !ms) return setError("无法读取视频时长。");
        setLength(ms); setEnd(Math.min(ms, 15000));
      }} />
    <div className="motion-steps">
      <Button type="button" variant="ghost" disabled={!length} aria-label="后退 1/24 秒" onClick={() => step(-1)}>
        <StepBack size={14} />
      </Button>
      <output>{(cursor / 1000).toFixed(3)} s</output>
      <Button type="button" variant="ghost" disabled={!length} aria-label="前进 1/24 秒" onClick={() => step(1)}>
        <StepForward size={14} />
      </Button>
    </div>
    <div className="motion-marks">
      {([["入点", startMs, setStart], ["出点", endMs, setEnd]] as const).map(([name, value, change]) =>
        <div key={name}>
          <button type="button" disabled={!length} onClick={() => change(position())}>设为{name}</button>
          <input type="number" min={0} max={stamp(length)} step={0.001} aria-label={name + "（秒）"}
            value={stamp(value)} onChange={event => change(Math.round(Number(event.target.value) * 1000))} />
        </div>)}
      <div>
        <button type="button" disabled={!length} onClick={() => setBeat(position())}>标记落点</button>
        <button type="button" disabled={beatMs == null} onClick={() => setBeat(undefined)}>
          {beatMs == null ? "可选" : `${stamp(beatMs)} s · 清除`}</button>
      </div>
    </div>
    {issue && <small role="alert">{issue}</small>}
    <div className="motion-row">
      <Button type="button" variant="ghost" disabled={!length || !!issue} onClick={() => {
        const video = ref.current!;
        video.currentTime = startMs / 1000;
        setPreview(true); void video.play().catch(() => setPreview(false));
      }}><Play size={14} />试看 {stamp(Math.max(0, duration))} 秒</Button>
      <Scope value={mode} change={setMode} disabled={disabled} />
    </div>
    <small>选取 2–15 秒，生成时仅发送无声选段。人物、环境与机位沿用本镜。落点对齐分镜关键拍，没有唯一关键拍时按时长比例换算。</small>
    <div className="motion-row">
      <select aria-label="参考视频模型" value={model} onChange={event => setModel(event.target.value)}>
        <option value="">选择参考视频模型</option>
        {models.map(m => <option key={m.id} value={m.id} disabled={m.configured === false}>
          {m.title}{m.configured === false ? " · 未配置" : ""}</option>)}
      </select>
      <Button type="button" disabled={disabled || !!issue || !validModel || !length}
        onClick={() => apply({ startMs, endMs, beatMs, mode }, model)}>使用片段</Button>
    </div>
    {!models.some(m => m.configured !== false) && <small role="status">请在设置中配置支持参考视频的模型。有图片输入时还需支持图生视频。</small>}
  </div>;
}
