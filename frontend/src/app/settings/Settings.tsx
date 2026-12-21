import { useQueryClient } from "@tanstack/react-query";
import { blenderKey } from "../../shared/api/blender";
import { comfyKey } from "./ComfyPluginSettings";
import { PluginManager } from "./PluginManager";
import { directorSurfaceHref, replaceWorkspaceLocation, withOpenDirector } from "../AppNavigation";
import { AudioLines, Box, Image, Pencil, Play, Cable, KeyRound, PackageOpen, Plus, RefreshCw } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button, WrappingInput } from "../../shared/ui/primitives";
import { readJson } from "../../shared/api/client";
import { WorkspaceArchiveSettings } from "./WorkspaceArchiveSettings";
import { ModelApiSettings } from "./ModelApiSettings";
import { WorkspaceStorageCleanup } from "./WorkspaceStorageCleanup";
import comfyIcon from "./icons/comfy.svg";
import "./settings.css";

type Source = "env" | "file" | "secrets" | "unset" | "default";
type Credential = { key: string; title: string; description: string; source: Source; configured: boolean };
type ImageProfile = Record<"name" | "path" | "model" | "bodyTemplate" | "responsePath" | "responseB64Path" | "authHeader" | "authPrefix", string>;
type ImageModel = { id: string; model: string };
const kinds = {
  image: "出图 · HTTP",
  speech: "配音 · OpenAI Speech",
  previs: "Blender 白模 · 预演",
  comfy: "ComfyUI · 工作流",
} as const;
type Kind = keyof typeof kinds;
const connectionIcons = { image: Image, speech: AudioLines, previs: Box };
function ServiceIcon({ kind }: { kind: Kind }) {
  if (kind === "comfy") return <img alt="" className="tile-art" src={comfyIcon} />;
  const Icon = connectionIcons[kind];
  return <Icon className="tile-art" aria-hidden="true" strokeWidth={1.3} />;
}
type Connection = {
  id: string; kind: Kind; title: string; address: string; source?: Source; locked?: boolean;
  programPath?: string; launchArgs?: string[]; programLocked?: boolean; canStart?: boolean;
  default?: boolean; profile?: ImageProfile; models?: ImageModel[]; credential?: Credential;
};
type SettingsData = {
  credentials: Credential[]; connections: Connection[]; imageServicesRevision: string;
  desktop?: { version: string; build: string };
};
type Notice = { message: string; error?: boolean };
type Probe = Notice & { reachable?: boolean; status?: string };

const fixedIds = { speech: "BREEZE_TTS_ENDPOINT", previs: "BLENDER_ENDPOINT", comfy: "COMFYUI_ENDPOINT" } as const;
const newId = () => crypto.randomUUID().replaceAll("-", "");
const blankProfile: ImageProfile = {
  name: "", path: "", model: "", bodyTemplate: "", responsePath: "", responseB64Path: "", authHeader: "", authPrefix: "",
};
const keyLocked = (key: Credential) => key.source === "env" || key.source === "file";

function post<T>(url: string, body: object) {
  return readJson<T>(url, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" },
    body: JSON.stringify(body),
  });
}

function Message({ notice }: { notice?: Notice }) {
  return notice && <p role={notice.error ? "alert" : "status"} className={notice.error ? "form-error" : "settings-muted"}>{notice.message}</p>;
}

function CredentialField({ item, disabled }: { item: Credential; disabled: boolean }) {
  return <label className="settings-key-field">
    <span>{item.title}<small>{item.description}</small></span>
    <span className="settings-input">
      <input name={item.key} type="password" maxLength={4096} autoComplete="new-password"
        placeholder={keyLocked(item) ? "在配置来源中修改" : item.configured ? "输入新密钥" : "输入密钥"}
        disabled={disabled || keyLocked(item)} />
      <small>{item.configured ? "已配置" : "未配置"}</small>
    </span>
  </label>;
}

function ConnectionFields({ draft, disabled, defaultLocked, onChange }: {
  draft: Connection; disabled: boolean; defaultLocked: boolean; onChange: (patch: Partial<Connection>) => void;
}) {
  const profile = draft.profile ?? blankProfile;
  const models = draft.models ?? [];
  const setProfile = (key: keyof ImageProfile, value: string) => onChange({ profile: { ...profile, [key]: value } });
  function field(key: Exclude<keyof ImageProfile, "bodyTemplate" | "name" | "model">, label: string, placeholder?: string) {
    return <label>{label}<input value={profile[key]} onChange={event => setProfile(key, event.target.value)}
      maxLength={256} placeholder={placeholder} /></label>;
  }
  return <fieldset className="settings-connection-fields" disabled={disabled}>
    <div className="settings-profile-fields">
      {draft.kind === "image" && <label>服务名称
        <WrappingInput value={profile.name} maxLength={256} onValueChange={name => setProfile("name", name)} required />
      </label>}
      <label>{draft.kind === "comfy" ? "程序或安装目录" : "程序路径"}
        <input value={draft.programPath ?? ""} maxLength={4096} required={draft.kind !== "comfy"} disabled={draft.programLocked}
          placeholder={draft.kind === "comfy" ? "例如 D:/ComfyUI"
            : draft.kind === "previs" ? "blender.exe 或 Blender 安装目录" : "程序或启动脚本的绝对路径"}
          onChange={event => onChange({ programPath: event.target.value })} />
        <span className="settings-muted">{draft.kind === "previs" ? "可手动打开 Blender，渲染时也会按需启动。" : "启动后自动识别服务接口。"}</span>
      </label>
    </div>
    {draft.kind === "comfy" && <label>服务地址
      <input value={draft.address} placeholder="http://127.0.0.1:8188" maxLength={4096}
        onChange={event => onChange({ address: event.target.value.trim() })} />
    </label>}
    {(draft.kind === "image" || draft.kind === "speech") && <details className="settings-request-details">
      <summary>启动参数（可选）</summary>
      <div className="settings-profile-fields">
        <label className="settings-profile-template">程序启动参数
          <textarea rows={2} maxLength={4096} spellCheck={false} value={(draft.launchArgs ?? []).join("\n")}
            onChange={event => onChange({ launchArgs: event.target.value.split("\n") })} />
          <span className="settings-muted">每行一个参数。使用 {"{port}"} 时，系统会填入自动分配的端口。</span>
        </label>
      </div>
    </details>}
    {draft.kind === "image" && <>
      <div className="settings-models">
        <div className="settings-editor-heading">
          <h3>出图模型</h3>
          <Button type="button" variant="ghost" onClick={() => onChange({ models: [...models, { id: newId(), model: "" }] })}>
            <Plus size={14} />添加模型
          </Button>
        </div>
        <label className="settings-model-row">
          <span>主模型</span><input aria-label="主模型" value={profile.model} maxLength={256}
            placeholder="填写该服务接受的模型 ID" onChange={event => setProfile("model", event.target.value)} />
        </label>
        {models.map((model, index) => <div className="settings-model-row" key={model.id}>
          <label htmlFor={model.id}>模型 {index + 2}</label>
          <input id={model.id} value={model.model} maxLength={256} required
            onChange={event => onChange({ models: models.map(entry => entry.id === model.id ? { ...entry, model: event.target.value } : entry) })} />
          <Button type="button" variant="ghost" aria-label={`移除模型 ${index + 2}`}
            onClick={() => onChange({ models: models.filter(entry => entry.id !== model.id) })}>移除</Button>
        </div>)}
        {defaultLocked ? draft.default && <span className="settings-muted">项目默认出图使用这条连接的主模型。</span>
          : <label className="settings-default-toggle"><input type="checkbox" checked={!!draft.default}
            onChange={event => onChange({ default: event.target.checked })} />设为项目默认出图连接</label>}
      </div>
      <details className="settings-request-details" open={!draft.source}>
        <summary>请求与响应协议</summary>
        <div className="settings-profile-fields">
          {field("path", "请求路径", "/v1/images/generations")}
          {field("responsePath", "图片 URL 字段", "data.0.url")}
          {field("responseB64Path", "图片 Base64 字段", "data.0.b64_json")}
          <label className="settings-profile-template">JSON 请求体
            <textarea value={profile.bodyTemplate} rows={5} maxLength={12000} spellCheck={false}
              onChange={event => setProfile("bodyTemplate", event.target.value)} />
            <span className="settings-muted">用 {"{model}"} 引用所选模型。支持参考图的服务可使用 {"{reference_image}"} 接收单张图片，或用 {"{reference_images}"} 接收 PNG Data URL 数组。其他变量包括 {"{prompt} {negative_prompt} {width} {height} {size} {steps} {seed}"}。</span>
          </label>
          {field("authHeader", "鉴权请求头", "留空关闭鉴权")}
          {field("authPrefix", "鉴权前缀", "例如 Bearer 后跟空格")}
        </div>
      </details>
    </>}
  </fieldset>;
}

export function Settings({ plugin }: { plugin?: string | null }) {
  const client = useQueryClient();
  const [tab, setTab] = useState<"connections" | "providers" | "workspace">("connections");
  const [data, setData] = useState<SettingsData>();
  const [loadError, setLoadError] = useState<Notice>();
  const [revision, setRevision] = useState(0);
  const [draft, setDraft] = useState<Connection>();
  const [notice, setNotice] = useState<Notice>();
  const [busy, setBusy] = useState(false);
  const [probes, setProbes] = useState<Record<string, Probe>>({});

  useEffect(() => {
    if (plugin !== "blender" && plugin !== "editing") return;
    if (tab !== "connections") { setTab("connections"); return; }
    const tile = document.getElementById("plugin-" + plugin);
    if (!tile) return;
    tile.focus({ preventScroll: true });
    tile.scrollIntoView({ block: "center" });
    // Consume this one-shot navigation request without losing the current canvas or chat.
    const url = new URL(directorSurfaceHref(new URL(location.href)), location.origin);
    url.searchParams.delete("plugin");
    replaceWorkspaceLocation(withOpenDirector(url.pathname + url.search), window.history.state);
  }, [plugin, tab]);

  useEffect(() => {
    const request = new AbortController();
    setLoadError(undefined);
    readJson<SettingsData>("/v1/settings", { cache: "no-store", signal: request.signal })
      .then(value => { setData(value); setNotice(undefined); })
      .catch(error => { if (!request.signal.aborted) setLoadError({ message: error.message, error: true }); });
    return () => request.abort();
  }, [revision]);

  const connections = data?.connections ?? [];
  const services = connections.filter(item => item.kind !== "previs" && item.kind !== "comfy");
  const blender = connections.find(item => item.kind === "previs");
  const saved = draft && connections.find(item => item.id === draft.id);
  const editableKinds = (Object.keys(kinds) as Kind[]).filter(kind =>
    kind === draft?.kind || (kind !== "comfy" && (kind === "image" || !connections.some(item => item.kind === kind))));

  function openDraft(value: Connection | undefined) {
    setNotice(undefined);
    setDraft(value);
  }

  useEffect(() => {
    if (!draft || tab !== "connections") return;
    const editor = document.querySelector<HTMLElement>(".settings-connection-editor");
    editor?.scrollIntoView({ block: "nearest" });
    editor?.querySelector<HTMLInputElement>('input:not(:disabled)')?.focus({ preventScroll: true });
  }, [draft?.id, tab]);

  function newConnection(kind: Kind) {
    openDraft({ id: kind === "image" ? newId() : fixedIds[kind], kind, title: kinds[kind], address: "", programPath: "" });
  }

  async function save(body: object, afterSave?: (updated: SettingsData) => void) {
    setNotice(undefined);
    setBusy(true);
    try {
      const updated = await post<SettingsData>("/v1/settings", body);
      setData(updated);
      afterSave?.(updated);
      setNotice({ message: "已保存。" });
    } catch (error) {
      setNotice({ message: error instanceof Error ? error.message : "保存失败。", error: true });
    } finally {
      setBusy(false);
    }
  }

  function saveConnection(event: FormEvent, remove = false) {
    const submitter = (event.nativeEvent as SubmitEvent).submitter;
    const start = !remove && submitter instanceof HTMLButtonElement && submitter.value === "start";
    event.preventDefault();
    if (!draft || busy || draft.locked) return;
    const connection = {
      ...draft,
      programPath: draft.programLocked ? undefined : (draft.programPath ?? "").trim(),
      launchArgs: draft.launchArgs?.map(value => value.trim()).filter(Boolean),
      ...(draft.kind === "image" ? { profile: draft.profile ?? blankProfile } : {}),
    };
    void save({ section: "connections", connection, remove, imageServicesRevision: data?.imageServicesRevision }, updated => {
      if (draft.kind === "comfy") void client.invalidateQueries({ queryKey: comfyKey });
      if (draft.kind === "previs") void client.invalidateQueries({ queryKey: blenderKey });
      const savedItem = updated.connections.find(item => item.id === draft.id);
      setDraft(start && savedItem?.canStart ? undefined : savedItem);
      setProbes(previous => Object.fromEntries(Object.entries(previous).filter(([id]) => id !== draft.id)));
      if (start && savedItem?.canStart) void test(savedItem, true);
    });
  }

  function saveKeys(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries([...new FormData(form)].filter(([, value]) => typeof value === "string" && value.trim()));
    if (Object.keys(values).length) void save({ section: "credentials", values }, updated => {
      form.reset();
      if (draft) setDraft(previous => previous && ({ ...previous, credential: updated.connections.find(item => item.id === draft.id)?.credential }));
    });
  }

  async function test(connection: Pick<Connection, "id">, start = false) {
    const update = (result: Probe) => setProbes(previous => ({ ...previous, [connection.id]: result }));
    const request = (operation: "test" | "start") => post<Probe>(`/v1/settings/${operation}`, { key: connection.id });
    update({ status: start ? "starting" : "testing", message: start ? "正在请求启动…" : "检测中…" });
    try {
      let result = await request(start ? "start" : "test");
      for (let attempt = 0; result.status === "starting" && attempt < 90; attempt++) {
        update(result);
        await new Promise(resolve => window.setTimeout(resolve, 2000));
        result = await request("test");
      }
      update(result.status === "starting"
        ? { status: "waiting", message: "程序尚未就绪，可以稍后再测试连接。" }
        : { ...result, error: !result.reachable && !["offline", "starting"].includes(result.status ?? "") });
    } catch (error) {
      update({ message: error instanceof Error ? error.message : start ? "启动失败。" : "测试失败。", error: true });
    } finally {
      if (connection.id === fixedIds.comfy) void client.invalidateQueries({ queryKey: comfyKey });
    }
  }

  return <main className="settings-page" data-settings-tab={tab}>
    <div className="settings-content">
      <div>
        <h1>设置</h1>
        {data?.desktop && <p className="settings-build">
          桌面版 {data.desktop.version} · 构建 {data.desktop.build}
        </p>}
      </div>
      <nav className="settings-tabs" aria-label="设置分类">
        <button type="button" aria-pressed={tab === "connections"} disabled={busy} onClick={() => { setTab("connections"); setNotice(undefined); }}><Cable size={16} />外置服务</button>
        <button type="button" aria-pressed={tab === "providers"} disabled={busy} onClick={() => { setTab("providers"); setNotice(undefined); }}><KeyRound size={16} />模型 API</button>
        <button type="button" aria-pressed={tab === "workspace"} disabled={busy} onClick={() => setTab("workspace")}><PackageOpen size={16} />工作台备份</button>
      </nav>
      <div className="settings-body">
      {tab === "workspace" && <><WorkspaceArchiveSettings /><WorkspaceStorageCleanup /></>}
      {tab === "connections" && <PluginManager connection={(id, desktop) => {
        if (id === "comfy") {
          const item = connections.find(row => row.kind === "comfy");
          const probe = probes[fixedIds.comfy];
          const waiting = busy || probe?.status === "starting" || probe?.status === "testing";
          const location = item?.programPath || item?.address;
          return <>
            {item?.canStart && <Button disabled={waiting} aria-label="启动 ComfyUI"
              onClick={() => void test(item, true)}><Play size={14}/>{probe?.status === "starting" ? "启动中…" : "启动"}</Button>}
            {item && <Button disabled={waiting} aria-label="测试 ComfyUI"
              onClick={() => void test(item)}>{probe?.status === "testing" ? "检测中…" : "测试连接"}</Button>}
            {data && <Button className="extension-path" title={location || "设置路径"} aria-label="编辑 ComfyUI 连接"
              variant="ghost" disabled={waiting} onClick={() => item ? openDraft(item) : newConnection("comfy")}>
              <Pencil size={13}/><span>{location || "设置路径"}</span>
            </Button>}
            {!item?.programPath && <p className="settings-muted">可连接已有服务，或安装 ComfyUI 后设置程序目录。</p>}
            <Message notice={probe} />
          </>;
        }
        const item = id === "blender" ? blender : undefined;
        const name = id === "blender" ? "Blender" : "OpenFilm";
        const startKey = item?.canStart ? item.id : id === "blender" ? "BLENDER_DESKTOP" : "OPENFILM_DESKTOP";
        const probe = probes[startKey] ?? (item && probes[item.id]);
        const waiting = busy || probe?.status === "starting" || probe?.status === "testing";
        const location = item?.programPath || item?.address;
        return <>
          {desktop && <Button disabled={waiting} aria-label={"启动 " + name}
            onClick={() => void test({ id: startKey }, true)}>
            <Play size={14}/>{probe?.status === "starting" ? "启动中…" : "启动"}
          </Button>}
          {item && <Button disabled={waiting} aria-label="测试 Blender" onClick={() => void test(item)}>
            {probe?.status === "testing" ? "检测中…" : "测试连接"}
          </Button>}
          {id === "blender" && data && <Button className="extension-path" title={location || "设置 Blender 路径"}
            aria-label="编辑 Blender 路径" variant="ghost" disabled={waiting}
            onClick={() => item ? openDraft(item) : newConnection("previs")}>
            <Pencil size={13}/><span>{location || "设置路径"}</span>
          </Button>}
          <Message notice={probe} />
        </>;
      }} />}
      {tab !== "workspace" && !data && <div className="settings-banner">
        {loadError ? <><Message notice={loadError} /><Button type="button" onClick={() => setRevision(revision + 1)}><RefreshCw size={14} />重试</Button></> : "正在读取配置…"}
      </div>}
      {data && tab === "connections" && <section className="settings-form">
        <div className="settings-section-heading settings-custom-heading">
          <h2>服务连接 <span className="settings-count lc-number">{services.length}</span></h2>
          <Button type="button" variant="primary" disabled={busy} onClick={() => newConnection("image")}><Plus size={16} />添加连接</Button>
        </div>
        <ul className="service-grid">
          {services.map(item => {
            const probe = probes[item.id];
            const checking = probe?.status === "testing" || probe?.status === "starting";
            const configurable = !item.locked && !item.programLocked;
            const action = item.canStart ? "启动" : configurable ? "配置启动" : "由环境管理";
            const path = item.programPath || item.address || "未设置程序路径";
            return <li className="external-tile" key={item.id} data-tone={item.kind} data-current={draft?.id === item.id || undefined}>
              <ServiceIcon kind={item.kind} />
              <div className="service-line">
                <Button variant="ghost" type="button" disabled={busy || checking} aria-label={`编辑 ${item.title}`}
                  title="编辑连接" onClick={() => openDraft(item)}><Pencil size={16}/></Button>
              </div>
              <div className="service-copy">
                <h3>{item.title}</h3>
                <p>{kinds[item.kind].replace(item.title + " · ", "")}{item.default && " · 默认出图"}{item.kind === "image" && item.models?.length ? ` · ${item.models.length + 1} 个模型` : ""}</p>
                <span title={path}>{path}</span>
              </div>
              <Message notice={probe} />
              <div className="external-actions">
                <Button type="button" variant="primary" disabled={busy || checking || (!item.canStart && !configurable)}
                  aria-label={action + " " + item.title} onClick={() => item.canStart ? void test(item, true) : openDraft(item)}>
                  <Play size={14}/>{probe?.status === "starting" ? "启动中…" : action}
                </Button>
                <Button type="button" disabled={busy || checking} aria-label={`测试 ${item.title}`} onClick={() => void test(item)}>
                  {probe?.status === "testing" ? "检测中…" : "测试连接"}
                </Button>
              </div>
            </li>;
          })}
        </ul>
        {draft && <section className="settings-connection-editor" key={draft.id} aria-label="连接配置">
          <div className="settings-editor-heading">
            <h3>{saved ? `编辑 ${saved.title}` : "新建连接"}</h3>
            <Button type="button" variant="ghost" disabled={busy} onClick={() => openDraft(undefined)}>关闭</Button>
          </div>
          <form onSubmit={saveConnection}>
            {!saved && <label className="settings-protocol">服务协议
              <select aria-label="服务协议" value={draft.kind} disabled={busy} onChange={event => newConnection(event.target.value as Kind)}>
                {editableKinds.map(kind => <option key={kind} value={kind}>{kinds[kind]}</option>)}
              </select>
            </label>}
            <ConnectionFields draft={draft} disabled={busy || !!draft.locked}
              defaultLocked={!!saved?.default || connections.some(item => item.kind === "image" && !!item.default && !!item.locked)}
              onChange={patch => setDraft(previous => previous && ({ ...previous, ...patch }))} />
            {draft.locked && <p className="settings-muted">此连接由环境配置管理。</p>}
            {saved?.programPath && !saved.canStart && !saved.locked &&
              <p className="settings-muted">未识别到启动入口，请检查程序路径。</p>}
            <footer className="settings-footer">
              {saved && saved.kind !== "comfy" && !draft.locked && <Button type="button" variant="ghost" disabled={busy}
                onClick={event => saveConnection(event, true)}>移除连接</Button>}
              {!draft.locked && <>
                <Button type="submit" disabled={busy}>保存连接</Button>
                <Button type="submit" value="start" variant="primary"
                  disabled={busy || !draft.programPath?.trim() || ["starting", "testing"].includes(probes[draft.id]?.status ?? "")}>
                  保存并启动
                </Button>
              </>}
            </footer>
          </form>
          {saved?.credential && <form className="settings-inline-key" onSubmit={saveKeys}>
            <CredentialField item={{ ...saved.credential, title: "连接密钥" }} disabled={busy} />
            {!keyLocked(saved.credential) && <Button type="submit" disabled={busy}>保存密钥</Button>}
          </form>}
        </section>}
        <Message notice={notice} />
      </section>}
      {data && tab === "providers" && <ModelApiSettings />}
      </div>
    </div>
  </main>;
}
