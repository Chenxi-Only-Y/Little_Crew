import { Film, ImageIcon, Pause, Play } from "lucide-react";
import { useRef, useState, type CSSProperties } from "react";

export type Media = { image?: string; video?: string; alt: string };

function InlinePlayer({ media, onError }: { media: Media; onError: () => void }) {
  const video = useRef<HTMLVideoElement>(null);
  const [paused, setPaused] = useState(true);
  const [duration, setDuration] = useState(0);
  const [time, setTime] = useState(0);
  const progress = duration > 0 ? Math.min(time, duration) / duration * 100 : 0;

  return <>
    <video ref={video} src={media.video} poster={media.image} autoPlay playsInline preload="metadata"
      aria-label={media.alt} onError={onError}
      onPlay={() => setPaused(false)} onPause={() => setPaused(true)} onEnded={() => setPaused(true)}
      onDurationChange={event => {
        const seconds = event.currentTarget.duration;
        setDuration(Number.isFinite(seconds) ? seconds : 0);
      }} onTimeUpdate={event => setTime(event.currentTarget.currentTime)} />
    <div className="media-inline-controls" role="group" aria-label="视频播放控制"
      onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
      <button type="button" aria-label={paused ? "播放视频" : "暂停视频"} onClick={() => {
        const player = video.current;
        if (!player) return;
        if (player.paused) void player.play().catch(() => setPaused(true));
        else player.pause();
      }}>{paused ? <Play size={11} fill="currentColor" /> : <Pause size={11} fill="currentColor" />}</button>
      <input type="range" min={0} max={duration} step={0.01} value={Math.min(time, duration)} disabled={!duration}
        aria-label="播放进度" style={{ "--media-progress": `${progress}%` } as CSSProperties}
        onChange={event => {
          if (!video.current) return;
          video.current.currentTime = event.currentTarget.valueAsNumber;
          setTime(video.current.currentTime);
        }} />
    </div>
  </>;
}

export function MediaPreview({ media, compact = false, eager = false, inlineControls = false, fitContent = false }: {
  media: Media; compact?: boolean; eager?: boolean; inlineControls?: boolean; fitContent?: boolean;
}) {
  const [playing, setPlaying] = useState(false);
  const [failed, setFailed] = useState(false);
  const fail = () => { setFailed(true); setPlaying(false); };
  return <div className={`media-preview nodrag nopan ${compact || media.video ? "media-preview--compact" : ""}${inlineControls ? " media-preview--inline-controls" : ""}${fitContent ? " media-preview--fit-content" : ""}`}>
    {media.video && playing ? inlineControls ? <InlinePlayer media={media} onError={fail} />
      : <video src={media.video} poster={media.image} controls autoPlay playsInline preload="metadata"
          onError={fail} aria-label={media.alt} /> : (
      <>
        {media.image ? <img src={media.image} alt={media.alt} loading={eager ? "eager" : "lazy"} draggable={false} />
          : fitContent && media.video && !failed ? <video src={media.video} preload="metadata" playsInline
            aria-label={media.alt} onError={fail} />
          : <div className="media-empty">{media.video ? <Film size={25} /> : <ImageIcon size={25} />}</div>}
        {media.video && !failed &&
          <button type="button" className="media-play" onClick={event => { event.stopPropagation(); setPlaying(true); }}
            aria-label={`播放${media.alt}`}><Play fill="currentColor" size={16} /></button>}
        {failed && <span className="media-error">视频无法播放</span>}
      </>
    )}
  </div>;
}
