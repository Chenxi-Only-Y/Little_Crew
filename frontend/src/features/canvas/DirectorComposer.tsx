import { useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { ArrowUp, Check, ChevronDown, FileText, MousePointer2, Paperclip, Plus, Square, X, Zap } from "lucide-react";
import catalog from "../../../../contracts/engines.json";
import type { CanvasModelChoice } from "../../shared/api/client";
import type { EngineNode } from "./enginePlan";
import { ModelMenu, type Effort } from "./ModelTuning";
import { directorInputReferences, directorReferenceElement, readDirectorInput, type DirectorInputPart, type DirectorNodeReference } from "./directorInput";

export type DirectorAttachment =
  | { kind: "text"; name: string; text: string }
  | { kind: "image" | "video" | "audio"; name: string; url: string }
  | DirectorNodeReference;
type MentionRange = { range: Range; raw: string };
export type DirectorMode = "auto" | "chat" | "orchestration" | "analysis";
export type DirectorStrategy = "auto" | "fast" | "smart";
export const directorModeLabels: Record<DirectorMode, string> = { auto: "自动", chat: "对话", orchestration: "编排", analysis: "重分析" };
export const directorStrategyLabels: Record<DirectorStrategy, string> = { auto: "自动", fast: "快速", smart: "智能" };
const strategyOptions = [
  ["smart", "智能优先 · 对话与编排直连模型（写操作仍需确认）"],
  ["auto", "混合策略 · 本地规则优先 + 模型兜底"],
  ["fast", "仅本地规则 · 快、零模型费用"],
] as const;
const modeOptions = [
  ["auto", "按需求自动切换对话或编排（推荐）"],
  ["chat", "只读顾问 · 查全图/产物/设定但不改画布"],
  ["orchestration", "导演编排 · 可提复合计划与派活确认卡"],
  ["analysis", "深度重分析 · 强模型长上下文诊断"],
] as const;
export type DirectorMentionHandle = { pickNode: (node: EngineNode) => boolean };

export function nodeMentionName(title: string) {
  return title.replace(/[\s@]+/g, " ").trim().slice(0, 128).trimEnd() || "节点";
}

function ComposerMenu({ label, trigger, disabled, children }: {
  label: string; trigger: ReactNode; disabled?: boolean; children: (close: () => void) => ReactNode;
}) {
  const id = useId();
  const menu = useRef<HTMLDivElement>(null);
  return <>
    <button type="button" className="director-tool" aria-label={label} title={label} aria-haspopup="dialog"
      popoverTarget={id} disabled={disabled} onClick={event => {
        const rect = event.currentTarget.getBoundingClientRect();
        const panel = menu.current;
        if (!panel) return;
        const width = Math.min(248, window.innerWidth - 28);
        panel.style.left = Math.max(14, Math.min(rect.left, window.innerWidth - width - 14)) + "px";
        panel.style.bottom = window.innerHeight - rect.top + 8 + "px";
        panel.style.maxHeight = Math.max(100, rect.top - 24) + "px";
      }}>{trigger}</button>
    <div className="director-composer-menu" id={id} ref={menu} popover="auto" role="dialog" aria-label={label}
      onToggle={event => {
        if (event.newState === "open") event.currentTarget.querySelector("button")?.focus();
      }}>{children(() => menu.current?.hidePopover())}</div>
  </>;
}

function MenuOption({ children, onClick, selected }: { children: ReactNode; onClick: () => void; selected?: boolean }) {
  return <button type="button" className="director-menu-option" aria-pressed={selected} onClick={onClick}>
    {children}{selected && <Check size={14} />}
  </button>;
}

const unconfigured = { id: "", title: "未配置云端模型", provider: "默认" };

export function DirectorComposer({ value, mentionRef, onMentionActive, onChange, onSend, onStop, onUpload, onImportScript, onAttachmentLimit,
  onRemove, mode, onMode, strategy, onStrategy, autoRun, onAutoRun, models, modelId, onModel, effort, onEffort, attachments, nodes, disabled,
  thinking, uploading, selectedId, picking, onStartPick, onCancelPick, onLocateNode }: {
  value: DirectorInputPart[]; onChange: (parts: DirectorInputPart[]) => void;
  mentionRef: Ref<DirectorMentionHandle>; onMentionActive: (active: boolean) => void;
  onSend: () => void; onStop: () => void; onUpload: (files: File[]) => void; onImportScript: (script?: string) => void;
  onAttachmentLimit: () => void; onRemove: (index: number) => void;
  mode: DirectorMode; onMode: (mode: DirectorMode) => void;
  strategy: DirectorStrategy; onStrategy: (strategy: DirectorStrategy) => void;
  autoRun: boolean; onAutoRun: (next: boolean) => void;
  models: CanvasModelChoice[]; modelId: string;
  onModel: (model: string) => void; effort?: Effort; onEffort: (effort?: Effort) => void;
  attachments: DirectorAttachment[]; nodes: EngineNode[]; disabled: boolean; thinking: boolean; uploading: boolean;
  selectedId?: string | null; picking: boolean; onStartPick: (pick: (node: EngineNode) => void) => void;
  onCancelPick: () => void; onLocateNode: (id: string) => void;
}) {
  const files = useRef<HTMLInputElement>(null);
  const editor = useRef<HTMLDivElement>(null);
  const published = useRef<DirectorInputPart[]>(null);
  const caret = useRef<Range>(null);
  const listId = useId();
  const [mention, setMention] = useState<MentionRange>();
  const [activeOption, setActiveOption] = useState(0);
  const locked = disabled || thinking || uploading;
  const shown = !!mention && mention.range.toString() === mention.raw && !locked && !picking;
  const query = mention?.raw.slice(1).toLocaleLowerCase() ?? "";
  const options = (shown ? nodes.filter(node => {
    const label = catalog.engines[node.engine as keyof typeof catalog.engines]?.title ?? "";
    return [node.title, node.id, label, node.params.shotNumber ? "第 " + node.params.shotNumber + " 镜" : ""]
      .some(value => value.toLocaleLowerCase().includes(query));
  }) : []).sort((a, b) => Number(b.id === selectedId) - Number(a.id === selectedId)).slice(0, 12);
  const highlighted = Math.min(activeOption, options.length);
  useLayoutEffect(() => {
    if (!editor.current || published.current === value) return;
    editor.current.replaceChildren(...value.map(part => typeof part === "string" ? document.createTextNode(part) : directorReferenceElement(part)));
    published.current = value;
    caret.current = null;
  }, [value]);

  function rememberCaret() {
    const selection = window.getSelection();
    if (selection?.rangeCount && editor.current?.contains(selection.getRangeAt(0).commonAncestorContainer)) {
      caret.current = selection.getRangeAt(0).cloneRange();
    }
    return caret.current;
  }

  function publishInput() {
    if (!editor.current) return;
    const parts = readDirectorInput(editor.current);
    published.current = parts;
    onChange(parts);
  }

  function updateMention() {
    const selectedRange = rememberCaret();
    const text = selectedRange?.startContainer;
    const match = selectedRange?.collapsed && text instanceof Text
      ? /@([^@\s，。；！？、:：()（）]{0,40})$/.exec(text.data.slice(0, selectedRange.startOffset)) : null;
    const range = match && selectedRange?.cloneRange();
    if (range && match) range.setStart(range.startContainer, match.index);
    if (match?.[0] !== mention?.raw) setActiveOption(0);
    setMention(range && match ? { raw: match[0], range } : undefined);
  }

  function insertNode(node: EngineNode, target?: MentionRange) {
    const input = editor.current;
    if (!input) return;
    const references = directorInputReferences(readDirectorInput(input));
    const existing = references.find(item => item.nodeId === node.id);
    if (!existing && references.length + attachments.length >= 6) {
      onAttachmentLimit();
      return;
    }
    const title = nodeMentionName(node.title);
    const taken = (name: string) => references.some(item => item.mention === name);
    const sameName = nodes.some(other => other.id !== node.id && nodeMentionName(other.title) === title);
    let name = sameName || taken(title) ? `${title} · ${node.id.slice(-8)}` : title;
    if (taken(name)) name = `${title} · ${node.id}`;
    const token = directorReferenceElement(existing ?? { kind: "node", nodeId: node.id, name: node.title.slice(0, 128), mention: name });

    const saved = target && target.range.toString() === target.raw ? target.range : rememberCaret();
    const range = saved && input.contains(saved.commonAncestorContainer) ? saved.cloneRange() : document.createRange();
    if (!input.contains(range.commonAncestorContainer)) {
      range.selectNodeContents(input);
      range.collapse(false);
    }
    const after = document.createTextNode(" ");
    const fragment = document.createDocumentFragment();
    fragment.append(token, after);
    range.deleteContents();
    range.insertNode(fragment);
    range.setStart(after, after.length);
    range.collapse(true);
    input.focus();
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
    caret.current = range.cloneRange();
    publishInput();
  }

  function pick(node?: EngineNode) {
    if (node) insertNode(node, mention);
    else onStartPick(chosen => insertNode(chosen, mention));
    setMention(undefined);
  }
  useImperativeHandle(mentionRef, () => ({
    pickNode(node) {
      if (!shown) return false;
      pick(node);
      return true;
    },
  }));
  useEffect(() => {
    onMentionActive(shown);
    if (!shown) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMention(undefined);
    };
    window.addEventListener("keydown", dismiss);
    return () => {
      onMentionActive(false);
      window.removeEventListener("keydown", dismiss);
    };
  }, [shown, onMentionActive]);

  return <form className="director-compose" onSubmit={event => { event.preventDefault(); onSend(); }}
    onPaste={event => {
      const pasted = Array.from(event.clipboardData.files);
      if (pasted.length && !locked) { event.preventDefault(); onUpload(pasted); }
    }}>
    {!!attachments.length && <div className="director-attachments" aria-label="已添加素材">
      {attachments.map((attachment, index) => <span className="director-attachment" key={attachment.name + "-" + index}>
        {attachment.kind === "image" && <img src={attachment.url} alt="" />}
        <span title={attachment.name}>{attachment.name}</span>
        <button type="button" title="移除" aria-label={"移除 " + attachment.name} disabled={locked} onClick={() => onRemove(index)}><X size={13} /></button>
      </span>)}
    </div>}
    {picking && <div className="director-picking" role="status">
      <span>在画布上点选要引用的节点</span>
      <button type="button" onClick={onCancelPick}>取消</button>
    </div>}
    {shown && <div className="director-mention-list" id={listId} role="listbox" aria-label="引用节点">
      <button type="button" role="option" id={listId + "-0"} aria-selected={!highlighted}
        className="director-menu-option" onPointerDown={event => event.preventDefault()} onClick={() => pick()}>
        <MousePointer2 size={15} /><span>在画布上点选节点</span>
      </button>
      {options.map((node, index) => <button type="button" role="option" key={node.id} id={listId + "-" + (index + 1)}
        className="director-menu-option" aria-selected={highlighted === index + 1}
        onPointerDown={event => event.preventDefault()} onClick={() => pick(node)}>
        <span>{node.title}<small>{node.id === selectedId && "当前选中 · "}
          {node.params.shotNumber ? "第 " + node.params.shotNumber + " 镜 · " : ""}
          {catalog.engines[node.engine as keyof typeof catalog.engines]?.title ?? node.engine}
          {options.some(other => other.id !== node.id && other.title === node.title) && " · " + node.id.split(":").at(-1)?.slice(-8)}
        </small></span>
      </button>)}
    </div>}
    <div ref={editor} className="director-input" role="textbox" aria-multiline="true" contentEditable={locked ? false : "plaintext-only"}
      aria-label="发消息给小导" data-placeholder="发消息给小导，输入 @ 引用节点" data-empty={!value.length}
      aria-autocomplete="list" aria-controls={shown ? listId : undefined}
      aria-activedescendant={shown ? listId + "-" + highlighted : undefined}
      onInput={() => { publishInput(); updateMention(); }}
      onPointerUp={rememberCaret}
      onClick={event => {
        const button = event.target instanceof Element ? event.target.closest("button") : null;
        const token = button?.closest<HTMLElement>(".director-inline-reference");
        if (!token?.dataset.nodeId) return;
        if (!button?.classList.contains("director-reference-remove")) onLocateNode(token.dataset.nodeId);
        else if (!locked) {
          token.remove();
          publishInput();
          editor.current?.focus();
        }
      }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.target instanceof HTMLButtonElement) return;
        if (shown && ["ArrowUp", "ArrowDown", "Enter", "Escape"].includes(event.key)) {
          event.preventDefault();
          if (event.key === "Escape") setMention(undefined);
          else if (event.key === "Enter") pick(options[highlighted - 1]);
          else {
            const count = options.length + 1;
            setActiveOption((highlighted + (event.key === "ArrowDown" ? 1 : count - 1)) % count);
          }
          return;
        }
        if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); onSend(); }
      }} />
    <input type="file" ref={files} multiple hidden accept=".txt,.md,image/*,video/*,.wav" onChange={event => {
      onUpload(Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = "";
    }} />
    <div className="director-compose-toolbar">
      <div className="director-compose-left">
        <ComposerMenu label="添加素材" disabled={locked} trigger={<Plus size={19} />}>
          {close => <>
            <MenuOption onClick={() => { close(); files.current?.click(); }}><Paperclip size={16} /><span>上传文件</span></MenuOption>
            {!!nodes.length && <MenuOption onClick={() => { close(); onStartPick(node => insertNode(node)); }}><MousePointer2 size={16} /><span>引用画布节点</span></MenuOption>}
            <MenuOption onClick={() => { close(); onImportScript(attachments.filter(item => item.kind === "text")
              .map(item => item.text).join("\n\n")); }}><FileText size={16} /><span>导入剧本并编排</span></MenuOption>
          </>}
        </ComposerMenu>
        <ComposerMenu label="小导处理模式" disabled={locked}
          trigger={<><span>{directorModeLabels[mode]}</span><ChevronDown size={13} /></>}>
          {close => modeOptions.map(([key, detail]) => <MenuOption key={key} selected={mode === key} onClick={() => { onMode(key); close(); }}>
            <span>{directorModeLabels[key]}<small>{detail}</small></span>
          </MenuOption>)}
        </ComposerMenu>
        <ComposerMenu label="执行策略" disabled={locked}
          trigger={<><span>{directorStrategyLabels[strategy]}</span><ChevronDown size={13} /></>}>
          {close => strategyOptions.map(([key, detail]) => <MenuOption key={key} selected={strategy === key} onClick={() => { onStrategy(key); close(); }}>
            <span>{directorStrategyLabels[key]}<small>{detail}</small></span>
          </MenuOption>)}
        </ComposerMenu>
        <button type="button" role="switch" aria-checked={autoRun} disabled={locked}
          className={autoRun ? "director-tool director-autorun-toggle is-active" : "director-tool director-autorun-toggle"}
          title="开启后非高风险提案与工作流运行免确认直接执行（高风险与删改仍需确认）"
          onClick={() => onAutoRun(!autoRun)}>
          <Zap size={13} /><span>{autoRun ? "免确认·开" : "免确认"}</span>
        </button>
      </div>
      <div className="director-compose-right">
        <ModelMenu label={mode === "analysis" ? "小导重分析模型" : "小导快模型"} model={modelId}
          choices={models.length ? models : [unconfigured]} disabled={locked}
          onChange={onModel} reasoning={mode === "chat" ? undefined : {
            preset: mode === "analysis" ? "vision" : "creative",
            fallbackEffort: mode === "analysis" ? "high" : "none",
            value: effort, onChange: onEffort,
          }} />
        {thinking ? <button type="button" className="director-send" aria-label="停止回复" onClick={onStop}><Square size={14} /></button>
          : <button type="submit" className="director-send" aria-label="发送消息"
            disabled={locked || !attachments.length && !value.some(part => typeof part !== "string" || part.trim())}><ArrowUp size={19} /></button>}
      </div>
    </div>
  </form>;
}

