import * as Dialog from "@radix-ui/react-dialog";
import { ChevronLeft, ChevronRight, UserRound, Mountain, ListVideo, ScanLine, Check, ChevronDown, Search, Boxes, Clapperboard, FileText, Image, Music, Plus, ShieldCheck, Video, Waves, X } from "lucide-react";
import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { freeChoices, matches, pickerChoices, type ProductOption, type EngineOption } from "./engineTasks";
export type { ProductOption, EngineOption } from "./engineTasks";
import type { Position } from "../../shared/workspace";

const icons = { text: FileText, image: Image, video: Video, voice: Waves, music: Music, previs: Boxes,
  compose: Clapperboard, review: ShieldCheck };
const taskIcons: Record<string, typeof FileText> = {
  "shot.list": ListVideo, "character.anchor_set": UserRound, "scene.image": Mountain, "shot.image": ScanLine,
};

function searchKey(event: KeyboardEvent<HTMLInputElement>) {
  if (event.nativeEvent.isComposing) return;
  if (!["Enter", "ArrowDown", "ArrowUp"].includes(event.key)) return;
  event.preventDefault();
  event.stopPropagation();
  const options = event.currentTarget.closest(".engine-choices")?.querySelectorAll<HTMLButtonElement>("[data-product]:enabled");
  if (!options?.length) return;
  if (event.key === "Enter") options[0].click();
  else options[event.key === "ArrowDown" ? 0 : options.length - 1].focus();
}

function moveChoice(event: KeyboardEvent<HTMLDivElement>) {
  if (event.nativeEvent.isComposing || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
  const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled:not(details:not([open]) button)"));
  const index = buttons.indexOf(event.target as HTMLButtonElement);
  if (index < 0) return;
  event.preventDefault();
  event.stopPropagation();
  buttons[(index + (event.key === "ArrowUp" ? -1 : 1) + buttons.length) % buttons.length].focus();
}

function ProductRows({ options, value, busy, choose }: {
  options: ProductOption[]; value?: string; busy?: boolean; choose: (id: string) => void;
}) {
  return <>{options.map(product =>
    <button key={product.id} className="engine-choice" data-product={product.id} type="button"
      aria-current={product.id === value || undefined} disabled={busy || !!product.unavailable}
      onClick={() => choose(product.id)}>
      <span>{product.title}</span>
      {product.unavailable ? <small>{product.unavailable}</small>
        : product.id === value ? <Check size={15} /> : <Plus size={15} className="engine-choice-add" />}
    </button>)}</>;
}

export function positionEngineMenu(menu: HTMLDivElement | null, trigger: HTMLElement, rows: number) {
  if (!menu) return;
  // The canvas may still be panning the inspector into view when clicked.
  let previous = "";
  const place = () => {
    const anchor = trigger.getBoundingClientRect();
    const current = [anchor.left, anchor.top, anchor.bottom, window.innerWidth, window.innerHeight].join(",");
    if (previous === current) return;
    previous = current;
    const width = Math.min(264, window.innerWidth - 24);
    const above = anchor.top - 20;
    const below = window.innerHeight - anchor.bottom - 20;
    const down = below >= Math.min(360, rows * 40 + 64) || below >= above;
    menu.style.width = width + "px";
    menu.style.maxHeight = Math.max(80, Math.min(360, down ? below : above)) + "px";
    menu.style.left = Math.max(12, Math.min(anchor.left, window.innerWidth - width - 12)) + "px";
    menu.style.top = down ? anchor.bottom + 8 + "px" : "auto";
    menu.style.bottom = down ? "auto" : window.innerHeight - anchor.top + 8 + "px";
  };
  place();
  const follow = () => {
    if (!trigger.isConnected || !menu.matches(":popover-open")) return;
    place();
    requestAnimationFrame(follow);
  };
  requestAnimationFrame(follow);
}

export function ProductMenu({ options, value, disabled, onChange }: {
  options: ProductOption[]; value?: string; disabled: boolean; onChange: (value: string) => void;
}) {
  const id = useId();
  const popover = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState("");
  const title = options.find(option => option.id === value)?.title;
  const visible = options.filter(option => matches(option, query));
  return <footer className="engine-product-footer">
    <button type="button" className="engine-product-trigger" aria-label={title ? "切换产物，当前为" + title : "选择产物"}
      popoverTarget={id} disabled={disabled} onClick={event => positionEngineMenu(popover.current, event.currentTarget, options.length)}>
      {title ?? "选择产物"}<ChevronDown size={14} />
    </button>
    <div ref={popover} id={id} popover="auto" className="engine-choices engine-product-menu nowheel" role="dialog" aria-label="可选产物"
      onToggle={event => {
        if (event.newState === "closed") setQuery("");
        else {
          const menu = event.currentTarget;
          (menu.querySelector("input") ?? menu.querySelector<HTMLButtonElement>("button[aria-current=true]:enabled")
            ?? menu.querySelector<HTMLButtonElement>("button:enabled"))?.focus();
        }
      }} onDoubleClick={event => event.stopPropagation()}>
      {options.length > 5 && <label className="engine-search"><Search size={16} />
        <input aria-label="搜索产物" placeholder="搜索产物" value={query} onKeyDown={searchKey}
          onChange={event => setQuery(event.currentTarget.value)} /></label>}
      <div className="engine-options" onKeyDown={moveChoice}>
        <ProductRows options={visible} value={value} choose={next => {
          popover.current?.hidePopover();
          if (value !== next) onChange(next);
        }} />
        {!visible.length && <p className="engine-no-match" role="status">未找到匹配的产物</p>}
      </div>
    </div>
  </footer>;
}

export function EnginePicker({ anchor, source, sourceArtifact, engines, busy, error, onClose, onCreate, onChooseProduct, workflows = [] }: {
  anchor: Position; source?: string; sourceArtifact?: string; engines: EngineOption[]; busy?: boolean; error?: string;
  onClose: () => void; onCreate: (engine: string) => void; onChooseProduct: (artifact: string, free?: boolean, workflow?: string) => void;
  workflows?: ProductOption[];
}) {
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const search = query.trim();
  const [audio, setAudio] = useState(false);
  const [comfy, setComfy] = useState(false);
  const create = freeChoices(sourceArtifact);
  const home = !all && !search && !audio && !comfy && (!source || create.length > 0);
  const audioTypes = engines.filter(entry => ["voice", "music"].includes(entry.id));
  const showSearch = !home && !audio && !comfy;
  const extras = engines.filter(entry => ["previs", "compose"].includes(entry.id) && entry.products.length);
  const { groups, more, blank } = pickerChoices(engines, search, all, sourceArtifact ?? (source ? "" : undefined));
  function switchList(expand: boolean) {
    setAudio(false); setComfy(false);
    setQuery("");
    setAll(expand);
  }
  useLayoutEffect(() => {
    if (all) input.current?.focus();
  }, [all]);
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!panel) return;
    // Keep the search field still when a shorter result list fits below the pointer.
    const initialHeight = panel.getBoundingClientRect().height;
    const position = () => {
      const { width, height } = panel.getBoundingClientRect();
      const left = anchor.x + width + 20 <= window.innerWidth ? anchor.x + 8 : anchor.x - width - 8;
      panel.style.left = Math.max(12, Math.min(left, window.innerWidth - width - 12)) + "px";
      panel.style.top = Math.max(12, Math.min(anchor.y + 6, window.innerHeight - Math.max(initialHeight, height) - 12)) + "px";
    };
    position();
    const resize = new ResizeObserver(position);
    resize.observe(panel);
    window.addEventListener("resize", position);
    return () => { resize.disconnect(); window.removeEventListener("resize", position); };
  }, [anchor, panel]);

  return <Dialog.Root open modal={false} onOpenChange={open => { if (!open) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Content className="engine-popover engine-choices nowheel" ref={setPanel}
        onOpenAutoFocus={event => {
          const action = (event.target as HTMLElement).querySelector<HTMLElement>("input, [data-product]:enabled");
          if (action) { event.preventDefault(); action.focus(); }
        }}
        onCloseAutoFocus={event => event.preventDefault()} aria-describedby={undefined}>
        <header className="engine-picker-heading">
          {(all || audio || comfy) && <button type="button" aria-label="返回" onClick={() => switchList(false)}>
            <ChevronLeft size={17} />
          </button>}
          <Dialog.Title>{comfy ? "ComfyUI · 选择工作流" : audio ? "音频" : all ? "更多用途" : source ? "下一步" : "添加节点"}</Dialog.Title>
          {source && <small title={source}>{source}</small>}
          <Dialog.Close type="button" aria-label="关闭"><X size={16} /></Dialog.Close>
        </header>
        {showSearch && <label className="engine-search"><Search size={16} />
          <input ref={input} aria-label="搜索功能" placeholder={source ? "搜索下一步" : "搜索用途，如分镜、配音"} value={query}
            onKeyDown={searchKey} onChange={event => setQuery(event.currentTarget.value)} />
        </label>}
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="engine-options task-options" key={search || (all ? "all" : "common")} onKeyDown={moveChoice}>
          {home ? <>
            <div className="creation-types">
              {create.map(type => {
                const Icon = icons[type.id];
                return <button type="button" key={type.id} disabled={busy} data-product={"free." + type.id}
                  onClick={() => onChooseProduct(type.artifact, true)}>
                  <Icon size={23} strokeWidth={1.6} aria-hidden />{type.title}
                </button>;
              })}
            </div>
            {!!workflows.length && create.some(type => type.id === "image") &&
              <button type="button" className="task-more" disabled={busy} onClick={() => setComfy(true)}>
                ComfyUI<ChevronRight size={15} />
              </button>}
            {!source && <div className="creation-tools">
              {audioTypes.length > 0 && <button type="button" disabled={busy} onClick={() => setAudio(true)}>
                <Waves size={16} />音频</button>}
              {extras.map(entry => {
                const Icon = entry.id === "previs" ? Boxes : Clapperboard;
                const option = entry.products[0];
                return <button key={entry.id} type="button" data-product={option.id} disabled={busy || !!option.unavailable}
                  onClick={() => onChooseProduct(option.id)}><Icon size={16} />{entry.id === "previs" ? "预演" : "剪辑"}</button>;
              })}
            </div>}
            {engines.length > 0 && <button type="button" className="task-more" onClick={() => switchList(true)}>
              {source ? "其他接线方式" : "更多用途"}<ChevronRight size={15} />
            </button>}
          </> : comfy ? <ProductRows options={workflows} busy={busy} choose={id => onChooseProduct("shot.image", true, id)} /> : audio ? <ProductRows options={audioTypes.flatMap(entry => entry.products)} busy={busy} choose={onChooseProduct} /> : <>
          {groups.map(group => <div key={group.title} role="group" aria-label={group.title || (search ? "搜索结果" : "常用功能")}>
            {group.title && <h3>{group.title}</h3>}
            {group.items.map(item => {
              const Icon = taskIcons[item.id] ?? icons[item.engine as keyof typeof icons] ?? Boxes;
              return <button key={item.id} type="button" className="task-choice" data-product={item.id}
                disabled={busy || !!item.unavailable} title={item.title}
                onClick={() => onChooseProduct(item.id)}>
                <Icon size={18} aria-hidden="true" />
                <span><strong>{item.label}</strong>{item.detail && <small>{item.detail}</small>}</span>
                {item.unavailable && <small>{item.unavailable}</small>}
              </button>;
            })}
          </div>)}
          {!groups.some(group => group.items.length) && <p className="engine-no-match" role="status">
            {search ? "没有找到，换个关键词试试" : source ? "这个节点没有可以连接的下一步" : "暂无可用功能"}
          </p>}
          {more && <button className="task-more" type="button" onClick={() => switchList(true)}>
            全部功能<ChevronRight size={15} />
          </button>}
          {blank && engines.length > 0 && <details className="task-blank">
            <summary>添加空白节点</summary>
            {engines.map(entry => <button key={entry.id} type="button" disabled={busy}
              onClick={() => onCreate(entry.id)}><Plus size={14} />空白{entry.title}节点</button>)}
          </details>}
          </>}
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
