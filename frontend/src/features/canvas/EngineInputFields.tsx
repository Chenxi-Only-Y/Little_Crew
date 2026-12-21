import { documentAccept, documentHint } from "../../shared/api/documents";
import { episodeScriptLimit } from "../../shared/productionLimits";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Globe, MousePointer2, Plus, Upload } from "lucide-react";
import { Button } from "../../shared/ui/primitives";
import { positionEngineMenu } from "./EnginePicker";
import { type ReferenceKind } from "./engineControls";
import {
  referenceSpecs
} from "./engineDraft";

export function ReferencePreviewImage({ src, alt }: { src: string; alt: string }) {
  const [preview, setPreview] = useState<{ left: number; top: number; width: number; height: number }>();
  const close = useCallback(() => setPreview(undefined), []);

  useEffect(() => {
    if (!preview) return;
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [close, preview]);

  function open(image: HTMLImageElement) {
    if (!image.naturalWidth) return;
    const bounds = image.getBoundingClientRect();
    const gap = 12;
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const ratio = image.naturalWidth / image.naturalHeight;
    const width = Math.min(460, vw - gap * 2, Math.min(380, vh - gap * 2) * ratio);
    const height = width / ratio;
    const clamp = (value: number, limit: number, size: number) => Math.max(gap, Math.min(value, limit - size - gap));
    const right = bounds.right + gap;
    const left = bounds.left - gap - width;
    const beside = right + width <= vw - gap || left >= gap;
    setPreview({
      width, height,
      left: beside ? (right + width <= vw - gap ? right : left) : clamp(bounds.left + (bounds.width - width) / 2, vw, width),
      top: beside ? clamp(bounds.top + (bounds.height - height) / 2, vh, height)
        : clamp(bounds.top >= height + gap * 2 ? bounds.top - height - gap : bounds.bottom + gap, vh, height),
    });
  }

  return <>
    <img src={src} alt={alt} className="engine-reference-image" tabIndex={0}
      onPointerEnter={event => { if (event.pointerType !== "touch") open(event.currentTarget); }}
      onPointerLeave={close} onFocus={event => open(event.currentTarget)} onBlur={close}
      onKeyDown={event => { if (event.key === "Escape" && preview) { event.stopPropagation(); close(); } }} />
    {preview && createPortal(<div className="engine-reference-zoom" style={preview} aria-hidden="true">
      <img src={src} alt="" />
    </div>, document.body)}
  </>;
}

export function AddReference({ kinds, multipleImages, disabled, imagesFull, onUpload, onCanvas, onSearch }: {
  kinds: ReferenceKind[]; multipleImages: boolean; disabled: boolean; imagesFull: boolean;
  onUpload: (kind: ReferenceKind, files: File[]) => void;
  onCanvas?: () => void; onSearch?: () => void;
}) {
  const id = useId();
  const inputs = useRef<Partial<Record<ReferenceKind, HTMLInputElement | null>>>({});
  const popover = useRef<HTMLDivElement>(null);
  const canUpload = kinds.some(kind => kind !== "referenceImage" || !imagesFull);
  const rows = kinds.length + Number(!!onCanvas) + Number(!!onSearch);
  const choose = (action: () => void) => {
    popover.current?.hidePopover();
    action();
  };
  return <>
    <button type="button" className="engine-reference-add" aria-label="添加素材" title="添加素材，也可在输入区粘贴文件" popoverTarget={id} disabled={disabled || !canUpload && !onSearch}
      onClick={event => positionEngineMenu(popover.current, event.currentTarget, rows)}><Plus size={16} />添加素材</button>
    <div ref={popover} id={id} popover="auto" className="engine-reference-menu" aria-label="素材来源">
      {kinds.map(kind => {
        const { icon: Icon, upload } = referenceSpecs[kind];
        return <button key={kind} type="button" disabled={disabled || kind === "referenceImage" && imagesFull}
          onClick={() => choose(() => inputs.current[kind]?.click())}><Icon size={16} />{upload}{kind === "referenceVideo" && " · 前 6 秒"}</button>;
      })}
      {onCanvas && <button type="button" disabled={disabled || imagesFull} onClick={() => choose(onCanvas)}><MousePointer2 size={16} />从画布选择</button>}
      {onSearch && <button type="button" disabled={disabled} onClick={() => choose(onSearch)}><Globe size={16} />网页搜索</button>}
    </div>
    {kinds.map(kind => <input key={kind} ref={input => { inputs.current[kind] = input; }} type="file" hidden
      aria-label={referenceSpecs[kind].upload} multiple={kind === "referenceImage" && multipleImages}
      accept={referenceSpecs[kind].accept} disabled={disabled} onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        event.currentTarget.value = "";
        if (files.length) onUpload(kind, files);
      }} />)}
  </>;
}

export function DirectProductButton({ kind, disabled, onUpload }: {
  kind: ReferenceKind; disabled: boolean; onUpload: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <Button type="button" variant="ghost" className="engine-upload-product" disabled={disabled} onClick={() => input.current?.click()}
      title="直接上传文件作为本节点产物，并供下游节点使用">
      <Upload size={15} />直接上传产物
    </Button>
    <input ref={input} type="file" hidden accept={referenceSpecs[kind].accept} disabled={disabled}
      onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        event.currentTarget.value = "";
        if (files.length) onUpload(files);
      }} />
  </>;
}

export function DirectScriptButton({ disabled, onUpload }: { disabled: boolean; onUpload: (file: File) => void }) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <Button type="button" variant="ghost" disabled={disabled} onClick={() => input.current?.click()}
      title={"直接采用剧本原文，支持"+documentHint}>
      <Upload size={14} />直接上传剧本产物
    </Button>
    <input ref={input} type="file" hidden accept={documentAccept} disabled={disabled}
      onChange={event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = "";
        if (file) onUpload(file);
      }} />
  </>;
}

export function InlinePrompt({ value, placeholder, references, disabled, onChange }: {
  value: string; placeholder: string; references: string[]; disabled: boolean; onChange: (value: string) => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const [active, setActive] = useState<{ start: number; end: number; query: string }>();
  const matches = active ? references.filter(label => label.startsWith(active.query)) : [];

  function updateMention(element: HTMLTextAreaElement) {
    const end = element.selectionStart;
    const match = element.value.slice(0, end).match(/@([^\s@，。；、！？：]*)$/);
    setActive(match ? { start: end - match[0].length, end, query: match[1] } : undefined);
  }

  function insert(label: string) {
    if (!active) return;
    const mention = `@${label} `;
    const cursor = active.start + mention.length;
    onChange(value.slice(0, active.start) + mention + value.slice(active.end));
    setActive(undefined);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(cursor, cursor);
    });
  }

  return <div className="engine-inline-composer">
    <textarea ref={input} className="engine-inline-prompt" aria-label="输入内容" value={value} placeholder={placeholder}
      rows={3} maxLength={episodeScriptLimit} disabled={disabled} onClick={event => updateMention(event.currentTarget)}
      onBlur={() => setActive(undefined)}
      onChange={event => {
        onChange(event.target.value);
        updateMention(event.currentTarget);
      }}
      onKeyDown={event => {
        if (!matches.length || event.nativeEvent.isComposing) return;
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          insert(matches[0]);
        } else if (event.key === "Escape") {
          event.stopPropagation();
          setActive(undefined);
        }
      }} />
    {!!matches.length && <div className="engine-inline-mentions" role="group" aria-label="引用素材">
      {matches.map(label => <button type="button" key={label} onPointerDown={event => event.preventDefault()}
        onClick={() => insert(label)}>@{label}</button>)}
    </div>}
  </div>;
}
