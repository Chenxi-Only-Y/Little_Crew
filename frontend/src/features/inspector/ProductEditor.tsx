import { ArrowDownToLine, ArrowLeft, ArrowUp, Boxes, ChevronDown, Clapperboard, FileText, ImageIcon, SlidersHorizontal, Trash2, Upload, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import type { TextModel } from "../crew/roles";
import { dependencyLabel, type InputDependency } from "../crew/dependencies";
import { Button } from "../../shared/ui/primitives";
import type { ImageServiceChoice } from "../../shared/api/client";
import type { BoardItem } from "../../shared/workspace";
import { imageFormats, resolveImageSettings, type CardConfig, type ImageFormat, type ProductVersion } from "../canvas/graphDraft";
import type { GroupCard } from "../canvas/workflowPresentation";

export type EditorProps = {
  item: BoardItem;
  config: CardConfig;
  onChange: (config: Partial<CardConfig>) => void;
  imageDefaults?: boolean;
  owner?: BoardItem;
  ownerConfig?: CardConfig;
  textModels?: TextModel[];
  imageServices?: ImageServiceChoice[];
  finalPrompt?: string;
  versions?: ProductVersion[];
  previewId?: string;
  selectedId?: string;
  onPreview?: (id: string) => void;
  onUse?: (id: string) => void;
  onGenerate?: () => void;
  generating?: boolean;
  error?: string;
};

function ModelSelect({ config, onChange, imageServices = [], crew }: Pick<EditorProps, "config" | "onChange" | "imageServices"> & { crew?: boolean }) {
  const value = config.model === "z-image-turbo" ? "" : config.model || "";
  return <select aria-label="出图模型" value={value}
    onChange={event => onChange({ model: imageServices.find(service => service.id === event.target.value)?.id })}>
    <option value="">{crew ? "项目默认出图" : "继承默认出图"}</option>
    {value && !imageServices.some(service => service.id === value) && <option value={value} disabled>已移除的出图模型</option>}
    {imageServices.map(service => <option key={service.id} value={service.id}>{service.title}</option>)}
  </select>;
}

function ParameterNumber({ label, value, fallback, min, max, step = 1, onChange }: {
  label: string; value?: number; fallback?: number; min: number; max: number; step?: number;
  onChange: (next?: number) => void;
}) {
  return <label>{label}
    <input type="number" value={value ?? ""} placeholder={fallback == null ? "自动" : String(fallback)}
      min={min} max={max} step={step}
      onChange={event => onChange(event.target.value === "" ? undefined : event.target.valueAsNumber)} />
  </label>;
}

function ImageNumbers({ config, ownerConfig, onChange }: Pick<EditorProps, "config" | "ownerConfig" | "onChange">) {
  const image = config.image || {};
  const defaults = resolveImageSettings({ format: config.format }, ownerConfig || {});
  const fields: Array<{ key: "width" | "height" | "steps" | "seed"; label: string; min: number; max: number; step?: number }> = [
    { key: "width", label: "宽度（px）", min: 256, max: 1536, step: 8 },
    { key: "height", label: "高度（px）", min: 256, max: 1536, step: 8 },
    { key: "steps", label: "采样步数", min: 1, max: 50 },
    { key: "seed", label: "种子", min: 0, max: 2147483647 },
  ];
  return <div className="parameter-grid image-parameter-numbers">
    {fields.map(({ key, ...field }) => <ParameterNumber key={key} {...field} value={image[key]}
      fallback={defaults[key]} onChange={value => onChange({ image: { ...image, [key]: value } })} />)}
  </div>;
}

function NegativePrompt({ config, ownerConfig, onChange, hideLabel }: Pick<EditorProps, "config" | "ownerConfig" | "onChange"> & { hideLabel?: boolean }) {
  return <label className="parameter-prompt">{!hideLabel && "负面提示词"}
    <textarea aria-label="负面提示词" rows={1} value={config.image?.negativePrompt ?? ""} maxLength={5000}
      placeholder={ownerConfig?.image?.negativePrompt || "例如：过曝、模糊、文字水印"}
      onChange={event => onChange({ image: { ...config.image, negativePrompt: event.target.value || undefined } })} />
  </label>;
}

function CrewEditor({ item, config, onChange, imageDefaults, textModels, imageServices }: EditorProps) {
  const llm = config.llm || {};
  const [mode, setMode] = useState<"text" | "image">(imageDefaults ? "image" : "text");
  const text = textModels && (!imageDefaults || mode === "text");
  const sceneDesign = item.roleId === "scene_designer";
  function updateLlm(patch: Partial<NonNullable<CardConfig["llm"]>>) {
    onChange({ llm: { ...llm, ...patch } });
  }
  return <section className="product-editor" aria-label="职业参数">
    {textModels && imageDefaults && <div className="crew-config-tabs" role="group" aria-label="参数类型">
      <Button type="button" variant="ghost" aria-pressed={mode === "image"} onClick={() => setMode("image")}><ImageIcon size={14} />出图</Button>
      <Button type="button" variant="ghost" aria-pressed={mode === "text"} onClick={() => setMode("text")}>
        <FileText size={14} />{sceneDesign ? "场景设定" : "文本"}
      </Button>
    </div>}
    {text ? <div className="role-parameter-set">
      {sceneDesign && <p className="parameter-purpose">运行本集时，从终稿剧本整理每场戏的空间、材质、道具、配色和年代。</p>}
      <label className="parameter-main-prompt">追加提示词
        <textarea rows={2} value={llm.prompt || ""} maxLength={5000}
          onChange={event => updateLlm({ prompt: event.target.value })}
          placeholder={sceneDesign ? "例如：站台保留两处出入口，以冷灰色为主" : "补充这个职业的创作或审查要求"} />
      </label>
      <div className="parameter-model-row">
        <label>文本模型
          <select value={llm.model || ""} onChange={event => updateLlm({ model: event.target.value || undefined })}>
            <option value="">使用职业默认模型</option>
            {llm.model && !textModels.some(model => model.id === llm.model) && <option value={llm.model}>{llm.model}</option>}
            {textModels.map(model => <option key={model.id} value={model.id}>
              {model.title}{model.configured ? "" : " · 未配置密钥"}
            </option>)}
          </select>
        </label>
        <label className="parameter-switch"><input type="checkbox" checked={!!llm.enabled}
          onChange={event => updateLlm({ enabled: event.target.checked })} /> {sceneDesign ? "用模型生成设定" : "单集启用 LLM"}</label>
      </div>
      <div className="parameter-grid">
        <ParameterNumber label="温度" value={llm.temperature} min={0} max={2} step={0.05} onChange={temperature => updateLlm({ temperature })} />
        <ParameterNumber label="超时（秒）" value={llm.timeout} fallback={120} min={10} max={600} onChange={timeout => updateLlm({ timeout })} />
        <ParameterNumber label="重试次数" value={llm.retries} fallback={2} min={0} max={5} onChange={retries => updateLlm({ retries })} />
      </div>
    </div> : imageDefaults && <div className="role-parameter-set">
      <label className="parameter-main-prompt">通用出图提示词
        <textarea rows={2} value={config.prompt || ""} maxLength={5000}
          onChange={event => onChange({ prompt: event.target.value })} placeholder="供这个职业负责的图片产物继承" />
      </label>
      <div className="image-parameter-line">
        <label>出图模型 <ModelSelect config={config} onChange={onChange} imageServices={imageServices} crew /></label>
        <ImageNumbers config={config} onChange={onChange} />
      </div>
      <details className="crew-negative-prompt">
        <summary>负面提示词</summary>
        <NegativePrompt config={config} onChange={onChange} hideLabel />
      </details>
    </div>}
  </section>;
}

const inputStatus = { linked: "已就绪", waiting: "待产物", available: "可连接", missing: "待连接" } as const;

function CrewHandoffs({ inputs, outputs }: { inputs?: InputDependency[]; outputs?: string[] }) {
  return <div className="crew-handoffs" role="group" aria-label="职业能力依赖">
    <div className="crew-handoff">
      <h3>输入</h3>
      {inputs?.length ? <ul>{inputs.map(input => {
        const state = input.status === "missing" && input.optional ? "可选" : inputStatus[input.status];
        return <li key={input.type} className={`crew-handoff-input crew-handoff-input--${input.status}`} data-optional={input.optional || undefined}
          title={input.status === "waiting" ? "已连线，等待上游产物" : state}>
          <i aria-hidden="true" /><span>{dependencyLabel(input.type)}</span><small>{state}</small>
        </li>;
      })}</ul> : <span className="crew-handoff-empty">—</span>}
    </div>
    <div className="crew-handoff">
      <h3>输出</h3>
      {outputs?.length ? <ul className="crew-handoff-outputs">{outputs.map(output =>
        <li key={output}>{dependencyLabel(output)}</li>)}</ul> : <span className="crew-handoff-empty">—</span>}
    </div>
  </div>;
}

function ArtifactDocument({ item, url, onSave }: { item: BoardItem; url?: string; onSave: (value: string) => void }) {
  const [edit, setEdit] = useState<string>();
  const [content, setContent] = useState<string>();
  const [error, setError] = useState("");
  const brief = item.artifactType === "episode.brief";
  const limit = 160000;
  const value = edit ?? item.document ?? content ?? "";
  useEffect(() => {
    if (!url || item.document !== undefined) return;
    const request = new AbortController();
    void fetch(url, { signal: request.signal }).then(async response => {
      if (!response.ok) throw new Error();
      const blob = await response.blob();
      if (blob.size > limit) {
        setError("文件较大，可下载后查看。");
        return;
      }
      setContent(await blob.text());
    }).catch(() => { if (!request.signal.aborted) setError("无法预览此文件，可尝试下载。"); });
    return () => request.abort();
  }, [url, item.document]);
  return <form className="composer-document" onSubmit={event => {
    event.preventDefault();
    const next = value.trim();
    if (!brief) {
      try {
        const parsed = JSON.parse(next);
        if (!parsed || typeof parsed !== "object") throw new Error();
      } catch { setError("请输入有效的 JSON 对象或数组。"); return; }
    }
    onSave(next);
    setEdit(undefined);
    setError("");
  }}>
    <textarea rows={brief ? 3 : 4} aria-label={brief ? "本集简报" : item.title + "内容"} maxLength={limit}
      placeholder={brief ? "填写系列交接内容，独立单集可留空。" : "输入结构化 JSON，或上传对应文件。"}
      value={value} onChange={event => { setEdit(event.target.value); setError(""); }} />
    <div>
      {error && <span className="form-error" role="alert">{error}</span>}
      <Button type="submit" disabled={edit === undefined || (!brief && !value.trim())}>保存到画布</Button>
    </div>
  </form>;
}

function downloadDocument(item: BoardItem) {
  const body = item.document;
  if (!body) return;
  const brief = item.artifactType === "episode.brief";
  const url = URL.createObjectURL(new Blob([body], { type: brief ? "text/plain;charset=utf-8" : "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = item.title + (brief ? ".txt" : ".json");
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ProductComposer({ item, editor, onClose, details, dependencies, outputs, onUpload, onDelete, uploadUrl,
  group, onSelect, slots, onAddSlot, onSaveDocument, reviewSource, roleSummary, uploadLabel = "上传文件" }: {
  item: BoardItem; editor?: EditorProps; onClose: () => void; details: (handoffs?: ReactNode) => ReactNode;
  dependencies?: InputDependency[]; outputs?: string[];
  onUpload?: () => void; onDelete: () => void; uploadUrl?: string;
  group?: GroupCard; onSelect: (id: string) => void;
  slots?: Array<{ type: string; label: string; candidates: BoardItem[]; canCreate: boolean }>;
  onAddSlot: (type: string, existing?: string) => void;
  onSaveDocument?: (document: string) => void;
  reviewSource?: { id: string; stale: boolean };
  roleSummary?: string;
  uploadLabel?: string;
}) {
  const film = item.kind === "film";
  const crew = item.kind === "crew";
  const crewHeader = crew ? item : group?.members.find(member => member.item.kind === "crew")?.item;
  const hasParameters = crew && editor && (editor.textModels !== undefined || editor.imageDefaults);
  const stablePanel = group || hasParameters || (!crew && editor);
  const [advanced, setAdvanced] = useState(false);
  const body = useRef<HTMLDivElement>(null);
  const handoffs = <CrewHandoffs inputs={dependencies} outputs={outputs} />;
  const download = item.document ? undefined : item.media?.video || item.media?.image || uploadUrl;
  const preview = editor?.versions?.find(version => version.id === editor.previewId);
  const characterReference = item.artifactType === "character.anchor_set"
    || (!item.artifactType && item.ownerId === "crew:character_designer");
  const deleteLabel = crew ? "删除职业" : group ? "删除当前内容" : "删除卡片";
  const deleteButton = <Button type="button" variant="ghost" className="icon-button" onClick={onDelete}
    aria-label={deleteLabel} title={deleteLabel}><Trash2 size={16} /></Button>;
  const closeLabel = crewHeader ? "收起职业面板" : "收起产物编辑器";
  const closeButton = <Button type="button" variant="ghost" className="composer-close icon-button"
    aria-label={closeLabel} title={closeLabel} onClick={onClose}><X size={16} /></Button>;
  const artifactActions = <div className="composer-artifact-actions">
    {onUpload && <Button type="button" className="composer-upload" onClick={onUpload}><Upload size={14} />{uploadLabel}</Button>}
    {download && <Button asChild variant="ghost" className="icon-button">
      <a download={download === uploadUrl && item.upload ? item.upload.name : true} href={download}
        aria-label="下载产物" title="下载产物"><ArrowDownToLine size={15} /></a>
    </Button>}
    {item.document && <Button type="button" variant="ghost" className="icon-button" aria-label="下载产物" title="下载产物"
      onClick={() => downloadDocument(item)}><ArrowDownToLine size={15} /></Button>}
    <Button type="button" variant="ghost" className="composer-delete" aria-label={deleteLabel} title={deleteLabel}
      onClick={onDelete}><Trash2 size={15} />删除</Button>
    {closeButton}
  </div>;
  return <section className={["product-composer glass", crewHeader && "crew-composer", stablePanel && "product-composer--stable"].filter(Boolean).join(" ")}
    aria-label={crewHeader ? "职业面板" : "画布产物编辑器"} onKeyDown={event => {
    if (event.key === "Escape" && !event.defaultPrevented) { event.preventDefault(); onClose(); }
  }}>
    {crewHeader ? <header className="crew-composer-heading">
      <span className="crew-composer-mark"><Boxes size={17} /></span>
      <div className="crew-composer-title"><h2>{crewHeader.title}</h2><span>{crewHeader.label}</span></div>
      {crew ? <div className="crew-composer-actions">{deleteButton}{closeButton}</div> : artifactActions}
      {(roleSummary || crewHeader.description) && <p>{roleSummary || crewHeader.description}</p>}
    </header> : <header className="composer-heading">
      {film ? <Clapperboard size={16} /> : <ImageIcon size={16} />}
      <strong title={item.title}>{group?.title || item.title}</strong>
      {editor?.owner && <span className="composer-owner">{editor.owner.title}</span>}
      {artifactActions}
    </header>}
    {group && <div className="composer-group-tabs" role="group" aria-label={group.title + "内容"}>
      {group.members.map(member => <Button type="button" key={member.item.id} variant="ghost" aria-pressed={member.item.id === item.id}
        onClick={() => onSelect(member.item.id)}>{member.label}</Button>)}
    </div>}
    <div className="composer-body" ref={body}>
      {reviewSource && <div className="composer-review-source">
        <Button variant="ghost" type="button" onClick={() => onSelect(reviewSource.id)}>查看送审初稿</Button>
        {reviewSource.stale && <span role="status">初稿已更新，当前意见对应旧版本。</span>}
      </div>}
      {onSaveDocument && <ArtifactDocument key={uploadUrl} item={item} url={uploadUrl} onSave={onSaveDocument} />}
      {!!slots?.length && <details className="composer-details">
        <summary>补充卡片内容</summary>
        <div className="composer-group-add">
          {slots.map(slot => <div key={slot.type}>
            {slot.canCreate && <Button type="button" onClick={() => onAddSlot(slot.type)}>新建{slot.label}</Button>}
            {!!slot.candidates.length && <select aria-label={"关联已有" + slot.label} value=""
              onChange={event => { if (event.target.value) onAddSlot(slot.type, event.target.value); }}>
              <option value="">关联已有{slot.label}</option>
              {slot.candidates.map(candidate => <option key={candidate.id} value={candidate.id}>{candidate.title}</option>)}
            </select>}
          </div>)}
        </div>
      </details>}
      {crew && <>
        {hasParameters ? <div className="crew-composer-parameters"><CrewEditor {...editor} /></div> : handoffs}
      </>}
      {!crew && editor && <>
        <form className="composer-form" onSubmit={event => { event.preventDefault(); editor.onGenerate?.(); }}>
          <div className="composer-form-fields">{advanced ? <div className="composer-inline-settings" role="group" aria-label="高级参数">
            <label>产物名称 <input value={editor.config.title ?? item.title} maxLength={80}
              onChange={event => editor.onChange({ title: event.target.value })} /></label>
            {editor.owner && <label className="editor-checkbox">
              <input type="checkbox" checked={!!editor.config.independent}
                onChange={event => editor.onChange({ independent: event.target.checked })} /> 使用独立提示词
            </label>}
            <NegativePrompt config={editor.config} ownerConfig={editor.ownerConfig} onChange={editor.onChange} />
            {editor.finalPrompt && <details className="editor-prompt-preview"><summary>实际提示词</summary><p>{editor.finalPrompt}</p></details>}
          </div> : <>
            <textarea aria-label="产物提示词" rows={2} value={editor.config.prompt || ""} maxLength={5000}
              placeholder={characterReference ? "描述角色的五官、发型、服装和气质…" : "描述画面、构图或光线…"}
              onChange={event => editor.onChange({ prompt: event.target.value })} />
            <div className="image-parameter-line">
              <div className="image-composer-models">
                <label>出图模型 <ModelSelect config={editor.config} onChange={editor.onChange} imageServices={editor.imageServices} /></label>
                <label>画幅
                  <select value={editor.config.format || ""}
                    onChange={event => editor.onChange({ format: (event.target.value || undefined) as ImageFormat | undefined,
                      image: { ...editor.config.image, width: undefined, height: undefined } })}>
                    <option value="">继承</option>
                    {Object.keys(imageFormats).map(format => <option key={format}>{format}</option>)}
                  </select>
                </label>
              </div>
              <ImageNumbers config={editor.config} ownerConfig={editor.ownerConfig} onChange={editor.onChange} />
            </div>
          </>}</div>
          <footer className="composer-toolbar">
            <Button type="button" variant="ghost" className="composer-settings" onClick={() => {
              setAdvanced(!advanced);
              body.current?.scrollTo({ top: 0 });
            }}>
              {advanced ? <><ArrowLeft size={14} />返回常用参数</> : <><SlidersHorizontal size={14} />高级参数</>}
            </Button>
            <Button type="submit" variant="primary" className="composer-submit" disabled={editor.generating || !editor.finalPrompt}>
              {editor.generating ? "生成中…" : editor.versions?.length ? "生成新版本" : "生成图片"}<ArrowUp size={15} />
            </Button>
          </footer>
        </form>
        {editor.error && <p className="form-error composer-error" role="alert">{editor.error}</p>}
        {editor.versions && (editor.versions.length > 1 || (editor.versions.length === 1 && !!(preview?.prompt || preview?.settings))) && <details className="composer-versions">
          <summary><ChevronDown size={14} />版本 <span>{editor.versions.length}</span>{item.versionBadge && <small>{item.versionBadge}</small>}</summary>
          <div className="product-version-list" role="group" aria-label="产物版本">
            {editor.versions.map((version, index) => <button type="button" key={version.id}
              aria-pressed={version.id === editor.previewId} onClick={() => editor.onPreview?.(version.id)}>
              {version.media.image && <img src={version.media.image} alt="" loading="lazy" />}
              <span>V{index + 1}{version.id === editor.selectedId ? " · 已选用" : ""}</span>
            </button>)}
          </div>
          {preview?.settings && <p className="version-parameters">
            {preview.settings.width} × {preview.settings.height} · {preview.settings.steps} 步 · 种子 {preview.settings.seed}
          </p>}
          {preview?.prompt && <details className="editor-prompt-preview"><summary>此版本的提示词</summary><p>{preview.prompt}</p></details>}
          {preview && preview.id !== editor.selectedId &&
            <Button type="button" onClick={() => editor.onUse?.(preview.id)}>设为下游输入</Button>}
        </details>}
      </>}
      {details(hasParameters ? handoffs : undefined)}
    </div>
  </section>;
}
