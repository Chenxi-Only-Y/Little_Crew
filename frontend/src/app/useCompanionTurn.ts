import { mapPointerToGaze } from "@aora-bot/react";
import { useEffect, useRef, useState } from "react";

const home = { turn: 0, tilt: -4, roll: 0 };
const clamp = (x: number, limit: number) => Math.min(limit, Math.max(-limit, x));
type Drag = {
  pointer: number; x: number; y: number; turn: number; tilt: number;
  degreesPerPixel: number; moved: boolean; velocity: number; lastAt: number; lastX: number;
};

// Keep a continuous longitude across the back of the ball. Only normalize after landing.
export function useCompanionTurn(reduced: boolean) {
  const button = useRef<HTMLButtonElement>(null);
  const ignoreClick = useRef(false);
  const [pose, setPose] = useState(home);
  const [gaze, setGaze] = useState<{ x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    const host = button.current!;
    let drag: Drag | undefined;
    let current = home;
    let target = home;
    let frame = 0;
    let last = 0;
    let idle = 0;
    let landing: { from: typeof home; to: number; start: number; duration: number } | undefined;

    function tick(now: number) {
      frame = 0;
      const dt = Math.min(50, Math.max(0, now - last));
      last = now;
      if (landing) {
        const { from, to, start, duration } = landing;
        const t = Math.max(0, Math.min(1, (now - start) / duration));
        const eased = 1 - (1 - t) ** 3;
        current = { turn: from.turn + (to - from.turn) * eased,
          tilt: from.tilt + (home.tilt - from.tilt) * eased, roll: from.roll * (1 - eased) };
        if (t === 1) { current = home; landing = undefined; }
      } else {
        const mix = 1 - Math.exp(-dt / 95);
        const approach = (a: number, b: number) => Math.abs(b - a) < 0.08 ? b : a + (b - a) * mix;
        current = { turn: approach(current.turn, target.turn), tilt: approach(current.tilt, target.tilt),
          roll: approach(current.roll, target.roll) };
      }
      setPose(current);
      if (landing || current.turn !== target.turn || current.tilt !== target.tilt || current.roll !== target.roll) {
        frame = requestAnimationFrame(tick);
      }
    }
    function follow(next: typeof home) {
      target = next;
      if (!frame) {
        last = performance.now();
        frame = requestAnimationFrame(tick);
      }
    }
    function relax() {
      window.clearTimeout(idle);
      setGaze(null);
      if (!drag && !reduced) follow(home);
    }
    function reset() {
      drag = undefined;
      landing = undefined;
      setDragging(false);
      current = { ...current, turn: current.turn - Math.round(current.turn / 360) * 360 };
      relax();
    }
    function down(e: PointerEvent) {
      if (!e.isPrimary || e.button !== 0 || drag) return;
      ignoreClick.current = false;
      if (reduced) return;
      host.setPointerCapture(e.pointerId);
      drag = { pointer: e.pointerId, x: e.clientX, y: e.clientY, turn: current.turn, tilt: current.tilt,
        degreesPerPixel: 360 / (host.getBoundingClientRect().width * 2.5),
        moved: false, velocity: 0, lastAt: e.timeStamp, lastX: e.clientX };
      window.clearTimeout(idle);
    }
    function move(e: PointerEvent) {
      if (reduced || !e.isPrimary) return;
      if (drag) {
        if (e.pointerId !== drag.pointer) return;
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) < 6) return;
        if (!drag.moved) {
          drag.moved = true;
          ignoreClick.current = true;
          setDragging(true);
          setGaze(null);
          cancelAnimationFrame(frame);
          frame = 0;
          landing = undefined;
        }
        const delta = (drag.lastX - e.clientX) * drag.degreesPerPixel;
        drag.velocity = clamp(delta / Math.max(8, e.timeStamp - drag.lastAt), 2.4);
        drag.lastAt = e.timeStamp;
        drag.lastX = e.clientX;
        current = { turn: drag.turn - dx * drag.degreesPerPixel, tilt: clamp(drag.tilt + dy * 0.6, 38), roll: 0 };
        setPose(current);
        return;
      }
      if (e.pointerType === "touch" || e.buttons || landing) return;
      const rect = host.getBoundingClientRect();
      if (!rect.width) return;
      const { x, y } = mapPointerToGaze(e, rect, 0.7);
      // The eyes lead the slower head turn. Keep both eyes visible when peeking above the bottom edge.
      setGaze({ x: x * 0.5, y: y * 0.5 });
      follow({ turn: -30 * x, tilt: home.tilt + y * (y > 0 && !host.dataset.awake ? 7 : 16), roll: x * 4 });
      window.clearTimeout(idle);
      idle = window.setTimeout(relax, 2800);
    }
    function release(e: PointerEvent) {
      if (!drag || drag.pointer !== e.pointerId) return;
      const { moved, lastAt, velocity } = drag;
      drag = undefined;
      if (!moved) { relax(); return; }
      setDragging(false);
      const coast = e.type === "pointerup" && e.timeStamp - lastAt < 90 ? velocity * 90 : 0;
      const to = Math.round((current.turn + coast) / 360) * 360;
      landing = { from: current, to, start: performance.now(), duration: 300 + Math.abs(to - current.turn) * 1.3 };
      follow(home);
    }

    setPose(home);
    setGaze(null);
    setDragging(false);
    host.addEventListener("pointerdown", down);
    host.addEventListener("lostpointercapture", release);
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerup", release);
    window.addEventListener("pointercancel", release);
    window.addEventListener("blur", reset);
    document.addEventListener("pointerleave", relax);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(idle);
      host.removeEventListener("pointerdown", down);
      host.removeEventListener("lostpointercapture", release);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", release);
      window.removeEventListener("pointercancel", release);
      window.removeEventListener("blur", reset);
      document.removeEventListener("pointerleave", relax);
    };
  }, [reduced]);
  return { button, pose, gaze, dragging, ignoreClick };
}
