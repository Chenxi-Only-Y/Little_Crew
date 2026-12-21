import { AudioLines, FileText, ImageIcon, LocateFixed, Video } from "lucide-react";
import type { Board } from "../../shared/workspace";
import { upstreamReferences } from "./engineLinks";

const icons = { 图片: ImageIcon, 视频: Video, 音频: AudioLines, 文本: FileText };

export function UpstreamReferences({ board, target, running, preview, locate }: {
  board: Board; target: string; running: ReadonlySet<string>;
  preview: (id: string) => void; locate: (id: string) => void;
}) {
  const sources = upstreamReferences(board, target, running);
  if (!sources.length) return null;
  return <div className="engine-input-section" role="group" aria-label="上游参考">
    <span className="engine-section-title">上游参考</span>
    <div className="engine-upstream-list">
      {sources.map(({ id, title, kind, image, pending, subtitle }) => {
        const Icon = pending ? LocateFixed : icons[kind];
        const action = pending ? "定位" : "预览";
        return <button type="button" key={id} className="engine-upstream-source" data-pending={!!pending}
          aria-label={`${action}${title} · ${subtitle}`} title={`${action}${title} · ${subtitle}`}
          onClick={() => pending ? locate(id) : preview(id)}>
          {image ? <img src={image} alt="" loading="lazy" draggable={false} /> : <Icon size={17} aria-hidden="true" />}
          <span>{title}</span>
          <span>{subtitle}</span>
        </button>;
      })}
    </div>
  </div>;
}
