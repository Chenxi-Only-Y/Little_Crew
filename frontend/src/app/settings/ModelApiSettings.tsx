import { Check, Minus, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { modelCatalogRevisionKey, readJson } from "../../shared/api/client";
import { Button, WrappingInput } from "../../shared/ui/primitives";
import "./settings.css";

type Task = string;
type WindowLimits = {contextTokens?:number; maxInputTokens?:number; maxOutputTokens?:number};
function windowFrom(cap?:Record<string,unknown>):WindowLimits {
  return {contextTokens:Number(cap?.context_tokens)||undefined,maxInputTokens:Number(cap?.max_input_tokens)||undefined,
    maxOutputTokens:Number(cap?.max_output_tokens)||undefined};
}
type DetectedModel = WindowLimits & { task: Task; supportsVision?: boolean; videoModes?: string[] };
type ModelRow = WindowLimits & {
  id: string;
  task: Task;
  supportsVision?: boolean;
  videoModes?: string[];
  nativeAudio?: boolean;
  minSeconds?: number; maxSeconds?: number;
  path?: string;
  bodyTemplate?: string;
  responsePath?: string;
  artifactKind?: string;
  asyncTask?: string;
  statusPath?: string;
};
type Protocol = { id: string; label: string; path: string; task: string; tasks?: Task[]; discovery?: boolean; duration?: [number, number] };
type Vendor = {
  id: string; displayName: string; baseUrl: string; protocol: string; keyEnv: string;
  tasks?: Task[]; regions?: string[]; discovery?: boolean; duration?: [number, number];
  models: string[]; notes?: string; keyConfigured: boolean; category?: string; modelType?: string;
};
type CustomModel = {
  id: string; task: Task; path?: string; bodyTemplate?: string; responsePath?: string;
  artifactKind?: string; asyncTask?: string; statusPath?: string;
  capability?: Record<string, unknown>;
};
type CustomProvider = {
  id: string; displayName: string; baseUrl: string; protocol: string; apiKeyEnv: string;
  models: CustomModel[]; keyConfigured: boolean; vendor?: string; notes?: string; unsupportedVideo?: string[];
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
  return { ...detection, id, task: detection?.task ?? "" };
}

function VideoComparison({ models }: { models: ProvidersData["models"] }) {
  const modes = Array.from(new Set([...videoTasks, ...models.flatMap(model => model.videoModes ?? [])]));
  return <div className="settings-video-comparison">
    <table aria-label="视频模型能力对比">
      <thead><tr>
        <th scope="col">模型 <span className="settings-count lc-number">{models.length}</span></th>
        {modes.map(mode => <th key={mode} scope="col">{taskLabel(mode)}</th>)}
      </tr></thead>
      <tbody>{models.map(model => <tr key={model.id + ":" + model.displayName}>
        <th scope="row">{model.displayName || model.id}</th>
        {modes.map(mode => {
          const supported = model.videoModes?.includes(mode);
          const Icon = supported ? Check : Minus;
          return <td key={mode} aria-label={supported ? "支持" : "未标注支持"}>
            <Icon aria-hidden="true" size={16} className={supported ? undefined : "is-unlisted"} />
          </td>;
        })}
      </tr>)}</tbody>
    </table>
  </div>;
}

function mergeProbedModels(rows: ModelRow[], result: ProbeResult) {
  if (!result.ok || !result.models?.length) return rows;
  const existingIds = new Set(rows.map(row => row.id.trim()).filter(Boolean));
  const updated = rows.filter(row => row.id.trim() || row.task || portFields.some(field => row[field]))
    .map(row => {
      const id = row.id.trim();
      const detection = result.details && Object.hasOwn(result.details, id) ? result.details[id] : undefined;
      if (!detection) return row;
      return { ...row, task: row.task || detection.task, supportsVision: row.supportsVision ?? detection.supportsVision,
        videoModes: row.videoModes ?? detection.videoModes, contextTokens:detection.contextTokens ?? row.contextTokens,
        maxInputTokens:detection.maxInputTokens ?? row.maxInputTokens, maxOutputTokens:detection.maxOutputTokens ?? row.maxOutputTokens };
    });
  for (const id of result.models) {
    if (existingIds.has(id)) continue;
    existingIds.add(id);
    const detection = result.details && Object.hasOwn(result.details, id) ? result.details[id] : undefined;
    updated.push(modelRow(id, detection));
  }
  return updated;
}

function NativeDirectory({ result, rows, tasks, add }: {
  result?: ProbeResult; rows: ModelRow[]; tasks: Task[]; add: (row: ModelRow) => void;
}) {
  const [search, setSearch] = useState("");
  const [kind, setKind] = useState("");
  const [page, setPage] = useState(0);
  if (!result?.ok) return <ProbeNotice result={result} rows={rows} />;
  const filtered = (result.models ?? []).filter(id => id.toLowerCase().includes(search.trim().toLowerCase())
    && (!kind || result.details?.[id]?.task?.split(".")[0] === kind));
  const current = Math.min(page, Math.max(0, Math.ceil(filtered.length / 20) - 1));
  const selected = new Set(rows.map(row => row.id));
  return <div className="native-directory">
    <div className="native-search">
      <input type="search" placeholder="搜索模型 ID" aria-label="搜索模型 ID" value={search}
        onChange={event => { setPage(0); setSearch(event.target.value); }} />
      <select aria-label="筛选模型类型" value={kind} onChange={event => { setPage(0); setKind(event.target.value); }}>
        <option value="">全部类型</option>
        {[...new Set(tasks.map(t => t.split(".")[0]))].map(k =>
          <option key={k} value={k}>{modelTypeLabels[k] ?? (k === "vlm" ? "视觉理解" : k)}</option>)}
      </select>
    </div>
    <p className="settings-muted">匹配 {filtered.length} / {result.models?.length} 个模型，调用权限以业务空间为准。</p>
    {filtered.slice(current * 20, current * 20 + 20).map(id => {
      const details = result.details?.[id];
      const task = details?.task && tasks.includes(details.task) ? details.task : "";
      return <div className="native-choice" key={id}>
        <span>{id}</span><small>{task ? taskLabel(task) : "需指定类型"}</small>
        <Button type="button" variant="ghost" disabled={selected.has(id)}
          onClick={() => add(modelRow(id, { ...details, task }))}>{selected.has(id) ? "已添加" : "添加"}</Button>
      </div>;
    })}
    {filtered.length > 20 && <div className="settings-provider-actions">
      <Button type="button" variant="ghost" disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</Button>
      <span>{current + 1} / {Math.ceil(filtered.length / 20)}</span>
      <Button type="button" variant="ghost" disabled={(current + 1) * 20 >= filtered.length} onClick={() => setPage(current + 1)}>下一页</Button>
    </div>}
  </div>;
}

function ProbeNotice({ result, rows }: { result?: ProbeResult; rows: ModelRow[] }) {
  if (result?.error) return <NoticeLine notice={{ message: result.error, error: true }} />;
  if (!result?.ok) return null;
  const count = result.models?.length ?? 0;
  const unclassified = rows.filter(row => row.id.trim() && !row.task).length;
  return <p role="status" className="settings-muted">{count
    ? `已获取 ${count} 个模型并合并到列表。${unclassified ? `还有 ${unclassified} 个模型需选择任务类型，可移除用不到的模型。` : ""}`
    : "接口未返回模型列表。"}</p>;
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
  for (const [field, value] of Object.entries({context_tokens:row.contextTokens,
    max_input_tokens:row.maxInputTokens, max_output_tokens:row.maxOutputTokens})) {
    if ((row.task.startsWith("text") || row.task==="vlm.judge") && value !== undefined) caps[field] = value;
    else delete caps[field];
  }
  if (row.task.startsWith("text") && (capability || row.supportsVision)) {
    caps.supports_reference_image = !!row.supportsVision;
  }
  if (videoTasks.includes(row.task)) {
    if (row.minSeconds !== undefined) caps.min_duration_s = row.minSeconds;
    else delete caps.min_duration_s;
    if (row.maxSeconds !== undefined) caps.max_duration_s = row.maxSeconds;
    else delete caps.max_duration_s;
    if (row.nativeAudio !== undefined) caps.native_audio = row.nativeAudio;
    else delete caps.native_audio;
    caps.video_modes = videoTasks.filter(mode => mode === row.task || row.videoModes?.includes(mode));
  } else { delete caps.video_modes; delete caps.native_audio; }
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

function ModelRows({ rows, tasks, duration, disabled, showPorts, onChange }: {
  rows: ModelRow[]; tasks: Task[]; duration?: [number, number]; disabled: boolean; showPorts: boolean;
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
      {(row.task.startsWith("text") || row.task==="vlm.judge") && <details className="settings-provider-ports">
        <summary>上下文与输出 · {row.contextTokens?.toLocaleString() ?? "自动"} tokens</summary>
        <div className="settings-provider-top-grid">
          {([["contextTokens","总上下文"],["maxInputTokens","输入上限"],["maxOutputTokens","输出上限"]] as const)
            .map(([field,label]) => <label key={field} className="settings-provider-field">{label}
              <input type="number" disabled={disabled} min={1} max={10000000} placeholder="未声明" value={row[field] ?? ""}
                onChange={e=>patch(index,{[field]:e.target.value ? e.target.valueAsNumber : undefined})}/></label>)}
        </div>
      </details>}
      {videoTasks.includes(row.task) && <div className="settings-video-capabilities" role="group" aria-label="支持的视频模式">
        {videoTasks.filter(mode => tasks.includes(mode)).map(mode => <label className="settings-provider-capability" key={mode}>
          <input type="checkbox" checked={row.task === mode || !!row.videoModes?.includes(mode)}
            disabled={disabled || row.task === mode}
            onChange={event => patch(index, { videoModes: event.target.checked ? [...row.videoModes ?? [], mode]
              : row.videoModes?.filter(entry => entry !== mode) })} />{taskLabel(mode)}
        </label>)}
        {duration && <>
          <label className="settings-provider-capability">最短秒数
            <input type="number" min={duration[0]} max={duration[1]} placeholder={String(duration[0])}
              value={row.minSeconds ?? ""} disabled={disabled} onChange={e => patch(index, { minSeconds: e.target.value ? Number(e.target.value) : undefined })} />
          </label>
          <label className="settings-provider-capability">最长秒数
            <input type="number" min={duration[0]} max={duration[1]} placeholder={String(duration[1])}
              value={row.maxSeconds ?? ""} disabled={disabled} onChange={e => patch(index, { maxSeconds: e.target.value ? Number(e.target.value) : undefined })} />
          </label>
        </>}
        <label className="settings-provider-capability">原生音频
          <select disabled={disabled} value={row.nativeAudio === undefined ? "auto" : row.nativeAudio ? "yes" : "no"}
            onChange={event => patch(index, { nativeAudio: event.target.value === "auto" ? undefined : event.target.value === "yes" })}>
            <option value="auto">自动识别</option><option value="yes">支持</option><option value="no">不支持</option>
          </select>
        </label>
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
  const [subTab, setSubTab] = useState<"vendor" | "custom" | "video">("vendor");
  const [notice, setNotice] = useState<Notice>();
  const [loading, setLoading] = useState(true);
  const [loadAttempt, setLoadAttempt] = useState(0);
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

  useEffect(() => {
    let cancelled = false;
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
  }, [loadAttempt]);

  const officialVendors = providers?.officialVendors
    || providers?.vendors.filter(item => (item.category || "official") === "official") || [];
  const vendor = officialVendors.find(item => item.id === vendorId) || officialVendors[0];
  const [workspaceId, setWorkspaceId] = useState("");
  const [region, setRegion] = useState("cn-beijing");
  const bailian = !!vendor?.regions;
  const effectiveBaseUrl = bailian ? `https://${workspaceId.trim()}.${region}.maas.aliyuncs.com/api/v1` : baseUrl || vendor?.baseUrl || "";
  const workspaceInvalid = bailian && !/^[A-Za-z0-9][A-Za-z0-9-]{0,62}$/.test(workspaceId.trim());
  const customWire = providers?.protocols.find(row => row.id === customProtocol);
  const customNative = customWire?.tasks;


  const tasks = providers?.tasks || [];
  const savedProviders = providers?.custom || [];

  function chooseVendor(id: string) {
    const next = officialVendors.find(item => item.id === id);
    setVendorId(id);
    setWorkspaceId(""); setRegion("cn-beijing");
    setNotice(undefined);
    setBaseUrl(next?.baseUrl || "");
    setApiKey("");
    setVendorProbe(undefined);
    const existing = savedProviders.find(item => item.id === id);
    if (existing && next?.tasks) {
      setBaseUrl(existing.baseUrl);
      if (next.regions) {
        const host = existing.baseUrl.match(/^https:\/\/([\w-]+)\.([\w-]+)\.maas\.aliyuncs\.com/);
        if (host) { setWorkspaceId(host[1]); setRegion(host[2]); }
      }
      setModelRows(existing.models.map(row => ({ id: row.id, task: row.task,
        supportsVision: row.capability?.supports_reference_image === true,
        ...windowFrom(row.capability), minSeconds: Number(row.capability?.min_duration_s) || undefined, maxSeconds: Number(row.capability?.max_duration_s) || undefined,
        videoModes: Array.isArray(row.capability?.video_modes) ? row.capability.video_modes : undefined,
        nativeAudio: typeof row.capability?.native_audio === "boolean" ? row.capability.native_audio : undefined })));
    } else setModelRows((next?.models || []).map(id => modelRow(id, providers?.models.find(model => model.id === id))));
  }

  async function probeVendor() {
    if (!vendor || vendorBusy) return;
    setVendorProbe({ loading: true, ok: false });
    try {
      const result = await post<ProbeResult>("/v1/providers/models", {
        baseUrl: effectiveBaseUrl, protocol: vendor.protocol,
        apiKeyEnv: vendor.keyEnv, apiKey: apiKey.trim() || undefined,
      });
      setVendorProbe(result);
      setModelRows(rows => mergeProbedModels(rows, vendor.tasks ? {...result,models:rows.map(row=>row.id)} : result));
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
    if (!vendor || vendorBusy) return;
    if (workspaceInvalid) { setNotice({ message: "请填写业务空间 ID。", error: true }); return; }
    const models = validateModelTasks(modelRows);
    if (!models) return;
    setSaving(true); setNotice(undefined);
    try {
      const result = await post<SavedProviders>("/v1/providers", {
        provider: {
          id: vendor.id, displayName: vendor.displayName, vendor: vendor.id,
          baseUrl: effectiveBaseUrl, protocol: vendor.protocol, apiKeyEnv: vendor.keyEnv,
          models: models.map(model => modelPayload(model, savedProviders.find(item => item.id === vendor.id)?.models.find(m => m.id === model.id)?.capability)), notes: vendor.notes,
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
      ...windowFrom(model.capability), minSeconds: Number(model.capability?.min_duration_s) || undefined, maxSeconds: Number(model.capability?.max_duration_s) || undefined,
      nativeAudio: typeof model.capability?.native_audio === "boolean" ? model.capability.native_audio : undefined,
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
    if (customBusy) return;
    if (!customBaseUrl.trim()) { setCustomProbe({ ok: false, error: "请填写 API 地址。" }); return; }
    setCustomProbe({ loading: true, ok: false });
    try {
      const result = await post<ProbeResult>("/v1/providers/models", {
        baseUrl: customBaseUrl.trim(), protocol: customProtocol, apiKeyEnv: editingApiKeyEnv || cKeyEnv(customId),
        apiKey: customKey.trim() || undefined,
      });
      setCustomProbe(result);
      setCustomModels(rows => mergeProbedModels(rows, customNative ? {...result,models:rows.map(row=>row.id)} : result));
    } catch (error) {
      setCustomProbe({ ok: false, error: error instanceof Error ? error.message : "获取可用模型失败。" });
    }
  }

  async function saveCustom(event: FormEvent) {
    event.preventDefault();
    if (customBusy) return;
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

  const vendorBusy = saving || !!vendorProbe?.loading;
  const customBusy = saving || !!customProbe?.loading;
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

  const videoModels = providers?.models.filter(model => model.videoModes?.length) ?? [];
  return <div className="settings-provider-page">
    <div className="settings-provider-subtabs" role="tablist" aria-label="模型 API 分类">
      <button type="button" role="tab" aria-selected={subTab === "vendor"}
        onClick={() => { setSubTab("vendor"); setNotice(undefined); }}>第三方模型提供商</button>
      <button type="button" role="tab" aria-selected={subTab === "custom"}
        onClick={() => { setSubTab("custom"); setNotice(undefined); }}>自定义模型 API</button>
      {videoModels.length > 0 && <button type="button" role="tab" aria-selected={subTab === "video"}
        onClick={() => setSubTab("video")}>视频能力对比</button>}
    </div>
    {subTab === "video" && <VideoComparison models={videoModels} />}

    {loading && <div className="settings-banner">正在读取模型供应商…</div>}
    {!loading && !providers && <div className="settings-banner">
      <NoticeLine notice={notice ?? { message: "未能读取模型供应商。", error: true }} />
      <Button type="button" onClick={() => { setNotice(undefined); setLoading(true); setLoadAttempt(n => n + 1); }}>重新读取</Button>
    </div>}
    {!loading && providers && subTab === "vendor" && vendor && <>
      <form className="settings-provider-card" onSubmit={saveVendor}>
        <div className="settings-section-heading">
          <h2>连接凭据</h2>
        </div>
        <div className="settings-provider-top-grid">
          <label className="settings-provider-field">提供商
            <select value={vendor.id} disabled={vendorBusy} onChange={event => chooseVendor(event.target.value)}>
              {(providers.officialVendors || providers.vendors.filter(item => (item.category || "official") === "official"))
              .map(item => <option key={item.id} value={item.id}>{item.displayName}</option>)}
            </select>
          </label>
          <label className="settings-provider-field">API 密钥
            <input type="password" value={apiKey} disabled={vendorBusy} autoComplete="new-password" maxLength={4096}
              placeholder={vendor.keyConfigured ? "已使用环境变量，可留空" : "输入 API 密钥"}
              onChange={event => setApiKey(event.target.value)} />
          </label>
        </div>
        {vendor.id === "dashscope" && <Button type="button" variant="secondary"
          disabled={vendorBusy} onClick={() => chooseVendor("bailian-native")}>切换到百炼原生协议</Button>}
        {bailian && <div className="settings-provider-top-grid">
          <label className="settings-provider-field">业务空间 ID
            <input required value={workspaceId} placeholder="百炼控制台中的 Workspace ID" disabled={vendorBusy}
              onChange={event => { setWorkspaceId(event.target.value); setVendorProbe(undefined); }} />
          </label>
          <label className="settings-provider-field">地域
            <select disabled={vendorBusy} value={region} onChange={event => { setRegion(event.target.value); setVendorProbe(undefined); }}>
              {vendor.regions?.map(code => <option key={code} value={code}>{({
                "cn-beijing": "北京", "ap-southeast-1": "新加坡", "ap-northeast-1": "东京",
                "cn-hongkong": "中国香港", "eu-central-1": "法兰克福", "us-east-1": "弗吉尼亚",
              } as Record<string, string>)[code] ?? code} · {code}</option>)}
            </select>
          </label>
        </div>}
        {vendor.tasks && <p className="settings-muted">{vendor.tasks.filter(t => t !== "text" && !t.startsWith("text.") || t === "text.complete").map(taskLabel).join(" · ")}</p>}
        {!vendor.tasks && vendor.modelType && modelTypeLabels[vendor.modelType] && <p className="settings-provider-type">
          模型类型：<strong>{modelTypeLabels[vendor.modelType]}</strong>
        </p>}
        {vendorIsCustomRequest && <p className="settings-provider-custom-hint">该厂商为自定义请求协议，请填写端口。</p>}
        {!vendor.keyConfigured && !apiKey.trim() && <p className="settings-provider-warning">
          也可设置环境变量 <code>{vendor.keyEnv}</code>。
        </p>}
        {bailian ? <p className="settings-muted">{workspaceInvalid ? "请选择密钥所属的业务空间和地域。" : effectiveBaseUrl}</p> :
        <details className="settings-request-details settings-provider-custom">
          <summary>自定义 API 地址</summary>
          <div className="settings-provider-top-grid">
            <label className="settings-provider-field">API 地址
              <input value={baseUrl} disabled={vendorBusy} maxLength={2048}
                placeholder={vendor.baseUrl ? "默认地址：" + vendor.baseUrl : "由提供方配置地址"}
                onChange={event => { setBaseUrl(event.target.value); setVendorProbe(undefined); }} />
            </label>
          </div>
        </details>}
        <footer className="settings-footer">
          <NoticeLine notice={notice} />
          <Button type="submit" variant="primary" disabled={vendorBusy}>{saving ? "保存中…" : "保存"}</Button>
        </footer>
      </form>

      <section className="settings-provider-card" aria-label="模型目录">
        <div className="settings-editor-heading">
          <h3>模型目录</h3>
          <div className="settings-provider-actions">
            {!vendorIsCustomRequest && vendor.discovery !== false && <Button type="button" variant="secondary" disabled={vendorBusy || workspaceInvalid}
              onClick={() => void probeVendor()}><RefreshCw size={14} />{vendorProbe?.loading ? "获取中…" : "获取可用模型"}</Button>}
            <Button type="button" variant="ghost" disabled={vendorBusy}
              onClick={() => setModelRows(rows => [...rows, modelRow("")])}><Plus size={14} />添加模型</Button>
          </div>
        </div>
        {vendor.tasks ? <>
          {vendor.notes && <p className="settings-muted">{vendor.notes}</p>}
          {vendor.discovery === false && <p className="settings-muted">此连接支持手动添加，请填写厂商提供的模型 ID。</p>}
          <NativeDirectory key={vendor.id} result={vendorProbe} tasks={vendor.tasks} rows={modelRows}
            add={row => setModelRows(prev => [...prev.filter(m => m.id), row])} />
        </> : <ProbeNotice result={vendorProbe} rows={modelRows} />}
        <ModelRows rows={modelRows} duration={vendor.duration} tasks={vendor.tasks ?? tasks} disabled={vendorBusy} showPorts={vendorIsCustomRequest} onChange={setModelRows} />
      </section>
    </>}

    {!loading && providers && subTab === "custom" && <>
      <form className="settings-provider-card" onSubmit={saveCustom}>
        <div className="settings-section-heading">
          <h2>{editingCustomId ? "编辑供应商" : "自定义模型 API"}</h2>
          <p>填写服务地址和密钥，再获取或手动添加模型。</p>
          {editingVendor && <p className="settings-provider-type">来自内置供应商：{providers.vendors.find(item => item.id === editingVendor)?.displayName || editingVendor}</p>}
        </div>
        <div className="settings-provider-top-grid">
          <label className="settings-provider-field">名称 / ID
            <input value={customId} disabled={customBusy} readOnly={!!editingCustomId} maxLength={64} placeholder="例如 my-local-llm"
              onChange={event => setCustomId(event.target.value)} />
          </label>
          <label className="settings-provider-field">显示名称
            <WrappingInput value={customName} disabled={customBusy} maxLength={120} placeholder="可选，默认使用 ID"
              onValueChange={setCustomName} />
          </label>
          <label className="settings-provider-field">协议
            <select value={customProtocol} disabled={customBusy} onChange={event => { setCustomProtocol(event.target.value); setCustomProbe(undefined); }}>
              {providers.protocols.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select>
          </label>
          <label className="settings-provider-field">API 地址
            <input value={customBaseUrl} disabled={customBusy} maxLength={2048} placeholder="例如 http://127.0.0.1:8000/v1"
              onChange={event => { setCustomBaseUrl(event.target.value); setCustomProbe(undefined); }} />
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
            {!customIsCustomRequest && customWire?.discovery !== false && <Button type="button" variant="secondary" disabled={customBusy}
              onClick={() => void probeCustom()}><RefreshCw size={14} />{customProbe?.loading ? "获取中…" : "获取可用模型"}</Button>}
            <Button type="button" variant="ghost" disabled={customBusy}
              onClick={() => setCustomModels(rows => [...rows, { id: "", task: "" }])}><Plus size={14} />添加模型</Button>
          </div>
        </div>
        {customNative ? <NativeDirectory key={customProtocol} result={customProbe} tasks={customNative} rows={customModels}
          add={row => setCustomModels(prev => [...prev.filter(m => m.id), row])} /> :
          <ProbeNotice result={customProbe} rows={customModels} />}
        <ModelRows rows={customModels} duration={customWire?.duration} tasks={customNative ?? tasks} disabled={customBusy} showPorts={customIsCustomRequest} onChange={setCustomModels} />
        <footer className="settings-footer">
          <NoticeLine notice={notice} />
          {editingCustomId && <Button type="button" variant="ghost" disabled={customBusy} onClick={newCustom}>新建供应商</Button>}
          <Button type="submit" variant="primary" disabled={customBusy}>{saving ? "保存中…" : "保存"}</Button>
        </footer>
      </form>

      <section className="settings-provider-card" aria-label="已配置的供应商">
        <div className="settings-section-heading"><h2>已配置的供应商 <span className="settings-count lc-number">{savedProviders.length}</span></h2>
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
              {!!raw.unsupportedVideo?.length && <small>暂未接入视频协议 · {raw.unsupportedVideo.join("、")}</small>}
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
