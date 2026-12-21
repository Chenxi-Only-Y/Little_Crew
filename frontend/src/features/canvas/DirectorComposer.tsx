import { Modal } from "../../shared/ui/primitives";
import { documentAccept, documentHint } from "../../shared/api/documents";
import { directorAttachmentLimit, episodeScriptLimit } from "../../shared/productionLimits";
import { useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { ArrowUp, Check, SlidersHorizontal, FileText, MousePointer2, Paperclip, Plus, Square, X } from "lucide-react";
import catalog from "../../../../contracts/engines.json" with { type: "json" };
import type { CanvasModelChoice } from "../../shared/api/client";
import type { EngineNode } from "./enginePlan";
import { ModelMenu, type Effort } from "./ModelTuning";
import { directorInputReferences, directorReferenceElement, readDirectorInput, type DirectorInputPart, type DirectorNodeReference } from "./directorInput";

export type DirectorAttachment =
  | { kind: "text"; name: string; text: string; label?:string; notice?:string; pages?:number }
  | { kind: "image" | "video" | "audio"; name: string; url: string }
  | DirectorNodeReference;
type MentionRange = { range: Range; raw: string };
export type DirectorMode = "auto" | "chat" | "orchestration" | "analysis";
export type DirectorAutomation = "suggest" | "low" | "authorized";
const scopeLabels = { auto: "自动", work: "作品", season: "本季", episode: "本集", node: "选中节点" };
export type DirectorScope = keyof typeof scopeLabels;
export const directorModeLabels: Record<DirectorMode, string> = { auto: "标准", chat: "简短", orchestration: "标准", analysis: "重分析" };
const automationLevels = ["suggest", "low", "authorized"] as const;
const automationLabels = { suggest: "只建议", low: "低风险自动", authorized: "授权内自动" };
const modeOptions = [
  ["auto", "日常对话与画布调度"],
  ["chat", "简短回复，较短上下文"],
  ["analysis", "更长上下文，分析前确认"],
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
        if (event.newState === "open") event.currentTarget.querySelector<HTMLElement>("button, input")?.focus();
      }}>{children(() => menu.current?.hidePopover())}</div>
  </>;
}

function MenuOption({ children, onClick, selected }: { children: ReactNode; onClick: () => void; selected?: boolean }) {
  return <button type="button" className="director-menu-option" aria-pressed={selected} onClick={onClick}>
    {children}{selected && <Check size={14} />}
  </button>;
}

const unconfigured = { id: "", title: "未配置云端模型", provider: "默认" };

export function DirectorComposer({ value, scope = "auto", onScope, mentionRef, onMentionActive, onChange, onSend, onStop, onUpload, onImportScript, onAttachmentLimit,
  onRemove, onEditDocument, mode, onMode, automation, onAutomation, models, modelId, onModel, effort, onEffort, attachments, nodes, disabled,
  thinking, uploading, selectedId, picking, onStartPick, onCancelPick, onLocateNode }: {
  value: DirectorInputPart[]; onChange: (parts: DirectorInputPart[]) => void;
  scope?: DirectorScope; onScope?: (scope: DirectorScope) => void;
  mentionRef: Ref<DirectorMentionHandle>; onMentionActive: (active: boolean) => void;
  onSend: () => void; onStop: () => void; onUpload: (files: File[]) => void; onImportScript: (script?: string) => void;
  onAttachmentLimit: () => void; onRemove: (index: number) => void; onEditDocument:(index:number,text:string)=>void;
  mode: DirectorMode; onMode: (mode: DirectorMode) => void;
  automation: DirectorAutomation; onAutomation: (next: DirectorAutomation) => void;
  models: CanvasModelChoice[]; modelId: string;
  onModel: (model: string) => void; effort?: Effort; onEffort: (effort?: Effort) => void;
  attachments: DirectorAttachment[]; nodes: EngineNode[]; disabled: boolean; thinking: boolean; uploading: boolean;
  selectedId?: string | null; picking: boolean; onStartPick: (pick: (node: EngineNode) => void) => void;
  onCancelPick: () => void; onLocateNode: (id: string) => void;
}) {
  const files = useRef<HTMLInputElement>(null);
  const [review,setReview]=useState<{index:number;text:string;name:string;notice?:string;label?:string}>();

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
    if (!existing && references.length + attachments.length >= directorAttachmentLimit) {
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
    onDragOver={event=>{if(event.dataTransfer.types.includes("Files")) event.preventDefault();}}
    onDrop={event=>{
      if(!event.dataTransfer.files.length) return;
      event.preventDefault(); event.stopPropagation();
      if (!locked) onUpload(Array.from(event.dataTransfer.files));
    }}
    onPaste={event => {
      const pasted = Array.from(event.clipboardData.files);
      if (pasted.length && !locked) { event.preventDefault(); onUpload(pasted); }
    }}>
    {uploading && <small className="director-reading" role="status">正在读取附件…</small>}
    {review && <Modal open title={review.name} onOpenChange={open=>{if(!open) setReview(undefined);}}>
      <div className="director-document">
        <small>{review.label || "文档"} · {review.text.length.toLocaleString()} 字</small>
        {review.notice && <p role="status">{review.notice}</p>}
        <textarea aria-label="识别正文" rows={14} value={review.text} maxLength={episodeScriptLimit}
          onChange={event=>setReview({...review,text:event.target.value})}/>
        <footer><button type="button" onClick={()=>setReview(undefined)}>取消</button>
          <button type="button" disabled={locked||!review.text.trim()} onClick={()=>{
            onEditDocument(review.index,review.text); setReview(undefined);
          }}>保留正文</button></footer>
      </div>
    </Modal>}
    {!!attachments.length && <div className="director-attachments" aria-label="已添加素材">
      {attachments.map((attachment, index) => <span className="director-attachment" key={attachment.name + "-" + index}>
        {attachment.kind === "image" && <img src={attachment.url} alt="" />}
        {attachment.kind==="text" ? <button type="button" className="director-doc-open" disabled={locked}
          title={attachment.notice || "查看和修正识别正文"} aria-label={"查看正文 "+attachment.name}
          onClick={()=>setReview({index,...attachment})}>
          <FileText size={14}/><span>{attachment.name}</span>
          <small>{attachment.notice?"待核对":attachment.label}</small>
        </button>:<span title={attachment.name}>{attachment.name}</span>}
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
    <input type="file" ref={files} multiple hidden accept={documentAccept+",image/*,video/*,.wav"} title={documentHint} onChange={event => {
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
        {onScope && <ComposerMenu label="操作范围" disabled={locked} trigger={<span>{scopeLabels[scope]} ▾</span>}>
          {close => <>
            <div className="director-preference-heading">操作范围</div>
            {(Object.keys(scopeLabels) as DirectorScope[]).map(key =>
              <MenuOption key={key} selected={scope === key} onClick={() => { onScope(key); close(); }}>
                <span>{scopeLabels[key]}<small>{({
                  auto: "按当前要求和画布判断", work: "共享设定、角色与素材", season: "分集计划、整季进度与调度",
                  episode: "只修改当前集", node: selectedId ? "只修改选中节点" : "请先选中画布节点",
                })[key]}</small></span>
              </MenuOption>)}
          </>}
        </ComposerMenu>}
        <ComposerMenu label="对话设置" disabled={locked}
          trigger={<><SlidersHorizontal size={16} />{!onScope && <span>{automation === "suggest"
            ? directorModeLabels[mode] : automationLabels[automation]}</span>}</>}>
          {() => <>
            <div className="director-preference-heading">回复深度</div>
            {modeOptions.map(([key, detail]) => <MenuOption key={key}
              selected={mode === key || mode === "orchestration" && key === "auto"} onClick={() => onMode(key)}>
              <span>{directorModeLabels[key]}<small>{detail}</small></span>
            </MenuOption>)}
            <div className="director-automation-level">
              <div className="director-preference-heading">执行权限</div>
              <input type="range" min={0} max={2} step={1} value={automationLevels.indexOf(automation)}
                aria-label="自动化程度" aria-valuetext={automationLabels[automation]}
                onChange={event => onAutomation(automationLevels[event.currentTarget.valueAsNumber])} />
              <div>{automationLevels.map(level => <button type="button" key={level} aria-pressed={level === automation}
                onClick={() => onAutomation(level)}>{automationLabels[level]}</button>)}</div>
              <small>{automation === "authorized" ? "增加本地批量、重试、返工和暂停、继续。计费和高风险操作需确认。"
                : automation === "low" ? "自动应用低风险编辑和本地单目标运行，重试和批量运行需确认。" : "先展示方案，确认后再执行。"}</small>
            </div>
          </>}
        </ComposerMenu>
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

