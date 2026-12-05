import * as Dialog from "@radix-ui/react-dialog";
import { Boxes, Clapperboard, FileText, Image, Music, Plus, ShieldCheck, Video, Waves, X } from "lucide-react";
import { useLayoutEffect, useState } from "react";
import type { Position } from "../../shared/workspace";

const icons = { text: FileText, image: Image, video: Video, voice: Waves, music: Music, previs: Boxes,
  compose: Clapperboard, review: ShieldCheck };
export type EngineOption = { id: string; title: string };

export function EnginePicker({ anchor, source, engines, onClose, onCreate }: {
  anchor: Position; source?: string; engines: EngineOption[];
  onClose: () => void; onCreate: (engine: string) => void;
}) {
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!panel) return;
    const position = () => {
      const { width, height } = panel.getBoundingClientRect();
      const left = anchor.x + width + 20 <= window.innerWidth ? anchor.x + 8 : anchor.x - width - 8;
      panel.style.left = Math.max(12, Math.min(left, window.innerWidth - width - 12)) + "px";
      panel.style.top = Math.max(12, Math.min(anchor.y + 6, window.innerHeight - height - 12)) + "px";
    };
    position();
    const resize = new ResizeObserver(position);
    resize.observe(panel);
    window.addEventListener("resize", position);
    return () => { resize.disconnect(); window.removeEventListener("resize", position); };
  }, [anchor, panel]);

  return <Dialog.Root open modal={false} onOpenChange={open => { if (!open) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Content className="engine-popover" ref={setPanel}
        onCloseAutoFocus={event => event.preventDefault()} aria-describedby={undefined}>
        <header className="engine-popover-head">
          <div><Dialog.Title>{source ? "添加下游引擎" : "新建引擎"}</Dialog.Title>
            {source && <small>{source}</small>}</div>
          <Dialog.Close className="engine-popover-close" type="button" aria-label="关闭引擎选择"><X size={15} /></Dialog.Close>
        </header>
        {engines.length ? <div className="engine-picker-grid" role="group" aria-label="选择引擎">
          {engines.map(entry => {
            const Icon = icons[entry.id as keyof typeof icons];
            return <button key={entry.id} type="button" aria-label={entry.title + "引擎"} onClick={() => onCreate(entry.id)}>
              <Icon size={17} /><span>{entry.title}</span><Plus size={13} className="engine-picker-add" />
            </button>;
          })}
        </div> : <p className="engine-popover-note">当前产物没有可接的下游引擎。</p>}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
