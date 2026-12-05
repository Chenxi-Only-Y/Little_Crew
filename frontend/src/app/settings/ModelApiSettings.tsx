import { Plus, RefreshCw, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { modelCatalogRevisionKey, readJson } from "../../shared/api/client";
import { Button, WrappingInput } from "../../shared/ui/primitives";
import "./settings.css";

type Task = string;
type DetectedModel = { task: Task; supportsVision?: boolean; videoModes?: string[] };
type ModelRow = {
  id: string;
  task: Task;
  supportsVision?: boolean;
  videoModes?: string[];
  path?: string;
  bodyTemplate?: string;
  responsePath?: string;
  artifactKind?: string;
  asyncTask?: string;
  statusPath?: string;
};
type Protocol = { id: string; label: string; path: string; task: string };
type Vendor = {
  id: string; displayName: string; baseUrl: string; protocol: string; keyEnv: string;
  models: string[]; notes?: string; keyConfigured: boolean; category?: string; modelType?: string;
};
type CustomModel = {
  id: string; task: Task; path?: string; bodyTemplate?: string; responsePath?: string;
  artifactKind?: string; asyncTask?: string; statusPath?: string;
  capability?: Record<string, unknown>;
};
type CustomProvider = {
  id: string; displayName: string; baseUrl: string; protocol: string; apiKeyEnv: string;
  models: CustomModel[]; keyConfigured: boolean; vendor?: string; notes?: string;
};
type ProvidersData = {
  kind: "providers"; vendors: Vendor[]; officialVendors?: Vendor[]; protocols: Protocol[]; tasks: Task[];
  custom: CustomProvider[]; customPath: string;
  models: Array<DetectedModel & { id: string; displayName?: string }>;
  version: number;
};
type SavedProviders = ProvidersData & { saved?: CustomProvider; keySaved?: boolean; keyError?: string };
type ProbeResult = { ok: boolean; models?: string[]; details?: Record<string, DetectedModel>; count?: number; error?: string };
type Notice = { message: string; error?: boolean };

const taskLabels: Record<string, string> = {
  text: "文本 / 对话", "text.complete": "文本补全", "text.structured": "结构化文本",
  "text.long_context": "长上下文文本", "text.reasoning": "推理文本", "vlm.judge": "视觉理解（VLM）",
  "image.t2i": "文生图", "image.edit": "图像编辑", "image.upscale": "图像放大",
  "video.t2v": "文生视频", "video.i2v": "图生视频", "video.r2v": "参考视频生视频",
  "audio.tts": "语音合成", "audio.music": "音乐生成",
};
const taskLabel = (task: string) => taskLabels[task] || task;
const videoTasks = ["video.t2v", "video.i2v", "video.r2v"];
const taskGroups = [
  { label: "文本", tasks: ["text", "text.complete", "text.structured", "text.long_context", "text.reasoning"] },
  { label: "视觉", tasks: ["vlm.judge"] },
  { label: "图片", tasks: ["image.t2i", "image.edit", "image.upscale"] },
  { label: "视频", tasks: videoTasks },
  { label: "音频", tasks: ["audio.tts", "audio.music"] },
];
const modelTypeLabels: Record<string, string> = { text: "文本模型", image: "图片模型", video: "视频模型", audio: "音频模型" };
const portFields = ["path", "bodyTemplate", "responsePath", "artifactKind", "asyncTask", "statusPath"] as const;
const isCustomRequest = (protocol: string) => protocol === "custom.request";

function modelRow(id: string, detection?: DetectedModel): ModelRow {
  return { id, task: detection?.task ?? "", supportsVision: detection?.supportsVision, videoModes: detection?.videoModes };
}

function detectedLabel(detection?: DetectedModel) {
  if (!detection?.task) return "待选择类型";
  if (detection.videoModes?.length) return detection.videoModes.map(taskLabel).join(" / ");
  return taskLabel(detection.task) + (detection.supportsVision && detection.task.startsWith("text") ? " + 视觉" : "");
}

function addModel(rows: ModelRow[], row: ModelRow) {
  if (!row.id || !rows.some(existing => existing.id === row.id)) return [...rows, row];
  return rows.map(existing => existing.id === row.id && !existing.task ? { ...existing, ...row } : existing);
}

function post<T>(url: string, body: object) {
  return readJson<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" },
    body: JSON.stringify(body),
  });
}

function NoticeLine({ notice }: { notice?: Notice }) {
  return notice ? <p role={notice.error ? "alert" : "status"} className={notice.error ? "form-error" : "settings-muted"}>{notice.message}</p> : null;
}

function groupedTaskOptions(tasks: Task[]) {
  const known = new Set<string>();
  const groups = taskGroups.map(group => {
    const available = group.tasks.filter(task => tasks.includes(task));
    available.forEach(task => known.add(task));
    return { label: group.label, tasks: available };
  }).filter(group => group.tasks.length);
  const extra = tasks.filter(task => !known.has(task));
  if (extra.length) groups.push({ label: "其他", tasks: extra });
  return groups;
}

function TaskSelect({ value, tasks, disabled, label, onChange }: {
  value: string; tasks: Task[]; disabled: boolean; label: string; onChange: (task: string) => void;
}) {
  return <select value={value} disabled={disabled} aria-label={label} onChange={event => onChange(event.target.value)}>
    <option value="">选择任务类型</option>
    {groupedTaskOptions(tasks).map(group => <optgroup key={group.label} label={group.label}>
      {group.tasks.map(task => <option key={task} value={task}>{taskLabel(task)}（{task}）</option>)}
    </optgroup>)}
  </select>;
}

function modelPayload(row: ModelRow, capability?: Record<string, unknown>) {
  const model: Record<string, unknown> = { id: row.id.trim(), task: row.task };
  const caps = { ...capability };
  if (row.task.startsWith("text") && (capability || row.supportsVision)) {
    caps.supports_reference_image = !!row.supportsVision;
  }
  if (videoTasks.includes(row.task)) {
    caps.video_modes = videoTasks.filter(mode => mode === row.task || row.videoModes?.includes(mode));
  } else delete caps.video_modes;
  if (capability || Object.keys(caps).length) model.capability = caps;
  for (const key of portFields) {
    const value = (row[key] || "").trim();
    if (value) model[key] = value;
  }
  return model;
}

function PortFields({ row, disabled, onChange }: {
  row: ModelRow; disabled: boolean; onChange: (patch: Partial<ModelRow>) => void;
}) {
  const textField = (key: Exclude<typeof portFields[number], "bodyTemplate">, label: string, placeholder: string) =>
    <label>{label}<input value={row[key] || ""} disabled={disabled} placeholder={placeholder}
      onChange={event => onChange({ [key]: event.target.value })} /></label>;
  return <div className="settings-provider-port-grid">
    {textField("path", "请求路径", "/v1/images/generations")}
    {textField("responsePath", "响应取值路径", "data.0.url")}
    {textField("artifactKind", "产物类型", "image / video / audio")}
    <label className="settings-provider-port-full">请求体模板
      <textarea rows={3} spellCheck={false} value={row.bodyTemplate || ""} disabled={disabled}
        placeholder='{"model":"{model}","prompt":"{prompt}"}'
        onChange={event => onChange({ bodyTemplate: event.target.value })} />
    </label>
    {textField("asyncTask", "异步任务字段（可选）", "task_id 等")}
    {textField("statusPath", "状态路径（可选）", "data.status")}
  </div>;
}

function ModelRows({ rows, tasks, disabled, showPorts, onChange }: {
  rows: ModelRow[]; tasks: Task[]; disabled: boolean; showPorts: boolean;
  onChange: (rows: ModelRow[]) => void;
}) {
  const patch = (index: number, patchValue: Partial<ModelRow>) =>
    onChange(rows.map((row, position) => position === index ? { ...row, ...patchValue } : row));
  return <div className="settings-provider-model-rows">
    {rows.map((row, index) => <div className="settings-provider-model" key={index}>
      <div className="settings-provider-model-row">
        <label>模型 ID
          <input value={row.id} maxLength={200} placeholder="例如 gpt-image-1 / qwen3-max" disabled={disabled}
            aria-label={`模型 ${index + 1} ID`}
            onChange={event => patch(index, { id: event.target.value })} />
        </label>
        <label>任务类型
          <TaskSelect value={row.task} tasks={tasks} disabled={disabled}
            label={`模型 ${index + 1} 任务类型`} onChange={task => patch(index, { task })} />
        </label>
        <Button type="button" variant="ghost" disabled={disabled} aria-label={`移除模型 ${index + 1}`}
          onClick={() => onChange(rows.filter((_, position) => position !== index))}><Trash2 size={13} />移除</Button>
      </div>
      {row.task.startsWith("text") && <label className="settings-provider-capability">
        <input type="checkbox" checked={!!row.supportsVision} disabled={disabled}
          onChange={event => patch(index, { supportsVision: event.target.checked })} />可读取参考图（视觉理解）
      </label>}
      {videoTasks.includes(row.task) && <div className="settings-video-capabilities" role="group" aria-label="支持的视频模式">
        {videoTasks.map(mode => <label className="settings-provider-capability" key={mode}>
          <input type="checkbox" checked={row.task === mode || !!row.videoModes?.includes(mode)}
            disabled={disabled || row.task === mode}
            onChange={event => patch(index, { videoModes: event.target.checked ? [...row.videoModes ?? [], mode]
              : row.videoModes?.filter(entry => entry !== mode) })} />{taskLabel(mode)}
        </label>)}
      </div>}
      {showPorts && <details className="settings-provider-ports">
        <summary>接口-端口设置</summary>
        <PortFields row={row} disabled={disabled} onChange={next => patch(index, next)} />
      </details>}
    </div>)}
    {rows.length === 0 && <p className="settings-muted">还没有模型。请添加模型并选择任务类型。</p>}
  </div>;
}

export function ModelApiSettings() {
  const queryClient = useQueryClient();
  const [providers, setProviders] = useState<ProvidersData>();
  const [subTab, setSubTab] = useState<"vendor" | "custom">("vendor");
  const [notice, setNotice] = useState<Notice>();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  // 第三方供应商
  const [vendorId, setVendorId] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [modelRows, setModelRows] = useState<ModelRow[]>([]);
  const [vendorProbe, setVendorProbe] = useState<ProbeResult & { loading?: boolean }>();

  // 自定义供应商 / 编辑已保存条目
  const [customId, setCustomId] = useState("");
  const [customName, setCustomName] = useState("");
  const [customBaseUrl, setCustomBaseUrl] = useState("");
  const [customProtocol, setCustomProtocol] = useState("openai.chat");
  const [customKey, setCustomKey] = useState("");
  const [customModels, setCustomModels] = useState<ModelRow[]>([{ id: "", task: "" }]);
  const [customProbe, setCustomProbe] = useState<ProbeResult & { loading?: boolean }>();
  const [editingCustomId, setEditingCustomId] = useState("");
  const [editingVendor, setEditingVendor] = useState("");
  const [editingApiKeyEnv, setEditingApiKeyEnv] = useState("");
  const [editingBase, setEditingBase] = useState<Record<string, unknown>>({});
  const [editingModelExtras, setEditingModelExtras] = useState<Record<string, Record<string, unknown>>>({});

  function refreshModelCatalog() {
    void queryClient.invalidateQueries({ queryKey: ["crew-catalog"] });
    try { localStorage.setItem(modelCatalogRevisionKey, crypto.randomUUID()); } catch { /* Cross-tab refresh is optional. */ }
    window.dispatchEvent(new Event(modelCatalogRevisionKey));
  }

  useEffect(() => {    let cancelled = false;
    (async () => {
      try {
        const data = await readJson<ProvidersData>("/v1/providers", { cache: "no-store" });
        if (cancelled) return;
        setProviders(data);
        const preferred = data.vendors.find(item => item.id === "openai")
          ?? data.vendors.find(item => item.protocol !== "custom.request")
          ?? data.vendors[0];
        if (preferred) {
          setVendorId(preferred.id);
          setBaseUrl(preferred.baseUrl);
          setModelRows(preferred.models.map(id => modelRow(id, data.models.find(model => model.id === id))));
        }
        setCustomProtocol(data.protocols.find(item => item.id === "openai.chat")?.id || data.protocols[0]?.id || "");
      } catch (error) {
        if (!cancelled) setNotice({ message: error instanceof Error ? error.message : "读取模型供应商失败。", error: true });
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, []);

  const officialVendors = providers?.officialVendors
    || providers?.vendors.filter(item => (item.category || "official") === "official") || [];
  const vendor = officialVendors.find(item => item.id === vendorId) || officialVendors[0];
  const effectiveBaseUrl = baseUrl || vendor?.baseUrl || "";
  const vendorProtocol = providers?.protocols.find(item => item.id === vendor?.protocol);
  const suggestedVendorTask = vendorProtocol?.task || "";
  const tasks = providers?.tasks || [];
  const savedProviders = providers?.custom || [];

  function chooseVendor(id: string) {
    const next = officialVendors.find(item => item.id === id);
    setVendorId(id);
    setBaseUrl(next?.baseUrl || "");
    setApiKey("");
    setVendorProbe(undefined);
    setModelRows((next?.models || []).map(id => modelRow(id, providers?.models.find(model => model.id === id))));
  }

  async function probeVendor() {
    if (!vendor) return;
    setVendorProbe({ loading: true, ok: false });
    try {
      const result = await post<ProbeResult>("/v1/providers/models", {
        baseUrl: effectiveBaseUrl, protocol: vendor.protocol,
        apiKeyEnv: vendor.keyEnv, apiKey: apiKey.trim() || undefined,
      });
      setVendorProbe(result);
    } catch (error) {
      setVendorProbe({ ok: false, error: error instanceof Error ? error.message : "获取可用模型失败。" });
    }
  }

  function validateModelTasks(rows: ModelRow[]) {
    const models = rows.map(row => ({ ...row, id: row.id.trim() })).filter(row => row.id);
    if (!models.length) { setNotice({ message: "请至少添加一个模型。", error: true }); return undefined; }
    if (models.some(row => !row.task)) {
      setNotice({ message: "请为每个模型选择任务类型", error: true });
      return undefined;
    }
    return models;
  }

  async function saveVendor(event: FormEvent) {
    event.preventDefault();
    if (!vendor || saving) return;
    const models = validateModelTasks(modelRows);
    if (!models) return;
    setSaving(true); setNotice(undefined);
    try {
      const result = await post<SavedProviders>("/v1/providers", {
        provider: {
          id: vendor.id, displayName: vendor.displayName, vendor: vendor.id,
          baseUrl: effectiveBaseUrl, protocol: vendor.protocol, apiKeyEnv: vendor.keyEnv,
          models: models.map(model => modelPayload(model)), notes: vendor.notes,
        },
        apiKey: apiKey.trim() || undefined,
      });
      setProviders(result);
      refreshModelCatalog();
      setApiKey("");
      setNotice(result.keyError
        ? { message: `供应商已保存，但密钥保存失败：${result.keyError}`, error: true }
        : { message: result.keySaved ? "已保存，API 密钥已加密保存。" : "已保存。" });
    } catch (error) {
      setNotice({ message: error instanceof Error ? error.message : "保存供应商失败。", error: true });
    } finally {
      setSaving(false);
    }
  }

  function addVendorModel(id?: string) {
    const modelId = (id || "").trim();
    const detection = vendorProbe?.details?.[modelId] ?? providers?.models.find(model => model.id === modelId);
    setModelRows(rows => addModel(rows, modelRow(modelId, detection)));
  }

  function editProvider(provider: CustomProvider) {
    const vendor = providers?.vendors.find(item => item.id === provider.vendor);
    setSubTab("custom");
    setEditingCustomId(provider.id);
    setEditingVendor(provider.vendor || "");
    setEditingApiKeyEnv(provider.apiKeyEnv || "");
    setEditingBase(provider as unknown as Record<string, unknown>);
    setEditingModelExtras(Object.fromEntries(provider.models.map(model => [model.id, model as Record<string, unknown>])));
    setCustomId(provider.id);
    setCustomName(provider.displayName || "");
    setCustomBaseUrl(provider.baseUrl || vendor?.baseUrl || "");
    setCustomProtocol(provider.protocol || vendor?.protocol || "openai.chat");
    setCustomKey("");
    setCustomProbe(undefined);
    setCustomModels(provider.models.map(model => ({
      id: model.id, task: model.task || "", supportsVision: model.capability?.supports_reference_image === true,
      videoModes: Array.isArray(model.capability?.video_modes) ? model.capability.video_modes : undefined,
      path: model.path, bodyTemplate: model.bodyTemplate, responsePath: model.responsePath,
      artifactKind: model.artifactKind, asyncTask: model.asyncTask, statusPath: model.statusPath,
    })));
    setNotice(undefined);
  }

  function newCustom() {
    setSubTab("custom");
    setEditingCustomId("");
    setEditingVendor("");
    setEditingApiKeyEnv("");
    setEditingBase({});
    setEditingModelExtras({});
    setCustomId(""); setCustomName(""); setCustomBaseUrl("");
    setCustomProtocol("openai.chat"); setCustomKey("");
    setCustomProbe(undefined);
    setCustomModels([{ id: "", task: "" }]);
    setNotice(undefined);
  }

  async function probeCustom() {
    if (!customBaseUrl.trim()) { setCustomProbe({ ok: false, error: "请填写 API 地址。" }); return; }
    setCustomProbe({ loading: true, ok: false });
    try {
      const result = await post<ProbeResult>("/v1/providers/models", {
        baseUrl: customBaseUrl.trim(), protocol: customProtocol, apiKeyEnv: editingApiKeyEnv || cKeyEnv(customId),
        apiKey: customKey.trim() || undefined,
      });
      setCustomProbe(result);
    } catch (error) {
      setCustomProbe({ ok: false, error: error instanceof Error ? error.message : "获取可用模型失败。" });
    }
  }

  async function saveCustom(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    const id = customId.trim();
    if (!id) { setNotice({ message: "请填写供应商 ID。", error: true }); return; }
    if (!customBaseUrl.trim()) { setNotice({ message: "请填写 API 地址。", error: true }); return; }
    const models = validateModelTasks(customModels);
    if (!models) return;
    setSaving(true); setNotice(undefined);
    try {
      const modelsWithExtras = models.map(model => ({
        ...(editingModelExtras[model.id] || {}),
        ...modelPayload(model, (editingModelExtras[model.id] as CustomModel | undefined)?.capability),
      }));
      const result = await post<SavedProviders>("/v1/providers", {
        provider: {
          ...editingBase,
          id, displayName: customName.trim() || id, baseUrl: customBaseUrl.trim(),
          protocol: customProtocol, apiKeyEnv: editingApiKeyEnv || cKeyEnv(id), models: modelsWithExtras,
          ...(editingVendor ? { vendor: editingVendor } : {}),
        },
        apiKey: customKey.trim() || undefined,
      });
      setProviders(result); setCustomKey("");
      refreshModelCatalog();
      setEditingCustomId(id);
      setNotice(result.keyError
        ? { message: `供应商已保存，但密钥保存失败：${result.keyError}`, error: true }
        : { message: result.keySaved ? "已保存，API 密钥已加密保存。" : "已保存。" });
    } catch (error) {
      setNotice({ message: error instanceof Error ? error.message : "保存供应商失败。", error: true });
    } finally {
      setSaving(false);
    }
  }

  async function removeProvider(provider: CustomProvider) {
    if (!window.confirm(`删除供应商 ${provider.displayName}？`)) return;
    setSaving(true); setNotice(undefined);
    try {
      const result = await post<SavedProviders>("/v1/providers", { provider: { id: provider.id }, remove: true });
      setProviders(result);
      refreshModelCatalog();
      setNotice({ message: "已删除。" });
      if (editingCustomId === provider.id) newCustom();
    } catch (error) {
      setNotice({ message: error instanceof Error ? error.message : "删除失败。", error: true });
    } finally {
      setSaving(false);
    }
  }

  const customBusy = saving;
  const vendorIsCustomRequest = isCustomRequest(vendor?.protocol || "");
  const customIsCustomRequest = isCustomRequest(customProtocol);
  // 旧配置可能只存了 vendor、没存 protocol/baseUrl：展示和编辑时按内置厂商补全。
  const resolvedProvider = (provider: CustomProvider) => {
    const savedVendor = providers?.vendors.find(item => item.id === provider.vendor);
    return {
      ...provider,
      protocol: provider.protocol || savedVendor?.protocol || "",
      baseUrl: provider.baseUrl || savedVendor?.baseUrl || "",
    };
  };

  return <div className="settings-provider-page">
    <div className="settings-provider-subtabs" role="tablist" aria-label="模型 API 分类">
      <button type="button" role="tab" aria-selected={subTab === "vendor"}
        onClick={() => { setSubTab("vendor"); setNotice(undefined); }}>第三方模型提供商</button>
      <button type="button" role="tab" aria-selected={subTab === "custom"}
        onClick={() => { setSubTab("custom"); setNotice(undefined); }}>自定义模型 API</button>
    </div>
    {!!providers?.models.some(model => model.videoModes?.length) && <details className="settings-provider-card settings-provider-ports">
      <summary>已识别的视频模型能力</summary>
      <ul className="settings-video-catalog">
        {providers.models.filter(model => model.videoModes?.length).map(model => <li key={`${model.id}-${model.displayName}`}>
          <strong>{model.displayName || model.id}</strong><span>{detectedLabel(model)}</span>
        </li>)}
      </ul>
    </details>}

    {loading && <div className="settings-banner">正在读取模型供应商…</div>}
    {!loading && providers && subTab === "vendor" && vendor && <>
      <form className="settings-provider-card" onSubmit={saveVendor}>
        <div className="settings-section-heading">
          <h2>第三方模型提供商</h2>
          <p>{vendor.displayName} · {vendor.keyConfigured ? "已配置环境变量，密钥可留空" : "填入 API 密钥即可使用"}</p>
        </div>
        <div className="settings-provider-top-grid">
          <label className="settings-provider-field">提供商
            <select value={vendor.id} disabled={saving} onChange={event => chooseVendor(event.target.value)}>
              {(providers.officialVendors || providers.vendors.filter(item => (item.category || "official") === "official"))
              .map(item => <option key={item.id} value={item.id}>{item.displayName}</option>)}
            </select>
          </label>
          <label className="settings-provider-field">API 密钥
            <input type="password" value={apiKey} disabled={saving} autoComplete="new-password" maxLength={4096}
              placeholder={vendor.keyConfigured ? "环境变量已配置，密钥可留空" : `留空使用环境认证（${vendor.keyEnv}）`}
              onChange={event => setApiKey(event.target.value)} />
          </label>
        </div>
        {vendor.modelType && modelTypeLabels[vendor.modelType] && <p className="settings-provider-type">
          模型类型：<strong>{modelTypeLabels[vendor.modelType]}</strong>
        </p>}
        {vendorIsCustomRequest && <p className="settings-provider-custom-hint">该厂商为自定义请求协议，请填写端口。</p>}
        {!vendor.keyConfigured && !apiKey.trim() && <p className="settings-provider-warning">
          未检测到环境变量。请填写 API 密钥，或设置环境变量 <code>{vendor.keyEnv}</code>。
        </p>}
        <details className="settings-request-details settings-provider-custom">
          <summary>自定义设置</summary>
          <div className="settings-provider-top-grid">
            <label className="settings-provider-field">API 地址
              <input value={baseUrl} disabled={saving} maxLength={2048}
                placeholder={vendor.baseUrl ? "默认地址：" + vendor.baseUrl : "由提供方配置地址"}
                onChange={event => setBaseUrl(event.target.value)} />
            </label>
          </div>
        </details>
        <footer className="settings-footer">
          <NoticeLine notice={notice} />
          <Button type="submit" variant="primary" disabled={saving}>{saving ? "保存中…" : "保存"}</Button>
        </footer>
      </form>

      <section className="settings-provider-card" aria-label="模型目录">
        <div className="settings-editor-heading">
          <h3>模型目录</h3>
          <div className="settings-provider-actions">
            {!vendorIsCustomRequest && <Button type="button" variant="secondary" disabled={saving || !!vendorProbe?.loading}
              onClick={() => void probeVendor()}><RefreshCw size={14} />{vendorProbe?.loading ? "获取中…" : "获取可用模型"}</Button>}
            <Button type="button" variant="ghost" disabled={saving} onClick={() => addVendorModel()}><Plus size={14} />添加模型</Button>
          </div>
        </div>
        <p className="settings-muted">目录模型：{vendor.models.length ? vendor.models.join("、") : "无预置模型"}
          {suggestedVendorTask ? `。建议任务：${taskLabel(suggestedVendorTask)}（${suggestedVendorTask}），可按实际模型修改。` : ""}</p>
        {vendorProbe?.error && <p className="form-error" role="alert">{vendorProbe.error}</p>}
        {vendorProbe?.models?.length ? <div className="settings-provider-probe">
          <span>可用模型（点击加入）：</span>
          {vendorProbe.models.map(model => <button key={model} type="button" className="settings-provider-chip"
            disabled={saving} onClick={() => addVendorModel(model)}>{model} · {detectedLabel(vendorProbe.details?.[model])}</button>)}
        </div> : vendorProbe?.ok && !vendorProbe.loading ? <p className="settings-muted">接口未返回模型列表。</p> : null}
        <ModelRows rows={modelRows} tasks={tasks} disabled={saving} showPorts={vendorIsCustomRequest} onChange={setModelRows} />
      </section>
    </>}

    {!loading && providers && subTab === "custom" && <>
      <form className="settings-provider-card" onSubmit={saveCustom}>
        <div className="settings-section-heading">
          <h2>{editingCustomId ? "编辑供应商" : "自定义模型 API"}</h2>
          <p>接入任意兼容厂商或本机推理服务。已保存条目也可在此回填编辑。</p>
          {editingVendor && <p className="settings-provider-type">来自内置供应商：{providers.vendors.find(item => item.id === editingVendor)?.displayName || editingVendor}</p>}
        </div>
        <div className="settings-provider-top-grid">
          <label className="settings-provider-field">名称 / ID
            <input value={customId} disabled={customBusy} maxLength={64} placeholder="例如 my-local-llm"
              onChange={event => { setCustomId(event.target.value); setEditingCustomId(""); }} />
          </label>
          <label className="settings-provider-field">显示名称
            <WrappingInput value={customName} disabled={customBusy} maxLength={120} placeholder="可选，默认使用 ID"
              onValueChange={setCustomName} />
          </label>
          <label className="settings-provider-field">协议
            <select value={customProtocol} disabled={customBusy} onChange={event => setCustomProtocol(event.target.value)}>
              {providers.protocols.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select>
          </label>
          <label className="settings-provider-field">API 地址
            <input value={customBaseUrl} disabled={customBusy} maxLength={2048} placeholder="例如 http://127.0.0.1:8000/v1"
              onChange={event => setCustomBaseUrl(event.target.value)} />
          </label>
          <label className="settings-provider-field">API 密钥
            <input type="password" value={customKey} disabled={customBusy} autoComplete="new-password" maxLength={4096}
              placeholder={`留空使用环境变量（${editingApiKeyEnv || cKeyEnv(customId)}）`}
              onChange={event => setCustomKey(event.target.value)} />
          </label>
        </div>
        {customIsCustomRequest && <p className="settings-provider-custom-hint">当前为自定义请求协议，请为每个模型填写请求路径、请求体与响应路径。</p>}
        <div className="settings-editor-heading settings-provider-model-head">
          <h3>模型列表</h3>
          <div className="settings-provider-actions">
            {!customIsCustomRequest && <Button type="button" variant="secondary" disabled={customBusy || !!customProbe?.loading}
              onClick={() => void probeCustom()}><RefreshCw size={14} />{customProbe?.loading ? "获取中…" : "获取可用模型"}</Button>}
            <Button type="button" variant="ghost" disabled={customBusy}
              onClick={() => setCustomModels(rows => [...rows, { id: "", task: "" }])}><Plus size={14} />添加模型</Button>
          </div>
        </div>
        {customProbe?.error && <p className="form-error" role="alert">{customProbe.error}</p>}
        {customProbe?.models?.length ? <div className="settings-provider-probe">
          <span>可用模型（点击加入）：</span>
          {customProbe.models.map(model => <button key={model} type="button" className="settings-provider-chip" disabled={customBusy}
            onClick={() => setCustomModels(rows => addModel(rows, modelRow(model, customProbe.details?.[model])))}>
            {model} · {detectedLabel(customProbe.details?.[model])}</button>)}
        </div> : customProbe?.ok && !customProbe.loading ? <p className="settings-muted">接口未返回模型列表。</p> : null}
        <ModelRows rows={customModels} tasks={tasks} disabled={customBusy} showPorts={customIsCustomRequest} onChange={setCustomModels} />
        <footer className="settings-footer">
          <NoticeLine notice={notice} />
          {editingCustomId && <Button type="button" variant="ghost" disabled={customBusy} onClick={newCustom}>新建供应商</Button>}
          <Button type="submit" variant="primary" disabled={customBusy}>{customBusy ? "保存中…" : "保存"}</Button>
        </footer>
      </form>

      <section className="settings-provider-card" aria-label="已配置的供应商">
        <div className="settings-section-heading"><h2>已配置的供应商</h2>
          <p>配置文件：<code>{providers.customPath}</code></p>
        </div>
        {savedProviders.length === 0 && <p className="settings-muted">还没有保存的供应商。</p>}
        <ul className="settings-connection-list">{savedProviders.map(raw => {
          const provider = resolvedProvider(raw);
          return <li className="settings-connection" key={provider.id}>
            <div className="settings-connection-info">
              <strong>{provider.displayName || provider.id}</strong>
              <span>{provider.id} · {provider.protocol || "未知协议"} · {provider.models.length} 个模型</span>
              <span>{provider.baseUrl || "未配置基址"}</span>
              <span>{provider.keyConfigured ? "密钥已配置" : "密钥未配置"} · 环境变量 {provider.apiKeyEnv}</span>
            </div>
            <div className="settings-connection-actions">
              <Button type="button" disabled={customBusy} onClick={() => editProvider(raw)}>编辑</Button>
              <Button type="button" variant="ghost" disabled={customBusy} onClick={() => void removeProvider(raw)}>
                <Trash2 size={13} />删除</Button>
            </div>
          </li>;
        })}</ul>
      </section>
    </>}
  </div>;
}

function cKeyEnv(id: string) {
  return "CUSTOM_" + (id || "NEW").toUpperCase().replace(/[^A-Z0-9]/g, "_") + "_API_KEY";
}
