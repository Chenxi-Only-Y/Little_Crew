import { useEffect, useState } from "react";
import { readJson } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";

type Totals = { media: number; cache: number; bytes: number };
type Batch = Totals & { id: string; createdAt: number };
type Preview = Totals & { token: string; batches: Batch[] };
type Action = "preview" | "quarantine" | "restore" | "purge";

function workspaceReferences() {
  const pattern = /[a-f0-9]{32}\.(?:png|jpg|webp|mp4|wav)/gi;
  const media = new Set<string>();
  for (const storage of [localStorage, sessionStorage]) {
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (!key) continue;
      for (const match of (storage.getItem(key) ?? "").matchAll(pattern)) {
        media.add(match[0].toLowerCase());
      }
    }
  }
  return { version: 1, boards: {}, media: [...media] };
}

function request<T>(body: object, signal?: AbortSignal) {
  return readJson<T>("/v1/settings/storage-cleanup", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" },
    body: JSON.stringify(body), signal,
  });
}

function size(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

export function WorkspaceStorageCleanup() {
  const [preview, setPreview] = useState<Preview>();
  const [batches, setBatches] = useState<Batch[]>([]);
  const [deleting, setDeleting] = useState<Batch>();
  const [busy, setBusy] = useState<Action>();
  const [notice, setNotice] = useState<{ text: string; error?: boolean }>();

  useEffect(() => {
    const controller = new AbortController();
    void request<{ batches: Batch[] }>({ action: "list" }, controller.signal)
      .then(result => setBatches(result.batches))
      .catch(error => {
        if (!controller.signal.aborted) setNotice({ text: error.message, error: true });
      });
    return () => controller.abort();
  }, []);

  async function operate(action: Action, batch?: string) {
    setBusy(action);
    setNotice(undefined);
    try {
      const result = await request<Preview>({
        action, batch, token: action === "quarantine" ? preview?.token : undefined,
        confirmed: action === "quarantine" || action === "purge",
        workspace: action === "restore" ? undefined : workspaceReferences(),
      });
      setBatches(result.batches);
      setPreview(action === "preview" ? result : undefined);
      setDeleting(undefined);
      if (action === "quarantine") setNotice({ text: "已移入隔离区，可从下方恢复。" });
      if (action === "restore") setNotice({ text: "已恢复到原目录。" });
      if (action === "purge") setNotice({ text: `已清理 ${size(result.bytes)}。` });
    } catch (error) {
      if (action === "quarantine") setPreview(undefined);
      if (action === "purge") setDeleting(undefined);
      setNotice({ text: error instanceof Error ? error.message : "存储操作失败。", error: true });
    } finally {
      setBusy(undefined);
    }
  }

  return <section className="settings-form" aria-label="存储清理">
    <div className="settings-section-heading">
      <h2>存储清理</h2>
      <p>扫描当前工作台和服务端记录中已超过 30 天的无引用媒体及旧缓存。</p>
    </div>
    <div className="settings-connection-actions">
      <Button type="button" disabled={!!busy} onClick={() => void operate("preview")}>
        {busy === "preview" ? "正在扫描…" : "扫描可清理文件"}
      </Button>
      {preview && preview.media + preview.cache > 0 &&
        <Button type="button" disabled={!!busy} onClick={() => void operate("quarantine")}>
          {busy === "quarantine" ? "正在移动…" : "移入隔离区"}
        </Button>}
    </div>
    {preview && <p role="status" className="settings-muted">{preview.media + preview.cache
      ? `${preview.media} 个媒体文件、${preview.cache} 条缓存，共 ${size(preview.bytes)}。`
      : "没有可清理的文件。"}</p>}
    {notice && <p role={notice.error ? "alert" : "status"} className={notice.error ? "form-error" : "settings-muted"}>{notice.text}</p>}
    {!!batches.length && <ul className="settings-connection-list">
      {batches.map(batch => <li key={batch.id} className="settings-connection">
        <div><strong>{new Date(batch.createdAt * 1000).toLocaleString("zh-CN")}</strong>
          <p className="settings-muted">{batch.media} 个媒体 · {batch.cache} 条缓存 · {size(batch.bytes)}</p>
        </div>
        <div className="settings-connection-actions">
          <Button type="button" disabled={!!busy} onClick={() => void operate("restore", batch.id)}>恢复</Button>
          <Button type="button" disabled={!!busy} onClick={() => setDeleting(batch)}>永久删除</Button>
        </div>
      </li>)}
    </ul>}
    <Modal open={!!deleting} onOpenChange={open => { if (!open && !busy) setDeleting(undefined); }} title="永久删除隔离文件">
      <p>本次将释放 {size(deleting?.bytes ?? 0)}。如其他浏览器保存过本工作区的草稿，请先在该浏览器核对素材。</p>
      <div className="form-actions">
        <Button type="button" disabled={!!busy} onClick={() => setDeleting(undefined)}>取消</Button>
        <Button type="button" variant="primary" disabled={!!busy} onClick={() => void operate("purge", deleting?.id)}>
          {busy === "purge" ? "正在清理…" : "确认永久删除"}
        </Button>
      </div>
    </Modal>
  </section>;
}
