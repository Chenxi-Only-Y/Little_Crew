import { Download, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { readJson } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import { archiveSizeLimit, exportWorkspace, importWorkspace } from "../workspace/workspaceArchive";

export function WorkspaceArchiveSettings() {
  const upload = useRef<HTMLInputElement>(null);
  const [notice, setNotice] = useState<{ text: string; error?: boolean; imported?: boolean }>();
  const [preparing, setPreparing] = useState(false);

  function download() {
    try {
      const data = new Blob([exportWorkspace()], { type: "application/json" });
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = "小剧组-工作台备份.json";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setNotice({ text: "无法读取当前工作台，导出未完成。", error: true });
    }
  }

  async function restore(file: File) {
    try {
      if (file.size > archiveSizeLimit) throw new Error("工作台备份最多 12 MB。");
      showImported(await file.text());
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "无法导入备份。", error: true });
    }
  }

  function showImported(text: string) {
    const summary = importWorkspace(text);
    const imported = summary.imported > 0 || summary.boards > 0;
    setNotice({ text: "已导入 " + summary.imported + " 个项目和 " + summary.boards + " 份画布记录，跳过 " +
      summary.skipped + " 个已存在的项目。", imported });
  }

  async function downloadFull() {
    setPreparing(true);
    setNotice(undefined);
    try {
      const { download: url } = await readJson<{ download: string }>("/v1/settings/workspace-archive", {
        method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" }, body: exportWorkspace(),
      });
      const link = document.createElement("a");
      link.href = url;
      link.download = "Little-Crew-workspace.zip";
      link.click();
      setNotice({ text: "完整工作台备份已开始下载。" });
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "无法导出完整备份。", error: true });
    } finally {
      setPreparing(false);
    }
  }

  return <section className="settings-form">
    <div className="settings-section-heading">
      <h2>工作台备份</h2>
      <p>完整备份含画布、工作台媒体、系列资产和运行记录。换机后在新工作目录恢复，并重新填写模型连接。</p>
    </div>
    <div className="settings-connection-actions">
      <Button type="button" disabled={preparing} onClick={() => void downloadFull()}><Download size={16} />
        {preparing ? "正在准备完整备份…" : "导出完整备份"}
      </Button>
      <Button type="button" onClick={download}><Download size={16} />仅导出画布</Button>
      <Button type="button" onClick={() => upload.current?.click()}><Upload size={16} />导入画布文件</Button>
      <Button type="button" onClick={() => void readJson<unknown>("/v1/settings/workspace-archive/restored")
        .then(data => showImported(JSON.stringify(data)))
        .catch((error: Error) => setNotice({ text: error.message, error: true }))}>导入已恢复的画布</Button>
      <input ref={upload} type="file" accept=".json,application/json" hidden onChange={event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = "";
        if (file) void restore(file);
      }} />
    </div>
    {notice && <p className={notice.error ? "form-error" : "settings-muted"} role={notice.error ? "alert" : "status"}>
      {notice.text}{notice.imported && <> <a href="/workspace">打开工作台</a></>}
    </p>}
  </section>;
}
