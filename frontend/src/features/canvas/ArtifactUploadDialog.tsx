import { useState, type FormEvent } from "react";
import { Button, Modal } from "../../shared/ui/primitives";
import type { BoardItem } from "../../shared/workspace";
import { dependencyLabel } from "../crew/dependencies";
import { acceptedArtifactFiles, artifactUploadLabel, saveArtifactFile } from "./artifactFiles";

export function ArtifactUploadDialog({ fixedType, isScene, types, onSave, onClose }: {
  fixedType?: string; isScene?: boolean; types: string[];
  onSave: (type: string, file: NonNullable<BoardItem["upload"]>) => void; onClose: () => void;
}) {
  const [type, setType] = useState(fixedType || "");
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const accept = acceptedArtifactFiles(type, isScene);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!type || !file || busy) return;
    setBusy(true);
    setError("");
    try { onSave(type, await saveArtifactFile(file, accept)); }
    catch (issue) { setError(issue instanceof Error ? issue.message : "浏览器无法保存此文件。"); }
    finally { setBusy(false); }
  }
  return <Modal open onOpenChange={open => { if (!open && !busy) onClose(); }} title={artifactUploadLabel(fixedType, isScene)}>
    <form className="run-form" onSubmit={submit}>
      {!fixedType && <label>产物类型<select value={type} disabled={busy} required
        onChange={event => { setType(event.target.value); setFile(undefined); setError(""); }}>
        <option value="">请选择产物类型</option>
        {types.map(value => <option value={value} key={value}>{dependencyLabel(value)}</option>)}
      </select></label>}
      <label className="file-field">选择文件<input key={type} type="file" accept={accept} disabled={!type || busy}
        onChange={event => setFile(event.target.files?.[0])} required /></label>
      {error && <p className="form-error" role="alert">{error}</p>}
      <div className="form-actions"><Button type="submit" variant="primary" disabled={!file || !type || busy}>{busy ? "保存中…" : "保存到画布"}</Button></div>
    </form>
  </Modal>;
}
