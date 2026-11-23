import { Cable, KeyRound, Plus, RefreshCw } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "../../shared/ui/primitives";
import { readJson } from "../../shared/api/client";
import "./settings.css";

type Source = "env" | "file" | "secrets" | "unset" | "default";
type Credential = { key: string; title: string; description: string; source: Source; configured: boolean };
type ImageProfile = Record<"name" | "path" | "model" | "bodyTemplate" | "responsePath" | "responseB64Path" | "authHeader" | "authPrefix", string>;
type ImageModel = { id: string; model: string };
const kinds = {
  image: "出图 · HTTP",
  speech: "配音 · OpenAI Speech",
  previs: "Blender 白模 · 按需启动",
  comfy: "ComfyUI · 工作流",
} as const;
type Kind = keyof typeof kinds;
type Connection = {
  id: string; kind: Kind; title: string; address: string; source?: Source; locked?: boolean;
  programPath?: string; launchArgs?: string[]; programLocked?: boolean; canStart?: boolean;
  default?: boolean; profile?: ImageProfile; models?: ImageModel[]; credential?: Credential;
};
type SettingsData = { credentials: Credential[]; connections: Connection[]; imageServicesRevision: string };
type Notice = { message: string; error?: boolean };
type Probe = Notice & { reachable?: boolean; status?: string };

const fixedIds = { speech: "BREEZE_TTS_ENDPOINT", previs: "BLENDER_ENDPOINT", comfy: "COMFYUI_ENDPOINT" } as const;
const newId = () => crypto.randomUUID().replaceAll("-", "");
const blankProfile: ImageProfile = {
  name: "", path: "", model: "", bodyTemplate: "", responsePath: "", responseB64Path: "", authHeader: "", authPrefix: "",
};
const isServiceKey = (key: string) => /^(LOCAL_GEN|BLENDER|LOCAL_IMAGE_[A-F0-9]{32})_API_KEY$/.test(key);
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
        <input value={profile.name} maxLength={256} onChange={event => setProfile("name", event.target.value)} required />
      </label>}
      <label>{draft.kind === "comfy" ? "程序或安装目录" : "程序路径"}
        <input value={draft.programPath ?? ""} maxLength={4096} required disabled={draft.programLocked}
          placeholder={draft.kind === "comfy" ? "例如 D:/ComfyUI"
            : draft.kind === "previs" ? "blender.exe 或 Blender 安装目录" : "程序或启动脚本的绝对路径"}
          onChange={event => onChange({ programPath: event.target.value })} />
        <span className="settings-muted">{draft.kind === "previs" ? "渲染时按需启动 Blender。" : "启动后自动识别服务接口。"}</span>
      </label>
    </div>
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
            <span className="settings-muted">用 {"{model}"} 引用所选模型。也可使用 {"{prompt} {negative_prompt} {width} {height} {size} {steps} {seed}"}。</span>
          </label>
          {field("authHeader", "鉴权请求头", "留空关闭鉴权")}
          {field("authPrefix", "鉴权前缀", "例如 Bearer 后跟空格")}
        </div>
      </details>
    </>}
  </fieldset>;
}

export function Settings() {
  const [tab, setTab] = useState<"connections" | "credentials">("connections");
  const [data, setData] = useState<SettingsData>();
  const [revision, setRevision] = useState(0);
  const [draft, setDraft] = useState<Connection>();
  const [notice, setNotice] = useState<Notice>();
  const [busy, setBusy] = useState(false);
  const [probes, setProbes] = useState<Record<string, Probe>>({});

  useEffect(() => {
    const request = new AbortController();
    readJson<SettingsData>("/v1/settings", { cache: "no-store", signal: request.signal })
      .then(value => { setData(value); setNotice(undefined); })
      .catch(error => { if (!request.signal.aborted) setNotice({ message: error.message, error: true }); });
    return () => request.abort();
  }, [revision]);

  const connections = data?.connections ?? [];
  const saved = draft && connections.find(item => item.id === draft.id);
  const editableKinds = (Object.keys(kinds) as Kind[]).filter(kind =>
    kind !== "comfy" && (kind === "image" || !connections.some(item => item.kind === kind)));

  function openDraft(value: Connection | undefined) {
    setNotice(undefined);
    setDraft(value);
  }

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
    event.preventDefault();
    if (!draft || busy || draft.locked) return;
    const connection = {
      ...draft,
      programPath: draft.programLocked ? undefined : (draft.programPath ?? "").trim(),
      launchArgs: draft.launchArgs?.map(value => value.trim()).filter(Boolean),
      ...(draft.kind === "image" ? { profile: draft.profile ?? blankProfile } : {}),
    };
    void save({ section: "connections", connection, remove, imageServicesRevision: data?.imageServicesRevision }, updated => {
      setDraft(updated.connections.find(item => item.id === draft.id));
      setProbes(previous => Object.fromEntries(Object.entries(previous).filter(([id]) => id !== draft.id)));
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

  async function test(connection: Connection, start = false) {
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
    }
  }

  return <main className="settings-page">
    <div className="settings-content">
      <h1>设置</h1>
      <nav className="settings-tabs" aria-label="设置分类">
        <button type="button" aria-pressed={tab === "connections"} disabled={busy} onClick={() => { setTab("connections"); setNotice(undefined); }}><Cable size={16} />外置服务</button>
        <button type="button" aria-pressed={tab === "credentials"} disabled={busy} onClick={() => { setTab("credentials"); setNotice(undefined); }}><KeyRound size={16} />API 服务</button>
      </nav>
      {!data && <div className="settings-banner">
        {notice ? <><Message notice={notice} /><Button type="button" onClick={() => setRevision(revision + 1)}><RefreshCw size={14} />重试</Button></> : "正在读取配置…"}
      </div>}
      {data && tab === "connections" && <section className="settings-form">
        <div className="settings-section-heading settings-custom-heading">
          <h2>服务连接</h2>
          <Button type="button" variant="primary" disabled={busy} onClick={() => newConnection("image")}><Plus size={16} />添加连接</Button>
        </div>
        <ul className="settings-connection-list">
          {connections.map(item => <li className="settings-connection" key={item.id} data-current={draft?.id === item.id || undefined}>
            <div className="settings-connection-info">
              <strong>{item.title}</strong><span>{kinds[item.kind]}{item.default && " · 默认出图"}{item.kind === "image" && item.models?.length ? ` · ${item.models.length + 1} 个模型` : ""}</span>
              <span>{item.programPath || (item.source === "env" ? "使用部署配置" : "待填写程序路径")}</span>
              <Message notice={probes[item.id]} />
            </div>
            <div className="settings-connection-actions">
              {item.canStart && <Button type="button" disabled={busy || ["testing", "starting"].includes(probes[item.id]?.status ?? "")}
                aria-label={`启动 ${item.title}`} onClick={() => void test(item, true)}>启动连接</Button>}
              <Button type="button" disabled={busy || ["testing", "starting"].includes(probes[item.id]?.status ?? "")}
                aria-label={`测试 ${item.title}`} onClick={() => void test(item)}>测试连接</Button>
              <Button type="button" disabled={busy} aria-label={`编辑 ${item.title}`} onClick={() => openDraft(item)}>编辑</Button>
            </div>
          </li>)}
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
            {saved?.programPath && !saved.canStart && saved.kind !== "previs" && !saved.locked &&
              <p className="settings-muted">未识别到启动入口，请检查程序路径。</p>}
            <footer className="settings-footer">
              {saved && saved.kind !== "comfy" && !draft.locked && <Button type="button" variant="ghost" disabled={busy}
                onClick={event => saveConnection(event, true)}>移除连接</Button>}
              {!draft.locked && <Button type="submit" variant="primary" disabled={busy}>保存连接</Button>}
            </footer>
          </form>
          {saved?.credential && <form className="settings-inline-key" onSubmit={saveKeys}>
            <CredentialField item={{ ...saved.credential, title: "连接密钥" }} disabled={busy} />
            {!keyLocked(saved.credential) && <Button type="submit" disabled={busy}>保存密钥</Button>}
          </form>}
        </section>}
        <Message notice={notice} />
      </section>}
      {data && tab === "credentials" && <form className="settings-form" onSubmit={saveKeys}>
        <div className="settings-section-heading"><h2>供应商密钥</h2><p>密钥保存在仓库外的本机凭据文件。</p></div>
        <div className="settings-list">{data.credentials.filter(item => !isServiceKey(item.key)).map(item =>
          <CredentialField key={item.key} item={item} disabled={busy} />)}</div>
        <footer className="settings-footer"><Message notice={notice} /><Button type="submit" variant="primary" disabled={busy}>保存密钥</Button></footer>
      </form>}
    </div>
  </main>;
}
