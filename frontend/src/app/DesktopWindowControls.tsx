import { Copy, Minus, Square, X } from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent } from "react";

type DesktopAction = "state" | "minimize" | "maximize" | "close";
declare global {
  interface Window {
    pywebview?: { api?: {
      window_action?: (action: DesktopAction) => Promise<boolean>;
      drag_window?: (x: number, y: number, anchor: number, offset: number) => Promise<void>;
    } };
  }
}

function execute(action: DesktopAction) {
  return window.pywebview?.api?.window_action?.(action).catch(() => undefined);
}

type Drag = { id: number; x: number; y: number; anchor: number; offset: number; moved: boolean };

export function DesktopDragStrip() {
  const drag = useRef<Drag | undefined>(undefined);
  const pending = useRef<[number, number, number, number] | undefined>(undefined);
  const sending = useRef(false);

  // Only the newest absolute position matters while a WebView call is in flight.
  async function flush() {
    if (sending.current) return;
    sending.current = true;
    try {
      while (pending.current) {
        const next = pending.current;
        pending.current = undefined;
        await window.pywebview?.api?.drag_window?.(...next);
      }
    } catch {
      drag.current = undefined;
    } finally {
      sending.current = false;
    }
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start || start.id !== event.pointerId) return;
    if (!start.moved && Math.hypot(event.screenX - start.x, event.screenY - start.y) < 4) return;
    start.moved = true;
    pending.current = [event.screenX, event.screenY, start.anchor, start.offset];
    void flush();
  }

  return <div className="desktop-drag-strip" aria-hidden="true"
    onPointerDown={event => {
      if (event.button !== 0 || !event.isPrimary) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { id: event.pointerId, x: event.screenX, y: event.screenY, moved: false,
        anchor: event.clientX / window.innerWidth, offset: event.clientY };
    }}
    onPointerMove={move}
    onLostPointerCapture={() => { drag.current = undefined; }}
    onPointerCancel={() => { drag.current = undefined; }}
    onPointerUp={event => { move(event); drag.current = undefined; }}
    onDoubleClick={() => void execute("maximize")} />;
}

export function DesktopWindowControls() {
  const [enabled, setEnabled] = useState(() => !!window.pywebview?.api?.window_action);
  const [maximized, setMaximized] = useState(false);

  useEffect(() => {
    let revision = 0;
    function sync() {
      const request = ++revision;
      setEnabled(!!window.pywebview?.api?.window_action);
      void execute("state")?.then(active => {
        if (request === revision && active !== undefined) setMaximized(active);
      });
    }
    function handleKey(event: KeyboardEvent) {
      if (event.key !== "F11" || !window.pywebview?.api?.window_action) return;
      event.preventDefault();
      if (!event.repeat) void execute("maximize");
    }
    window.addEventListener("pywebviewready", sync);
    window.addEventListener("resize", sync);
    window.addEventListener("keydown", handleKey);
    sync();
    return () => {
      ++revision;
      window.removeEventListener("pywebviewready", sync);
      window.removeEventListener("resize", sync);
      window.removeEventListener("keydown", handleKey);
    };
  }, []);

  if (!enabled) return null;
  const label = maximized ? "还原窗口" : "最大化窗口";
  return <>
    <DesktopDragStrip />
    <div role="group" aria-label="窗口控制" className="desktop-window-controls">
      <button type="button" aria-label="最小化窗口" title="最小化" onClick={() => void execute("minimize")}><Minus size={16} /></button>
      <button type="button" aria-label={label} title={label}
        onClick={() => void execute("maximize")}>{maximized ? <Copy size={15} /> : <Square size={15} />}</button>
      <button type="button" aria-label="关闭窗口" title="关闭" onClick={() => void execute("close")}><X size={17} /></button>
    </div>
  </>;
}
