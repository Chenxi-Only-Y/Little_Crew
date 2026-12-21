import { useEffect, useRef, useState } from "react";
import { Unplug, X } from "lucide-react";
import { blenderPost } from "../../shared/api/blender";
import type { PrevisLayout, PrevisEdit } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import { applyPrevisEdit } from "../canvas/nodeWorkflow";

type Reply = { session?: string; version: number; phase: string; paused?: boolean;
  edit?: PrevisEdit; image?: string; imageVersion?: number };
type Props = { autoStart?: boolean; layout: PrevisLayout; disabled: boolean; onEdit: (edit: PrevisEdit) => void };
const stop = (session: string) => void blenderPost("live", { action: "stop", session }).catch(() => {});
const fingerprint = (layout: PrevisLayout) => JSON.stringify([layout.shotId, layout.shot, layout.subjects,
  layout.set, layout.placement, layout.referenceImage, layout.motion]);

export function BlenderLive(props: Props) {
  const latest = useRef(props);
  latest.current = props;
  const [active, setActive] = useState(!!props.autoStart);
  const [paused, setPaused] = useState(false);
  const [phase, setPhase] = useState("");
  const [image, setImage] = useState("");
  const [expanded, setExpanded] = useState(!props.autoStart);
  const [error, setError] = useState("");
  const control = useRef("");
  useEffect(() => {
    if (!active) return;
    let session = "", sent = "", version = 0, imageVersion = 0, suspended = false, done = false;
    let timer: ReturnType<typeof setTimeout>;
    async function sync() {
      const { layout, disabled } = latest.current;
      const key = fingerprint(layout);
      const action = !session ? "start" : control.current ||
        (!suspended && !disabled && sent !== key ? "push" : "poll");
      control.current = "";
      const sendLayout = action === "push" || action === "start";
      try {
        const reply = await blenderPost<Reply>("live", { action, session, version, imageVersion,
          ...(sendLayout ? { layout } : {}) });
        if (done) {
          if (reply.session) stop(reply.session);
          return;
        }
        if (reply.session) session = reply.session;
        if (sendLayout) { sent = key; setImage(""); }
        suspended = !!reply.paused;
        setPaused(suspended);
        setPhase(reply.phase);
        if (!suspended && !latest.current.disabled && reply.edit) {
          const current = latest.current.layout;
          if (sent !== fingerprint(current)) throw new Error("两端同时编辑，已断开。请核对两个窗口后重新连接。");
          const patch = reply.edit;
          const shared = current.sharedObjectCount ?? 0;
          if (shared) {
            patch.set = [...(current.set ?? []).slice(0, shared), ...(patch.set ?? []).slice(shared)];
            patch.placement = current.placement;
          }
          sent = fingerprint(applyPrevisEdit(current, patch));
          latest.current.onEdit(patch);
          setImage("");
        }
        if (!suspended && (!reply.edit || !latest.current.disabled)) version = reply.version;
        if (reply.image && reply.imageVersion && version === reply.imageVersion) {
          imageVersion = reply.imageVersion;
          setImage(reply.image);
        }
        timer = setTimeout(sync, 450);
      } catch (e) {
        if (done) return;
        setError(e instanceof Error ? e.message : "Blender 连接中断");
        setActive(false);
      }
    }
    void sync();
    const disconnect = () => {
      done = true;
      clearTimeout(timer);
      if (session) stop(session);
    };
    window.addEventListener("pagehide", disconnect);
    return () => { window.removeEventListener("pagehide", disconnect); disconnect(); };
  }, [active]);

  return <div className="blender-link">
    <Button variant="ghost" disabled={!active && props.disabled} aria-pressed={active} onClick={() => {
      if (active) { setExpanded(!expanded); return; }
      control.current = "";
      setPaused(false); setImage(""); setError(""); setExpanded(true); setPhase("正在启动 Blender"); setActive(true);
    }}><Unplug size={14} />{active ? paused ? "已暂停" : "实时预演" : "连接 Blender"}</Button>
    {(error || (active && expanded)) && <section className="blender-monitor">
      <div><strong aria-live="polite">{error || (paused ? "已暂停同步" : phase)}</strong>
        <Button variant="ghost" aria-label="收起监视器" onClick={() => { setError(""); setExpanded(false); }}><X size={14} /></Button>
      </div>
      {active && <>
        {image && <img src={"data:image/jpeg;base64," + image} alt="Blender 机位快照" />}
        <small>在 Blender 第 1 帧的物体模式调整相机、人物路径和道具。断开后可继续在 Blender 编辑。</small>
        <div><Button variant="ghost" onClick={() => { control.current = paused ? "resume" : "pause"; }}>
          {paused ? "继续同步" : "暂停同步"}</Button>
          <Button variant="ghost" onClick={() => setActive(false)}>断开连接</Button></div>
      </>}
    </section>}
  </div>;
}
