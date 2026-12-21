import { CharacterMark, ticker, onReducedMotionChange, prefersReducedMotion, type CharacterHandle, type CharacterState } from "@aora-bot/react";
import { useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { useCompanionTurn } from "./useCompanionTurn";
import "./directorCompanion.css";

export function DirectorCompanion({ awake, expression, onWake }: { awake: boolean; expression?: CharacterState; onWake: () => void }) {
  const inkId = "xiaodao-ink-" + useId();
  const reducedMotion = useSyncExternalStore(onReducedMotionChange, prefersReducedMotion, () => true);
  const character = useRef<CharacterHandle>(null);
  const flow = useRef<SVGLinearGradientElement>(null);
  useEffect(() => {
    if (reducedMotion) return;
    // Animate on Aora's clock. WebView2 may suspend SMIL in a separate paint-only SVG.
    const start = performance.now();
    let previous = -Infinity;
    return ticker.add(() => {
      const now = performance.now();
      if (now - previous < 32) return;
      previous = now;
      const degrees = ((now - start) % 15000) * 360 / 15000;
      flow.current?.setAttribute("gradientTransform", "rotate(" + degrees + " 0.5 0.5)");
    });
  }, [reducedMotion]);
  const { button, pose, gaze, dragging, ignoreClick } = useCompanionTurn(reducedMotion);
  const [hover, setHover] = useState(false);
  const state = expression ?? (awake ? "waking" : "idle");
  const previous = useRef(state);
  useEffect(() => {
    if (previous.current !== state && !reducedMotion) {
      if (state === "happy" || state === "excited") character.current?.bounce(0.55);
      if (state === "notifying" || state === "curious") character.current?.bounce(0.28);
    }
    previous.current = state;
  }, [state, reducedMotion]);

  const label = awake ? "让小导休息" : "唤醒小导";
  return <button ref={button} type="button" className="director-companion" data-awake={awake ? "true" : undefined}
    aria-controls="xiaodao-chat" aria-expanded={awake} aria-label={label}
    title={reducedMotion ? label : label + " · 左右拖动旋转"}
    data-dragging={dragging || undefined} data-expression={state}
    onPointerEnter={() => setHover(true)} onPointerLeave={() => setHover(false)}
    onClick={event => {
      if (event.detail && ignoreClick.current) return;
      if (!reducedMotion && !awake) character.current?.spin(1);
      onWake();
    }}>
    <span className="director-companion-mark" aria-hidden="true">
      <svg width="1" height="1" className="director-companion-paint">
        <defs>
          <linearGradient ref={flow} id={inkId} x1="0%" y1="20%" x2="100%" y2="75%">
            <stop offset="0%" stopColor="#7cf6d2" />
            <stop offset="19%" stopColor="#85dbf3" />
            <stop offset="35%" stopColor="#a4b1fa" />
            <stop offset="53%" stopColor="#c99bf8" />
            <stop offset="71%" stopColor="#efa0ea" />
            <stop offset="87%" stopColor="#fcb7c2" />
            <stop offset="100%" stopColor="#fccd9c" />
          </linearGradient>
        </defs>
      </svg>
      <CharacterMark ref={character} shape="circle" color="cream" face="capsule" sizePx={96}
        poseHome={pose} gazeTarget={gaze} emphasis={hover && !dragging}
        faceTune={{ eyeWidth: 0.85, eyeHeight: 0.88, gap: 0.95 }}
        ink={{ flat: `url(#${inkId})` }} eyeColor="#252035"
        state={dragging ? "dragging" : state} antics={!awake && !expression && !dragging && !hover && !reducedMotion} autoPause />
    </span>
  </button>;
}
