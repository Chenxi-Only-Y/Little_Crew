import { useEffect, useState, type RefObject } from "react";

const edgeTolerance = 3;
const turnDuration = 660;
/** 首屏（hero）翻到第二屏的过渡：更慢，让「下一屏覆盖上来」看得清。 */
const firstTurnDuration = 1120;
const reducedTurnDuration = 220;

export function useHomeScroll(root: RefObject<HTMLElement | null>) {
  const [pages, setPages] = useState<{ id: string; title: string }[]>([]);
  const [active, setActive] = useState(0);
  useEffect(() => {
    const landing = root.current;
    if (!landing) return;

    const screens = Array.from(landing.querySelectorAll<HTMLElement>("#home-top, [data-home-screen]"));
    setPages(screens.map(section => ({
      id: section.id, title: section.querySelector("h1, h2")?.textContent ?? "",
    })));
    let frame = 0;
    let swipe: { x: number; y: number; forward: number | undefined; backward: number | undefined } | undefined;
    let screenTops: number[] = [];
    // Pinned screens move relative to their usual layout positions. Measure the
    // heights in order so that links always target the original scroll stops.
    const measureScreens = () => {
      let top = window.scrollY + landing.getBoundingClientRect().top;
      screenTops = screens.map(section => {
        const start = top;
        const height = section.getBoundingClientRect().height;
        section.style.setProperty("--home-screen-height", `${height}px`);
        top += height;
        return start;
      });
      updateActive();
    };

    const maxScroll = () => Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
    function updateActive() {
      const offset = window.scrollY;
      const end = maxScroll();
      if (offset >= end - edgeTolerance && end > edgeTolerance) {
        setActive(screens.length - 1);
        return;
      }
      const firstBelow = screenTops.findIndex(top => top > offset + window.innerHeight * .35);
      setActive(firstBelow === -1 ? screens.length - 1 : Math.max(0, firstBelow - 1));
    }
    measureScreens();
    const resize = new ResizeObserver(measureScreens);
    screens.forEach(section => resize.observe(section, { box: "border-box" }));
    const stopAnimation = () => {
      window.cancelAnimationFrame(frame);
      frame = 0;
    };

    function destination(direction: number) {
      const offset = window.scrollY;
      const stops = screenTops.map(top => Math.min(top, maxScroll()));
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
      to = Math.min(to, maxScroll());
      const from = window.scrollY;
      if (Math.abs(from - to) < 1) {
        window.scrollTo({ top: to, behavior: "instant" });
        complete?.();
        return;
      }

      const heroEnd = screenTops[1] ?? window.innerHeight;
      const involvesHero = from < heroEnd - 1 || to < heroEnd - 1;
      const duration = window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? reducedTurnDuration : involvesHero ? firstTurnDuration : turnDuration;
      const start = performance.now();
      function step(now: number) {
        const progress = Math.max(0, Math.min((now - start) / duration, 1));
        const eased = progress * progress * (3 - 2 * progress);
        window.scrollTo({ top: from + (to - from) * eased, behavior: "instant" });
        frame = progress < 1 ? window.requestAnimationFrame(step) : 0;
        if (progress === 1) complete?.();
      }
      frame = window.requestAnimationFrame(step);
    }

    function onWheel(event: WheelEvent) {
      if (event.defaultPrevented || event.ctrlKey || !event.cancelable || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      const to = destination(Math.sign(event.deltaY));
      if (!frame && to === undefined) return;
      event.preventDefault();
      if (!frame && to !== undefined) turnPage(to);
    }

    function onTouchStart(event: TouchEvent) {
      swipe = undefined;
      if (event.defaultPrevented || event.touches.length !== 1) return;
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
      const index = screens.findIndex(section => link?.hash === "#" + section.id);
      if (index < 0) return;

      const target = screens[index];
      event.preventDefault();
      if (location.hash !== "#" + target.id) history.pushState(null, "", "#" + target.id);
      turnPage(screenTops[index], () => target.focus({ preventScroll: true }));
    }

    landing.addEventListener("wheel", onWheel, { passive: false });
    landing.addEventListener("touchstart", onTouchStart, { passive: true });
    landing.addEventListener("touchmove", onTouchMove, { passive: false });
    landing.addEventListener("touchend", onTouchEnd, { passive: true });
    landing.addEventListener("touchcancel", onTouchCancel);
    window.addEventListener("resize", stopAnimation);
    window.addEventListener("resize", measureScreens);
    window.addEventListener("scroll", updateActive, { passive: true });
    window.addEventListener("popstate", stopAnimation);
    landing.addEventListener("click", onSectionLink);
    return () => {
      landing.removeEventListener("wheel", onWheel);
      landing.removeEventListener("touchstart", onTouchStart);
      landing.removeEventListener("touchmove", onTouchMove);
      landing.removeEventListener("touchend", onTouchEnd);
      landing.removeEventListener("touchcancel", onTouchCancel);
      window.removeEventListener("resize", stopAnimation);
      window.removeEventListener("resize", measureScreens);
      window.removeEventListener("scroll", updateActive);
      window.removeEventListener("popstate", stopAnimation);
      landing.removeEventListener("click", onSectionLink);
      resize.disconnect();
      stopAnimation();
    };
  }, [root]);
  return { pages, active };
}
