import { useEffect, type RefObject } from "react";

const edgeTolerance = 3;
const turnDuration = 660;

export function useHomeScroll(root: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const landing = root.current;
    if (!landing) return;

    const screens = Array.from(landing.querySelectorAll<HTMLElement>("[data-home-screen]"));
    let frame = 0;
    let swipe: { x: number; y: number; forward: number | undefined; backward: number | undefined } | undefined;
    const topOf = (section: HTMLElement) => window.scrollY + section.getBoundingClientRect().top;
    const stopAnimation = () => {
      window.cancelAnimationFrame(frame);
      frame = 0;
    };

    function destination(direction: number) {
      const offset = window.scrollY;
      const stops = [0, ...screens.map(topOf)];
      const index = stops.findIndex(top => Math.abs(offset - top) <= edgeTolerance);
      if (index < 0) return;

      if (direction > 0) {
        const next = stops[index + 1];
        if (next !== undefined && next - stops[index] <= window.innerHeight + edgeTolerance) return next;
      } else if (index > 0) {
        return Math.max(stops[index - 1], stops[index] - window.innerHeight);
      }
    }

    function turnPage(to: number, complete?: () => void) {
      stopAnimation();
      const from = window.scrollY;
      if (Math.abs(from - to) < 1) {
        window.scrollTo({ top: to, behavior: "instant" });
        complete?.();
        return;
      }

      const start = performance.now();
      function step(now: number) {
        const progress = Math.max(0, Math.min((now - start) / turnDuration, 1));
        const eased = progress * progress * (3 - 2 * progress);
        window.scrollTo({ top: from + (to - from) * eased, behavior: "instant" });
        frame = progress < 1 ? window.requestAnimationFrame(step) : 0;
        if (progress === 1) complete?.();
      }
      frame = window.requestAnimationFrame(step);
    }

    function onWheel(event: WheelEvent) {
      if (event.ctrlKey || !event.cancelable || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      const to = destination(Math.sign(event.deltaY));
      if (!frame && to === undefined) return;
      event.preventDefault();
      if (!frame && to !== undefined) turnPage(to);
    }

    function onTouchStart(event: TouchEvent) {
      swipe = undefined;
      if (event.touches.length !== 1) return;
      const touch = event.touches[0];
      swipe = { x: touch.clientX, y: touch.clientY, forward: destination(1), backward: destination(-1) };
    }

    function swipeTarget(touch: Touch, threshold: number) {
      if (!swipe) return;
      const deltaY = swipe.y - touch.clientY;
      if (Math.abs(deltaY) < threshold || Math.abs(deltaY) <= Math.abs(swipe.x - touch.clientX)) return;
      return deltaY > 0 ? swipe.forward : swipe.backward;
    }

    function onTouchMove(event: TouchEvent) {
      if (!event.cancelable || event.touches.length !== 1) return;
      if (frame || swipeTarget(event.touches[0], 0) !== undefined) event.preventDefault();
    }

    function onTouchEnd(event: TouchEvent) {
      const to = swipeTarget(event.changedTouches[0], 24);
      swipe = undefined;
      if (to !== undefined && !frame) turnPage(to);
    }

    function onTouchCancel() {
      swipe = undefined;
    }

    function onSectionLink(event: MouseEvent) {
      if (event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      if (!(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>("a[href^='#']");
      const target = screens.find(section => link?.hash === "#" + section.id);
      if (!target) return;

      event.preventDefault();
      if (location.hash !== "#" + target.id) history.pushState(null, "", "#" + target.id);
      turnPage(topOf(target), () => target.focus({ preventScroll: true }));
    }

    window.addEventListener("wheel", onWheel, { passive: false });
    window.addEventListener("touchstart", onTouchStart, { passive: true });
    window.addEventListener("touchmove", onTouchMove, { passive: false });
    window.addEventListener("touchend", onTouchEnd, { passive: true });
    window.addEventListener("touchcancel", onTouchCancel);
    window.addEventListener("resize", stopAnimation);
    window.addEventListener("popstate", stopAnimation);
    landing.addEventListener("click", onSectionLink);
    return () => {
      window.removeEventListener("wheel", onWheel);
      window.removeEventListener("touchstart", onTouchStart);
      window.removeEventListener("touchmove", onTouchMove);
      window.removeEventListener("touchend", onTouchEnd);
      window.removeEventListener("touchcancel", onTouchCancel);
      window.removeEventListener("resize", stopAnimation);
      window.removeEventListener("popstate", stopAnimation);
      landing.removeEventListener("click", onSectionLink);
      stopAnimation();
    };
  }, [root]);
}
