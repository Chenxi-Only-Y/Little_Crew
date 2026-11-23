import { Film, ImageIcon, Play } from "lucide-react";
import { useState } from "react";

export type Media = { image?: string; video?: string; alt: string };

export function MediaPreview({ media, compact = false, eager = false }: {
  media: Media; compact?: boolean; eager?: boolean;
}) {
  const [playing, setPlaying] = useState(false);
  const [failed, setFailed] = useState(false);
  return <div className={`media-preview nodrag nopan ${compact || media.video ? "media-preview--compact" : ""}`}>
    {media.video && playing ? (
      <video src={media.video} poster={media.image} controls autoPlay playsInline preload="metadata"
        onError={() => { setFailed(true); setPlaying(false); }} aria-label={media.alt} />
    ) : (
      <>
        {media.image ? <img src={media.image} alt={media.alt} loading={eager ? "eager" : "lazy"} draggable={false} />
          : <div className="media-empty">{media.video ? <Film size={25} /> : <ImageIcon size={25} />}</div>}
        {media.video && !failed &&
          <button type="button" className="media-play" onClick={event => { event.stopPropagation(); setPlaying(true); }}
            aria-label={`播放${media.alt}`}><Play fill="currentColor" size={16} /></button>}
        {failed && <span className="media-error">视频无法播放</span>}
      </>
    )}
  </div>;
}
