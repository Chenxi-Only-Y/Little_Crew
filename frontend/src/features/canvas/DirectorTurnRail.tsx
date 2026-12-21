import { useLayoutEffect, useRef, useState } from "react";

export type TurnPreview = { id: string; question: string; answer: string };

export function DirectorTurnRail({ turns, active, onJump }: {
  turns: TurnPreview[];
  active?: string;
  onJump: (id: string) => void;
}) {
  const rail = useRef<HTMLElement>(null);
  const [height, setHeight] = useState(0);
  const [preview, setPreview] = useState<{ id: string; top: number }>();
  const current = turns.find(turn => turn.id === preview?.id);

  useLayoutEffect(() => {
    const nav = rail.current!;
    const measure = () => {
      setHeight(nav.clientHeight);
      setPreview(undefined);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(nav);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    const nav = rail.current!;
    const selected = nav.querySelector<HTMLElement>(".is-active");
    if (!selected) return;
    const top = selected.offsetTop;
    const bottom = top + selected.offsetHeight;
    if (top < nav.scrollTop) nav.scrollTop = top;
    else if (bottom > nav.scrollTop + height) nav.scrollTop = bottom - height;
  }, [active, height, turns.length]);

  function show(button: HTMLElement) {
    const wrap = button.closest(".director-thread-wrap")?.getBoundingClientRect();
    if (!wrap) return;
    const tick = button.getBoundingClientRect();
    const inset = Math.min(72, wrap.height / 2);
    const top = Math.min(wrap.height - inset, Math.max(inset, tick.top - wrap.top + tick.height / 2));
    setPreview({ id: button.dataset.messageId!, top });
  }

  return <>
    <nav className="director-turn-nav" aria-label="对话历史刻度" ref={rail}
      onMouseLeave={() => setPreview(undefined)}
      onScroll={event => {
        const focused = event.currentTarget.querySelector<HTMLElement>("button:focus-visible");
        if (focused) show(focused);
        else setPreview(undefined);
      }}>
      {turns.map((turn, index) => (
        <button type="button" key={turn.id}
          className={active === turn.id ? "is-active" : ""}
          data-message-id={turn.id}
          aria-current={active === turn.id ? "true" : undefined}
          aria-label={"第 " + (index + 1) + " 轮：" + turn.question.slice(0, 40)}
          onMouseEnter={event => show(event.currentTarget)}
          onFocus={event => show(event.currentTarget)}
          onBlur={() => setPreview(undefined)}
          onClick={() => { setPreview(undefined); onJump(turn.id); }} />
      ))}
    </nav>
    {preview && current && <div className="director-turn-card" style={{ top: preview.top }} aria-hidden="true">
      <b>{current.question}</b>{current.answer && <span>{current.answer}</span>}
    </div>}
  </>;
}
