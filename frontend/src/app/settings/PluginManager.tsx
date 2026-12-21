import { useRef, useState, type ReactNode } from "react";
import { FileArchive, RefreshCw, Upload } from "lucide-react";
import { jianyingCommand, jianyingKey, useJianying, useDefaultEditor, type EditorPreference, type JianyingState } from "../../shared/api/externalEditors";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Modal } from "../../shared/ui/primitives";
import { useBlenderSettings } from "./BlenderPluginSettings";
import { useOpenFilmSettings } from "./OpenFilmPluginSettings";

import blenderIcon from "./icons/blender.png";
import jianyingIcon from "./icons/jianying.png";
import openfilmIcon from "./icons/openfilm.png";

import { ComfyWorkflows } from "./ComfyWorkflows";
import { comfyAction, useComfySettings } from "./ComfyPluginSettings";
import comfyIcon from "./icons/comfy.svg";

const icons = { comfy: comfyIcon, blender: blenderIcon, openfilm: openfilmIcon };

type Plugin = ReturnType<typeof useComfySettings> | ReturnType<typeof useBlenderSettings> | ReturnType<typeof useOpenFilmSettings>;
type Picked = { file: File; id: Plugin["id"]; hash: string };

const packageLimits = { comfy: 20_000, blender: 2_000_000, openfilm: 350_000 };
const packageSize = (id: Plugin["id"]) => id === "blender" ? "2 MB" : packageLimits[id] / 1000 + " KB";

async function readPackage(file: File, plugin: Plugin): Promise<Picked> {
  if (!/\.zip$/i.test(file.name) || !file.size || file.size > packageLimits[plugin.id])
    throw new Error("请选择对应的插件 ZIP，大小不超过 " + packageSize(plugin.id) + "。");
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
  if (!plugin.data?.packageSha256 || hash !== plugin.data.packageSha256)
    throw new Error("插件或版本不匹配。请选择本版 LittleCrew-" + plugin.name + ".zip。");
  return { file, id: plugin.id, hash };
}

function description(plugin: Plugin) {
  const { data } = plugin;
  if (!data) return plugin.isFetching ? "正在检测…" : "无法读取状态，请重新检测";
  const detected = plugin.id === "comfy" ? plugin.data?.programAvailable : data.available;
  const app = plugin.id === "openfilm" && plugin.data?.mode === "cli" ? "已检测到 CLI"
    : detected ? "程序已安装" : "未检测到本机程序";
  const state = data.enabled ? "插件已启用" : data.installed ? "插件已停用"
    : data.localPackage ? "插件待启用" : "需导入插件包";
  return app + " · " + state;
}

export function PluginManager({ connection }: {
  connection: (id: Plugin["id"], desktop: boolean) => ReactNode;
}) {
  const blender = useBlenderSettings();
  const film = useOpenFilmSettings();
  const jy = useJianying();
  const defaultEditor = useDefaultEditor();
  const comfy = useComfySettings();
  const plugins = [film, comfy, blender];
  const client = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<Plugin["id"]>();
  const [picked, setPicked] = useState<Picked>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  const [notice, setNotice] = useState("");
  const selected = plugins.find(p => p.id === target);
  const pending = !!busy;
  async function changeJianying(action: "install" | "enable" | "disable" | "probe") {
    if (pending) return;
    setError(""); setNotice(""); setBusy("jianying");
    try {
      const state = await jianyingCommand<JianyingState>({ action });
      await client.cancelQueries({ queryKey: jianyingKey });
      client.setQueryData(jianyingKey, state);
      void client.invalidateQueries({ queryKey: ["crew-catalog"] });
      if (action === "probe" && !state.connected) throw new Error("剪映连接已断开，请重新测试。");
      setNotice(action === "probe" ? "剪映已连接，草稿查询正常" : state.enabled ? "剪映 MCP 已启用" : "剪映 MCP 已停用");
    } catch (e) {
      setError(e instanceof Error ? e.message : "连接失败");
      void jy.refetch();
    } finally { setBusy(""); }
  }
  const checking = jy.isFetching || plugins.some(p => p.isFetching);
  function choose(id?: Plugin["id"]) {
    if (pending) return;
    setPicked(undefined); setError(""); setNotice(""); setDrag(false); setTarget(id);
  }
  async function inspect(files: FileList | null) {
    if (!files?.length || pending || !selected) return;
    setError(""); setPicked(undefined); setBusy("inspect");
    try {
      if (files.length !== 1) throw new Error("每次请选择一个插件包。");
      setPicked(await readPackage(files[0], selected));
    } catch (e) {
      setError(e instanceof Error ? e.message : "读取插件包失败。");
    } finally { setBusy(""); }
  }
  async function manageComfy(action: "uninstall" | "stop") {
    if (pending) return;
    setBusy("comfy"); setError(""); setNotice("");
    try {
      const state = await comfyAction(action);
      await client.cancelQueries({ queryKey: comfy.key });
      client.setQueryData(comfy.key, state);
      void client.invalidateQueries({ queryKey: ["crew-catalog"] });
      setNotice(action === "stop" ? "已停止小剧组启动的 ComfyUI" : "已卸载工作流插件，保留 ComfyUI、模型和产物");
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
      void comfy.refetch();
    } finally { setBusy(""); }
  }
  async function change(plugin: Plugin, enable: boolean, pkg?: Picked) {
    if (pending) return;
    setError(""); setNotice(""); setBusy(plugin.id);
    try {
      if (pkg && (pkg.hash !== plugin.data?.packageSha256 || pkg.id !== plugin.id))
        throw new Error("插件版本已变化，请重新选择插件包。");
      let encoded: string | undefined;
      if (pkg) {
        const bytes = new Uint8Array(await pkg.file.arrayBuffer());
        const parts = [];
        for (let i = 0; i < bytes.length; i += 16384)
          parts.push(String.fromCharCode(...bytes.subarray(i, i + 16384)));
        encoded = btoa(parts.join(""));
      }
      const local = enable && !pkg && !plugin.data?.installed && !!plugin.data?.localPackage;
      const state = await plugin.configure(enable, encoded, local);
      await client.cancelQueries({ queryKey: plugin.key });
      client.setQueryData(plugin.key, state);
      void client.invalidateQueries({ queryKey: ["crew-catalog"] });
      if (state.enabled !== enable) throw new Error("插件状态与预期不符，请重新检测。");
      setNotice(plugin.name + (pkg || local ? " 已安装并启用" : enable ? " 已启用" : " 已停用"));
      setTarget(undefined); setPicked(undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : "插件设置失败。");
      void plugin.refetch();
    } finally { setBusy(""); }
  }
  return <section className="plugin-manager" aria-label="插件管理">
    <header className="settings-section-heading settings-custom-heading">
      <h2>插件管理</h2>
      <div className="settings-connection-actions">
        <label className="plugin-default">默认剪辑工具
          <select value={defaultEditor.value} disabled={pending}
            onChange={e => defaultEditor.select(e.target.value as EditorPreference)}>
            <option value="auto">自动选择</option>
            <option value="jianying" disabled={!jy.data?.enabled}>剪映 MCP{!jy.data?.enabled && " · 未启用"}</option>
            <option value="openfilm" disabled={!film.data?.enabled}>OpenFilm{!film.data?.enabled && " · 未启用"}</option>
            <option value="none">不剪辑</option>
          </select>
        </label>
        <Button type="button" variant="ghost" disabled={checking || pending} onClick={() => {
          setError(""); setNotice(""); plugins.forEach(p => void p.refetch()); void jy.refetch();
        }}><RefreshCw size={15}/>重新检测</Button>
      </div>
    </header>
    <div className="extension-grid">
      <article className="external-tile" data-tone="jianying" id="plugin-editing" tabIndex={-1}>
        <img className="tile-art" alt="" src={jianyingIcon} />
        <div className="extension-copy">
          <span className="extension-state" data-enabled={!!jy.data?.enabled}>
            {jy.isError ? "检测失败" : !jy.data ? "正在检测…" : jy.data.enabled ? jy.data.connected ? "已连接" : "已启用 · 待测试"
              : jy.data.damaged ? "连接器文件异常" : jy.data.installed ? "插件已停用"
              : jy.data.available ? "程序已安装 · 待安装连接器" : "未检测到本机程序"}</span>
          <h3>剪映 MCP</h3><p>剪映专业版 · 多轨剪辑{jy.data && " · v" + jy.data.version}</p>
        </div>
        {jy.data && !jy.data.node && <p>需要 Node.js 18.17 或更高版本</p>}
        {jy.isError && <p className="form-error">读取失败，请重新检测。</p>}
        {jy.data && !jy.data.available && !jy.data.connected && <p>未检测到剪映专业版，请先安装或打开客户端。</p>}
        <div className="external-actions">
          {jy.data?.enabled ?
            <Button type="button" disabled={pending} onClick={() => void changeJianying("probe")}>
              {busy === "jianying" ? "处理中…" : "启动并测试"}</Button>
          : <Button type="button" variant="primary" disabled={pending || !jy.data?.node || jy.isError}
            onClick={() => void changeJianying(jy.data?.installed ? "enable" : "install")}>
            {busy === "jianying" ? "处理中…" : jy.data?.damaged ? "重新安装并启用" : jy.data?.installed ? "启用插件" : "安装并启用"}</Button>}
          {jy.data?.configured && <Button type="button" disabled={pending} aria-label="停用剪映 MCP"
            onClick={() => void changeJianying("disable")}>停用插件</Button>}
        </div>
      </article>
      {plugins.map(p => {
        const { data } = p;
        const label = data?.installed || data?.localPackage ? "启用插件" : "导入插件包";
        const working = busy === p.id;
        return <article key={p.id} className="external-tile" data-tone={p.id} id={"plugin-" + p.id} tabIndex={-1}>
          <img className="tile-art" alt="" src={icons[p.id]} />
          <div className="extension-copy">
            <span className="extension-state" data-enabled={!!data?.enabled}>{description(p)}</span>
            <h3>{p.name}</h3>
            <p>{p.id === "blender" ? "白模预演" : p.id === "comfy" ? "本机出图与重绘" : "视频剪辑"}</p>
          </div>
          {data && !data.available && <p className="extension-missing">{p.missing}</p>}
          {data && <>
            {p.id !== "comfy" && data.enabled && <label className="plugin-default">默认打开
              <select aria-label={p.name + " 默认打开"} value={p.direct ? "direct" : "internal"}
                onChange={e => p.setDirect(e.target.value === "direct")}>
                <option value="direct">{p.external}</option><option value="internal">{p.internal}</option>
              </select>
            </label>}
            <div className="external-actions">
            {!data.enabled && data.available && <Button type="button" variant="primary" disabled={pending}
              aria-label={label + " " + p.name} onClick={() => data.installed || data.localPackage
                ? void change(p, true) : choose(p.id)}>
              {!data.installed && !data.localPackage && <Upload size={15} />}{working ? label + "中…" : label}
            </Button>}
            {(data.enabled || (p.id === "openfilm" && p.data?.configured)) &&
              <Button type="button" disabled={pending} aria-label={"停用 " + p.name}
                onClick={() => void change(p, false)}>{working ? "停用中…" : "停用插件"}</Button>}
            {connection(p.id, p.id === "openfilm" ? p.data?.mode === "desktop" : data.available)}
            {p.id === "comfy" && data.enabled && <ComfyWorkflows disabled={pending} />}
            {p.id === "comfy" && p.data?.managed && <Button type="button" disabled={pending || p.data.busy}
              onClick={() => void manageComfy("stop")}>停止服务</Button>}
            {p.id === "comfy" && data.installed && !data.enabled && <Button type="button" variant="ghost"
              disabled={pending} onClick={() => void manageComfy("uninstall")}>卸载插件</Button>}
            </div>
          </>}
        </article>;
      })}
    </div>
    {notice && <p role="status" className="settings-muted">{notice}</p>}
    {!selected && error && <p role="alert">{error}</p>}
    <Modal open={!!selected} onOpenChange={open => { if (!open) choose(); }}
      title={"安装 " + (selected?.name ?? "")} className="plugin-installer">
      <div className="plugin-install-body">
        <p>选择当前版本的 LittleCrew-{selected?.name}.zip，无需解压。</p>
        <input type="file" accept=".zip" hidden ref={input} onChange={e => {
          void inspect(e.currentTarget.files); e.currentTarget.value = "";
        }}/>
        <button type="button" className="plugin-drop" data-drag={drag} disabled={pending}
          onClick={() => input.current?.click()}
          onDragOver={e => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={e => { e.preventDefault(); setDrag(false); void inspect(e.dataTransfer.files); }}>
          {picked ? <FileArchive size={26}/> : <Upload size={26}/>}
          <strong>{busy === "inspect" ? "正在校验…" : picked?.file.name ?? "选择或拖入插件包"}</strong>
          <span>{picked ? Math.ceil(picked.file.size / 1000) + " KB · 点击重新选择" : selected ? "ZIP · 最大 " + packageSize(selected.id) : "ZIP"}</span>
        </button>
        {selected && picked && <div role="status">
          <strong>{selected.name} · 版本匹配</strong>
          <p>{!selected.data?.available ? selected.missing : selected.data.enabled ? "当前版本已启用。" : selected.detail}</p>
        </div>}
        {error && <p role="alert">{error}</p>}
        <footer>
          <Button variant="ghost" disabled={pending} onClick={() => choose()}>取消</Button>
          <Button variant="primary" disabled={!picked || !selected?.data?.available || selected.data.enabled || pending}
            onClick={() => selected && picked && void change(selected, true, picked)}>
            {pending && busy !== "inspect" ? "安装中…" : "安装并启用"}
          </Button>
        </footer>
      </div>
    </Modal>
  </section>;
}
