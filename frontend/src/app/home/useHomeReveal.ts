import { useEffect, type RefObject } from "react";

const heroCoverageToReveal = .8;
const sectionReadingArea = .86;

export function useHomeReveal(root: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const landing = root.current;
    if (!landing) return;

    const hero = landing.querySelector<HTMLElement>("#home-title");
    const sections = Array.from(landing.querySelectorAll<HTMLElement>("[data-home-screen]")).map(section => ({
      section, heading: section.querySelector<HTMLElement>("[data-home-reveal]"),
    }));
    let frame = 0;

    function updateHeading(heading: HTMLElement, viewTop: number, viewBottom: number, revealBottom: number) {
      const { top, bottom } = heading.getBoundingClientRect();
      const leadingEdge = Math.max(viewTop, top);
      const revealed = heading.hasAttribute("data-home-revealed");

      if (Math.min(viewBottom, bottom) <= leadingEdge && revealed) {
        heading.removeAttribute("data-home-revealed");
      } else if (!revealed && Math.min(revealBottom, bottom) - leadingEdge >= 16) {
        heading.setAttribute("data-home-revealed", "");
      }
    }

    function revealVisible() {
      frame = 0;
      const height = window.innerHeight;
      const coverTop = sections[0]?.section.getBoundingClientRect().top ?? height;
      const heroBottom = Math.min(height, coverTop);

      // Sticky screens keep their bounds even after the next screen covers them.
      if (hero) updateHeading(hero, 0, heroBottom, heroBottom >= height * heroCoverageToReveal ? heroBottom : 0);
      for (const [index, { section, heading }] of sections.entries()) {
        if (!heading) continue;
        const { top, bottom } = section.getBoundingClientRect();
        const nextTop = sections[index + 1]?.section.getBoundingClientRect().top ?? height;
        const viewBottom = Math.min(height, bottom, nextTop);
        updateHeading(heading, Math.max(0, top), viewBottom, Math.min(viewBottom, height * sectionReadingArea));
      }
    }

    function queueReveal() {
      if (!frame && document.visibilityState === "visible") {
        frame = window.requestAnimationFrame(revealVisible);
      }
    }

    function onPageShow(event: PageTransitionEvent) {
      if (event.persisted) {
        hero?.removeAttribute("data-home-revealed");
        for (const { heading } of sections) heading?.removeAttribute("data-home-revealed");
      }
      queueReveal();
    }

    window.addEventListener("scroll", queueReveal, { passive: true });
    window.addEventListener("resize", queueReveal);
    window.addEventListener("pageshow", onPageShow);
    document.addEventListener("visibilitychange", queueReveal);
    queueReveal();
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener("scroll", queueReveal);
      window.removeEventListener("resize", queueReveal);
      window.removeEventListener("pageshow", onPageShow);
      document.removeEventListener("visibilitychange", queueReveal);
    };
  }, [root]);
}
