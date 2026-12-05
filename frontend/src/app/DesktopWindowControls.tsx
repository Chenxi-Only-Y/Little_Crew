import { Maximize, Minimize, Minus, X } from "lucide-react";
import { useEffect, useState } from "react";

type DesktopAction = "state" | "minimize" | "fullscreen" | "close";
declare global {
  interface Window {
    pywebview?: { api?: { window_action?: (action: DesktopAction) => Promise<boolean> } };
  }
}

export function DesktopWindowControls() {
  const [enabled, setEnabled] = useState(() => !!window.pywebview?.api?.window_action);
  const [fullscreen, setFullscreen] = useState(false);

  function execute(action: DesktopAction) {
    void window.pywebview?.api?.window_action?.(action).then(active => {
      if (action === "fullscreen") setFullscreen(active);
    }).catch(() => { /* The host may already be closing. */ });
  }

  useEffect(() => {
    const onReady = () => {
      const action = window.pywebview?.api?.window_action;
      setEnabled(!!action);
      void action?.("state").then(setFullscreen).catch(() => {});
    };
    window.addEventListener("pywebviewready", onReady);
    onReady();
    return () => window.removeEventListener("pywebviewready", onReady);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const handleFullscreen = (event: KeyboardEvent) => {
      if (event.key !== "F11") return;
      event.preventDefault();
      if (!event.repeat) execute("fullscreen");
    };
    window.addEventListener("keydown", handleFullscreen);
    return () => window.removeEventListener("keydown", handleFullscreen);
  }, [enabled]);

  if (!enabled) return null;
  return <>
    <div className="desktop-drag-strip pywebview-drag-region" aria-hidden="true" />
    <div role="group" aria-label="窗口控制" className="desktop-window-controls">
      <button type="button" aria-label="最小化窗口" title="最小化" onClick={() => execute("minimize")}><Minus size={16} /></button>
      <button type="button" aria-label={fullscreen ? "退出全屏" : "全屏"} title={fullscreen ? "退出全屏" : "全屏"}
        onClick={() => execute("fullscreen")}>{fullscreen ? <Minimize size={15} /> : <Maximize size={15} />}</button>
      <button type="button" aria-label="关闭窗口" title="关闭" onClick={() => execute("close")}><X size={17} /></button>
    </div>
  </>;
}
