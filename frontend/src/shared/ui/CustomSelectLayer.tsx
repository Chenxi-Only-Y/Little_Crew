import { Check } from "lucide-react";
import { useEffect, useRef, useState } from "react";

type MenuState = { select: HTMLSelectElement; rect: DOMRect };

export function CustomSelectLayer() {
  const [menu, setMenu] = useState<MenuState>();
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menu) return;
    const element = menuRef.current;
    if (!element) return;
    const onWheel = (event: WheelEvent) => {
      const target = event.target;
      const rect = element.getBoundingClientRect();
      const byTarget = target instanceof Node && element.contains(target);
      const byPoint = event.clientX >= rect.left && event.clientX <= rect.right
        && event.clientY >= rect.top && event.clientY <= rect.bottom;
      // 鼠标在菜单内：只滚菜单，锁住后面的画布/弹窗。
      if (!byTarget && !byPoint) {
        // 鼠标在菜单外：先收起菜单，然后把滚轮还给页面/小导。
        setMenu(undefined);
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      element.scrollTop += event.deltaY;
    };
    const onPointerDown = (event: PointerEvent) => {
      if (element.contains(event.target as Node)) event.stopImmediatePropagation();
    };
    document.addEventListener("wheel", onWheel, { capture: true, passive: false });
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      document.removeEventListener("wheel", onWheel, { capture: true });
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [menu]);

  useEffect(() => {
    const close = () => setMenu(undefined);
    const open = (select: HTMLSelectElement) => {
      if (select.disabled || select.multiple) return;
      setMenu(current => current?.select === select ? undefined : { select, rect: select.getBoundingClientRect() });
    };
    const onMouseDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest(".custom-select-menu")) return;
      if (target instanceof HTMLSelectElement) {
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        open(target);
        return;
      }
      setMenu(undefined);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLSelectElement && ["Enter", " ", "ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        open(target);
      } else if (event.key === "Escape") close();
    };
    document.addEventListener("mousedown", onMouseDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("mousedown", onMouseDown, true);
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("resize", close);
    };
  }, []);

  if (!menu) return null;
  const { select, rect } = menu;
  const width = Math.max(180, rect.width);
  const left = Math.max(12, Math.min(rect.left, window.innerWidth - width - 12));
  const spaceBelow = window.innerHeight - rect.bottom - 16;
  const above = spaceBelow < 220 && rect.top > spaceBelow;
  const top = above ? Math.max(12, rect.top - 8) : rect.bottom + 6;
  const maxHeight = Math.max(160, Math.min(340, above ? rect.top - 20 : spaceBelow));
  const choose = (option: HTMLOptionElement) => {
    select.value = option.value;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
    setMenu(undefined);
  };
  return <div ref={menuRef} className="custom-select-menu" role="listbox" aria-label={select.getAttribute("aria-label") ?? "选择"}
    style={{ left, top, width, maxHeight, transform: above ? "translateY(-100%)" : undefined }}>
    {Array.from(select.options).map(option => <button type="button" role="option" key={`${option.index}-${option.value}`}
      aria-selected={option.selected} disabled={option.disabled} onMouseDown={event => event.preventDefault()}
      onClick={() => choose(option)}>{option.text}{option.selected && select.dataset.selectionMark !== "none" && <Check size={16} aria-hidden="true" />}</button>)}
  </div>;
}
