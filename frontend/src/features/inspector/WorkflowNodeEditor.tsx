import { ArrowRight, Boxes, Clapperboard, FileText, Maximize2, Play, SlidersHorizontal, Trash2, Upload, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { uploadWorkflowFrame, type ImageServiceChoice, type NodeWorkflowResult } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import { statusLabel, type BoardItem } from "../../shared/workspace";
import { workflowContracts, workflowRoleOutputs, workflowRoles } from "../canvas/nodeWorkflow";
import { roleParamDefaults, roleParamFields, type RoleParamField } from "../canvas/nodeWorkflow";
import { firstFrameDesigner, workflowConsumers, workflowPorts } from "../canvas/workflowContracts";
import type { CardConfig } from "../canvas/graphDraft";
import { artifactHint, dependencyLabel, type InputDependency } from "../crew/dependencies";
import type { TextModel } from "../crew/roles";
import { WorkflowProductPreview } from "./WorkflowProductPreview";

const inputStatus = { linked: "已就绪", waiting: "待产物", available: "待连接", missing: "待输入" };

export function WorkflowNodeEditor({ item, config, result, hasLinks, initialArtifact, outputConflicts, onOutput,
  running, onRun, dependencies, textModels, imageServices, shotOptions, onOpenPrevis, onChange, onDelete, onClose }: {
  item: BoardItem;
  config: CardConfig;
  result?: NodeWorkflowResult["nodes"][string];
  hasLinks: boolean;
  initialArtifact: boolean;
  outputConflicts: (type: string) => number;
  onOutput: (type: string) => void;
  running: boolean;
  onRun: (downstream?: boolean) => void;
  dependencies?: InputDependency[];
  textModels: TextModel[];
  imageServices: ImageServiceChoice[];
  shotOptions?: { shotId?: string; description?: string }[];
  onOpenPrevis?: () => void;
  onChange: (patch: Partial<CardConfig>) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const role = workflowRoles.find(role => role.id === item.roleId);
  const spec = item.roleId ? workflowContracts[item.roleId] : undefined;
  // 旧项目的 `legacyOutputs` 兼容已随旧画布一起删除（2026-11-23）：
  // 职位节点只列契约里声明的产物，产物卡只列它自己的类型。
  const outputs = item.roleId ? workflowRoleOutputs[item.roleId]
    : item.artifactType ? [item.artifactType] : undefined;
  const camera = item.roleId === "camera_operator";
  const previs = item.roleId === "previs";
  const frame = !item.roleId && item.artifactType === "shot.image";
  const ownedFrame = !!item.roleId && item.artifactType === "shot.image";
  const canUploadFrame = frame || ownedFrame;
  const linkedShotList = dependencies?.some(input => input.type === "shot.list" && ["linked", "waiting"].includes(input.status));
  const image = ["scene.image", "shot.image", "character.anchor_set"].includes(item.artifactType || "");
  const [tab, setTab] = useState<"parameters" | "artifact">(initialArtifact || frame ? "artifact" : "parameters");
  const [pendingOutput, setPendingOutput] = useState<string>();
  const hasPreview = !!(item.media || item.workflowAudio || item.document?.trim() || result?.status === "ready");
  const [fullPreview, setFullPreview] = useState(initialArtifact && hasPreview);
  const conflictCount = pendingOutput ? outputConflicts(pendingOutput) : 0;
  const changeOutput = (type: string) => {
    if (outputConflicts(type)) setPendingOutput(type);
    else { setPendingOutput(undefined); onOutput(type); }
  };
  const alternatives = workflowPorts(item.roleId, item.artifactType)?.any ?? [];
  // "这个节点到底产出什么、谁会用" —— 之前只有产物名（如「音频师方案」），
  // 看不出内容，也看不出有没有下游。这里把说明与消费者一起算出来展示。
  const currentOutput = pendingOutput ?? item.artifactType;
  const outputHint = artifactHint(currentOutput || "");
  const consumers = workflowConsumers(currentOutput);
  const requiredConsumers = consumers.filter(consumer => consumer.required);
  const optionalConsumers = consumers.filter(consumer => !consumer.required);
  // 职业参数（P0）：schema 里除了"已有专门控件"之外的字段在这里渲染；
  // 继承来的默认值显式标出来，避免"看着是空的、其实运行时用了默认"。
  const roleParamMap = roleParamFields(item.roleId);
  const inheritedParams = roleParamDefaults(item.roleId);
  const handledParamKeys = new Set(["model", "prompt", "shotBudget", "shotNumber", "title", "voice"]);
  const extraParamFields = Object.entries(roleParamMap).filter(([key]) => !handledParamKeys.has(key));
  const renderParamField = (key: string, field: RoleParamField) => {
    const value = params[key];
    const label = <span>{field.label}</span>;
    if (field.control === "switch") return (
      <label key={key}>{label}<input type="checkbox" checked={Boolean(value)}
        onChange={event => setParam(key, event.target.checked ? 1 : 0)} /></label>
    );
    if (field.control === "number") return (
      <label key={key} title={field.help || ""}>{label}
        <input type="number" min={field.min} max={field.max} step={field.step}
          value={value === undefined || value === null ? "" : String(value)}
          placeholder={field.default === null || field.default === undefined ? "" : `默认 ${String(field.default)}`}
          onChange={event => setParam(key, event.target.value === "" ? undefined : event.target.valueAsNumber)} />
      </label>
    );
    if (field.control === "select") return (
      <label key={key} title={field.help || ""}>{label}
        <select value={String(value ?? "")} onChange={event => setParam(key, event.target.value || undefined)}>
          {(field.options || [""]).map(option => <option key={option} value={option}>{option || "默认"}</option>)}
        </select>
      </label>
    );
    return (
      <label key={key} title={field.help || ""}>{label}
        <input type="text" value={value === undefined || value === null ? "" : String(value)}
          placeholder={field.help || ""}
          onChange={event => setParam(key, event.target.value || undefined)} />
      </label>
    );
  };
  const params = config.workflowParams ?? {};
  const shotNumber = Number(params.shotNumber ?? item.workflowShotNumber ?? 1);
  const setParam = (key: string, value: string | number | undefined) =>
    onChange({ workflowParams: { ...params, [key]: value } });
  const fileInput = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const requestedRun = useRef(false);
  useEffect(() => {
    if (running || !requestedRun.current) return;
    requestedRun.current = false;
    if (result?.status === "ready" && !previs) setTab("artifact");
  }, [running, result, previs]);
  const runNode = (downstream?: boolean) => {
    requestedRun.current = true;
    onRun(downstream);
  };
  async function saveFrame(file: File) {
    setUploading(true);
    setUploadError("");
    try {
      onChange({ workflowFrame: (await uploadWorkflowFrame(file)).frame });
      setTab(frame ? "artifact" : "parameters");
    }
    catch (error) { setUploadError(error instanceof Error ? error.message : String(error)); }
    finally { setUploading(false); }
  }
  return <section className="product-composer product-composer--stable glass workflow-editor" aria-label="工作流节点"
    onKeyDown={event => { if (event.key === "Escape" && !fullPreview) onClose(); }}>
    <header className="workflow-node-heading">
      <span className="workflow-node-icon">{role ? <Boxes size={19} /> : <FileText size={19} />}</span>
      <div className="workflow-node-title">
        <h2 title={item.title}>{item.title}</h2>
        <p>{[role?.department, item.label].filter(Boolean).join(" · ")}</p>
      </div>
      <div className="composer-artifact-actions workflow-node-tools">
        {canUploadFrame && <Button className="composer-upload" disabled={uploading || running} onClick={() => fileInput.current?.click()}>
          <Upload size={14} />{uploading ? "上传中…" : ownedFrame ? "上传图片" : "上传首帧"}
        </Button>}
        <Button variant="ghost" className="icon-button workflow-delete" aria-label="删除节点" title="删除节点" onClick={onDelete}><Trash2 size={15} /></Button>
        <Button variant="ghost" className="icon-button" aria-label="收起节点编辑器" onClick={onClose}><X size={16} /></Button>
      </div>
    </header>
    <div className="workflow-node-tabbar" aria-label="节点内容">
      <div className="workflow-node-tabs">
        {!frame && <Button variant="ghost" aria-pressed={tab === "parameters"} onClick={() => setTab("parameters")}>
          <SlidersHorizontal size={14} />参数
        </Button>}
        <Button variant="ghost" aria-pressed={tab === "artifact"} onClick={() => setTab("artifact")}>
          <FileText size={14} />产物
        </Button>
      </div>
      <div className="workflow-tab-actions">
        <span className="workflow-node-status" data-state={item.status}>{result?.status === "blocked" ? "待上游" : statusLabel[item.status]}</span>
        {tab === "artifact" && hasPreview && <Button variant="ghost" onClick={() => setFullPreview(true)}>
          <Maximize2 size={14} />完整查看
        </Button>}
      </div>
    </div>
    <div className="composer-body workflow-node-body" key={tab}>
      {(uploadError || result?.error) && <p className="form-error" role="status">{uploadError || result?.error}</p>}
      {tab === "artifact" ? !fullPreview && <WorkflowProductPreview item={item} result={result} /> : outputs ? <>
        {role && <p className="workflow-role-description">{role.summary}</p>}
        {alternatives.length > 0 && !dependencies?.some(input =>
          alternatives.includes(input.type) && (input.status === "linked" || input.status === "waiting")) &&
          <p className="workflow-role-description">接入 {alternatives.map(dependencyLabel).join(" 或 ")} 后可运行。</p>}
        <div className="workflow-editor-fields">
          {outputs.length > 1 && <label>产物类型
            <select value={pendingOutput ?? item.artifactType} onChange={event => changeOutput(event.target.value)}>
              {outputs.map(type => <option key={type} value={type}>{dependencyLabel(type)}</option>)}
            </select>
          </label>}
          {outputs.length > 1 && <p className="workflow-role-description">
            这个职位可产出 {outputs.length} 种产物（{outputs.map(dependencyLabel).join(" / ")}）——选哪种，这个节点就产哪种。
          </p>}
          {outputHint && <p className="workflow-role-description">{outputHint}</p>}
          <p className="workflow-role-description">
            下游：{consumers.length
              ? consumers.map(consumer => `${consumer.title}${consumer.required ? "" : "（可选）"}`).join("、")
              : "无（终端 / 留档产物）"}
            {consumers.length > 0 && requiredConsumers.length === 0 ? " —— 不连也能跑" : ""}
          </p>
          {spec?.model && <label>文本模型
            <select value={params.model || ""} onChange={event => setParam("model", event.target.value || undefined)}>
              <option value="">本地规则</option>
              {textModels.map(model => <option key={model.id} value={model.id} disabled={!model.configured && params.model !== model.id}>
                {model.title}{model.configured ? "" : " · 待配置"}</option>)}
            </select>
          </label>}
          {camera ? <>
            <label>时长（秒）
              <input type="number" min={1} max={6} step={0.1} value={config.workflowSeconds ?? ""} placeholder="2"
                onChange={event => onChange({ workflowSeconds: event.target.value === "" ? undefined : event.target.valueAsNumber })} />
            </label>
            <label>帧率
              <select value={config.workflowFps ?? 24} onChange={event => onChange({ workflowFps: Number(event.target.value) })}>
                {[12, 24, 30].map(rate => <option key={rate} value={rate}>{rate} FPS</option>)}
              </select>
            </label>
          </> : spec?.scene && <label>场次号
            <input type="number" min={1} max={999} step={1} value={config.workflowScene ?? ""} placeholder="全部场次"
              onChange={event => onChange({ workflowScene: event.target.value === "" ? undefined : event.target.valueAsNumber })} />
          </label>}
          {(ownedFrame || camera && linkedShotList) && <label>镜头序号
            {ownedFrame && shotOptions?.length ? <select value={shotNumber} onChange={event => setParam("shotNumber", Number(event.target.value))}>
              {shotNumber > shotOptions.length && <option value={shotNumber} disabled>镜头 {shotNumber} 已不在镜头表中</option>}
              {shotOptions.map((shot, index) => <option key={index} value={index + 1}>
                {String(index + 1).padStart(2, "0")}{shot.description ? " · " + shot.description.slice(0, 52) : ""}
              </option>)}
            </select> : <input type="number" min={1} max={200} placeholder={camera ? "沿用首帧" : "1"}
              value={params.shotNumber ?? item.workflowShotNumber ?? ""}
              onChange={event => setParam("shotNumber", event.target.value ? event.target.valueAsNumber : undefined)} />}
          </label>}
          {item.artifactType === "character.anchor_set" && <label>角色名
            <input maxLength={200} placeholder="剧本中的第一个角色" value={params.title ?? ""}
              onChange={event => setParam("title", event.target.value)} />
          </label>}
          {item.roleId === "producer" && <label>镜头预算
            <input type="number" min={2} max={80} placeholder="20" value={params.shotBudget ?? ""}
              onChange={event => setParam("shotBudget", event.target.value ? event.target.valueAsNumber : undefined)} />
          </label>}
          {item.roleId === "audio_engineer" && item.artifactType === "shot.voice" && <label>Breeze 音色
            <input maxLength={100} placeholder="服务默认音色" value={params.voice ?? ""}
              onChange={event => setParam("voice", event.target.value)} />
          </label>}
          {(item.roleId === "screenwriter" || item.roleId === "cover_designer") && <label>标题
            <input maxLength={200} value={params.title ?? ""} onChange={event => setParam("title", event.target.value)} />
          </label>}
          {item.roleId === "audio_engineer" && <label>情绪关键词
            <input maxLength={100} value={params.text ?? ""} onChange={event => setParam("text", event.target.value)} />
          </label>}
          {image && <label>出图模型
            <select value={params.imageService ?? ""} onChange={event => setParam("imageService", event.target.value || undefined)}>
              <option value="">项目默认出图</option>
              {params.imageService && !imageServices.some(service => service.id === params.imageService) &&
                <option value={params.imageService} disabled>已移除的出图模型</option>}
              {imageServices.map(service => <option key={service.id} value={service.id}>{service.title}</option>)}
            </select>
          </label>}
          {image && (["width", "height", "steps", "seed"] as const).map((key, index) => <label key={key}>
            {["宽度（px）", "高度（px）", "采样步数", "种子"][index]}
            <input type="number" value={params[key] ?? ""} placeholder={["768", "1024", "8", "自动"][index]}
              onChange={event => setParam(key, event.target.value ? event.target.valueAsNumber : undefined)} />
          </label>)}
        </div>
        {ownedFrame && <div className="workflow-frame-source">
          <p>{!linkedShotList && item.roleId === firstFrameDesigner ? "请连入本集镜头表。镜头表运行后可选择具体镜头。"
            : item.workflowFrame ? "已添加图片。运行节点后会作为所选镜头的首帧交付。"
              : "接入首帧素材时采用那张图。也可以根据所选镜头生成首帧。"}</p>
          {item.workflowFrame && <Button variant="ghost" onClick={() => onChange({ workflowFrame: "" })}>移除已选图片</Button>}
        </div>}
        {pendingOutput && <div className="workflow-output-change" role="status">
          <span>切换产物类型会断开 {conflictCount} 条不兼容连线。</span>
          <Button variant="ghost" onClick={() => setPendingOutput(undefined)}>取消</Button>
          <Button onClick={() => { onOutput(pendingOutput); setPendingOutput(undefined); }}>断开并切换</Button>
        </div>}
        {item.roleId === "screenwriter" && <label className="workflow-script-field">原始故事
          <textarea rows={3} maxLength={12000} value={params.text ?? ""} placeholder="未连原始故事或剧本草稿时使用"
            onChange={event => setParam("text", event.target.value)} />
        </label>}
        {(params.model || image) && <label className="workflow-script-field">{image ? "追加画面提示词" : "追加提示词"}
          <textarea rows={3} maxLength={5000} value={params.prompt ?? ""} onChange={event => setParam("prompt", event.target.value)} />
        </label>}
        {extraParamFields.length > 0 && <>
          <p className="workflow-role-description">
            职业参数{Object.keys(inheritedParams).length
              ? `（继承默认：${Object.entries(inheritedParams).map(([key, value]) => `${key}=${String(value)}`).join("、")}）`
              : ""}——留空时用默认，填了只影响这个节点。
          </p>
          {extraParamFields.filter(([, field]) => !field.advanced).map(([key, field]) => renderParamField(key, field))}
          {extraParamFields.some(([, field]) => field.advanced) && (
            <details className="param-advanced">
              <summary>高级参数</summary>
              <div className="param-grid">
                {extraParamFields.filter(([, field]) => field.advanced).map(([key, field]) => renderParamField(key, field))}
              </div>
            </details>
          )}
        </>}
        {!!dependencies?.length && <details className="workflow-input-details">
          <summary>输入与连线</summary>
          {!!alternatives.length && <p>任选一个输入：{alternatives.map(dependencyLabel).join("、")}</p>}
          <div className="workflow-inputs">{dependencies.map(input => <span key={input.type} data-status={input.status}>
            {dependencyLabel(input.type)} · {input.optional && input.status === "missing" ? "可选" : inputStatus[input.status]}
          </span>)}</div>
        </details>}
      </> : <>
        <div className="workflow-editor-fields"><label>文本类型
          <select value={pendingOutput ?? item.artifactType} onChange={event => changeOutput(event.target.value)}>
            <option value="source.novel">原始故事</option><option value="script.final">终稿剧本</option>
          </select>
        </label></div>
        {pendingOutput && <div className="workflow-output-change" role="status">
          <span>切换文本类型会断开 {conflictCount} 条不兼容连线。</span>
          <Button variant="ghost" onClick={() => setPendingOutput(undefined)}>取消</Button>
          <Button onClick={() => { onOutput(pendingOutput); setPendingOutput(undefined); }}>断开并切换</Button>
        </div>}
        <label className="workflow-script-field">{dependencyLabel(item.artifactType || "")}
          <textarea rows={6} maxLength={12000} value={item.document ?? ""} placeholder="可用 [场1]、[场2] 标记场次"
            onChange={event => onChange({ document: event.target.value })} />
        </label>
      </>}
    </div>
    {canUploadFrame && <input ref={fileInput} type="file" aria-label="选择首帧图片" accept=".png,.jpg,.jpeg,.webp" hidden
      onChange={event => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (file) void saveFrame(file);
      }} />}
    {outputs && <footer className="workflow-node-footer">
      <span>{pendingOutput ? "请确认产物切换"
        : hasLinks ? `${item.label} · 有下游`
        : requiredConsumers.length ? `${item.label} · 待连下游：${requiredConsumers.map(consumer => consumer.title).join("、")}`
        : optionalConsumers.length ? `${item.label} · 可选下游：${optionalConsumers.map(consumer => consumer.title).join("、")}`
        : "终端 / 留档产物（无下游）"}</span>
      {hasLinks && <Button variant="ghost" disabled={running || !!pendingOutput} onClick={() => runNode(true)}>
        运行到下游 <ArrowRight size={14} />
      </Button>}
      {previs ? <Button variant="primary" onClick={onOpenPrevis}><Clapperboard size={14} />打开预演台</Button>
        : <Button variant="primary" disabled={running || !!pendingOutput} onClick={() => runNode()}>
          <Play size={14} />{running ? "运行中…" : "运行节点"}
        </Button>}
    </footer>}
    <Modal open={fullPreview} onOpenChange={setFullPreview} title={item.title + " · 完整产物"}
      description={item.label} className="workflow-full-preview">
      <WorkflowProductPreview item={item} result={result} full />
    </Modal>
  </section>;
}
