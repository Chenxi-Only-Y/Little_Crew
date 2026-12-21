import { useId, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Check, Copy, Pencil } from "lucide-react";
import { readJson, type NodeWorkflowRequest, type NodeWorkflowResult } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import type { BoardItem } from "../../shared/workspace";
import type { EnginePlan, EnginePlanRequest } from "../canvas/enginePlan";
import { workflowArtifactText } from "../canvas/workflowArtifact";
import { WorkflowProductPreview, type TextEditField } from "./WorkflowProductPreview";
import "./workflowDocument.css";

export type EditedText = { revisionId: string; value: unknown; replan?: { request: EnginePlanRequest; plan: EnginePlan };
  shotHashes?: Record<string,string>; executionPlans?: NodeWorkflowResult["nodes"][string]["executionPlans"] };
export type EditImpact = { changed: string[]; shotHashes: Record<string,string>; replan?: EditedText["replan"] };
export type EditorSource = { nodeId: string; seriesKey?: string; revisionId?: string; base: unknown } & (
  { plan: EnginePlanRequest; confirmedHash: string; runIds: string[]; boardId?: string } |
  { workflow: NodeWorkflowRequest; boardId: string; episode: string }
);

function request<T>(body: object) {
  return readJson<T>("/v1/engine-text-artifact", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

async function copyToClipboard(text: string, dialog: Element) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const input = document.createElement("textarea");
    input.value = text;
    input.readOnly = true;
    input.style.cssText = "position:fixed;opacity:0;pointer-events:none";
    dialog.appendChild(input);
    const focus = document.activeElement;
    try {
      input.select();
      if (!document.execCommand("copy")) throw new Error("复制失败，可以选中文字后按 Ctrl+C。");
    } finally {
      input.remove();
      if (focus instanceof HTMLElement) focus.focus();
    }
  }
}

export function WorkflowTextEditor({ item, result, onClose, source, disabled, onSave, onReset, describeImpact }: {
  describeImpact?: (value: EditImpact) => string;
  item: BoardItem; result?: NodeWorkflowResult["nodes"][string]; onClose: () => void; source?: EditorSource; disabled: boolean;
  onSave: (edited: EditedText) => void; onReset?: () => void;
}) {
  const formId = useId();
  const media = !!(item.media || item.workflowAudio);
  const [editing, setEditing] = useState(false);
  const [impact, setImpact] = useState<EditImpact>();
  const [copyStatus, setCopyStatus] = useState<"copied" | "failed">();
  const [changes, setChanges] = useState<Record<string, string>>({});
  const [removedGroups, setRemovedGroups] = useState<Set<number>>(() => new Set());
  const load = useMutation({
    mutationFn: (source: EditorSource) => request<{ fields: TextEditField[]; runId: string }>(source),
    onSuccess: () => { setChanges({}); setRemovedGroups(new Set()); setEditing(true); },
  });
  const save = useMutation({
    mutationFn: (previewOnly: boolean) => {
      if (!load.variables || !load.data) throw new Error("请重新打开文字产物");
      if (!source || source.revisionId !== load.variables.revisionId
        || ("plan" in source && "plan" in load.variables && source.confirmedHash !== load.variables.confirmedHash)) {
        throw new Error("画布或文字版本已变更。请复制当前修改后，重新打开产物编辑。");
      }
      const removeIndices = [...removedGroups].sort((a, b) => a - b);
      const removedSet = new Set(removeIndices);
      const filteredChanges = Object.fromEntries(
        Object.entries(changes).filter(([fieldId]) => {
          const meta = load.data.fields.find(f => f.id === fieldId);
          return meta?.groupIndex === undefined || !removedSet.has(meta.groupIndex);
        }),
      );
      return request<EditedText | EditImpact>({
        previewOnly,
        ...load.variables, runIds: load.data.runId ? [load.data.runId] : [],
        changes: filteredChanges,
        ...(removeIndices.length ? { removeIndices } : {}),
      });
    },
    onSuccess: edited => {
      if ("changed" in edited) { setImpact(edited); return; }
      onSave(edited); setEditing(false); setImpact(undefined); setChanges({}); setRemovedGroups(new Set());
    },
  });
  const error = (editing ? save.error : load.error)?.message;
  const changed = Object.keys(changes).length > 0 || removedGroups.size > 0;
  const editor = editing && load.data ? {
    fields: load.data.fields, changes, disabled: save.isPending, removedGroups,
    onChange: (field: TextEditField, value: string) => { setImpact(undefined); setChanges(current => {
      const next = { ...current };
      if (value === field.value) delete next[field.id]; else next[field.id] = value;
      return next;
    }); },
    onToggleRemoveGroup: (groupIndex: number) => { setImpact(undefined); setRemovedGroups(current => {
      const next = new Set(current);
      if (next.has(groupIndex)) next.delete(groupIndex); else next.add(groupIndex);
      return next;
    }); },
  } : undefined;
  const editLabel = item.artifactType === "character.sheet" ? "编辑 / 删改角色" : "编辑文字";
  const copyText = media ? "" : workflowArtifactText(result, item.document);
  const actions = !media && <div className="workflow-document-actions">
    {!!copyText && <Button type="button" variant="ghost" className="icon-button workflow-edit-toggle"
      aria-label={copyStatus === "copied" ? "已复制文字" : "复制文字"} title={copyStatus === "copied" ? "已复制文字" : "复制文字"}
      onClick={event => {
        const dialog = event.currentTarget.closest("[role=dialog]");
        if (!dialog) return;
        const draft = editor?.fields.filter(field => field.groupIndex === undefined || !removedGroups.has(field.groupIndex))
          .map(field => changes[field.id] ?? field.value).join("\n\n");
        void copyToClipboard(draft ?? copyText, dialog).then(() => setCopyStatus("copied"), () => setCopyStatus("failed"));
      }}>
      {copyStatus === "copied" ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}
    </Button>}
    {source && (editing ? <>
      <Button type="button" variant="ghost" disabled={save.isPending} onClick={() => { setImpact(undefined); save.reset(); setRemovedGroups(new Set()); setEditing(false); }}>取消</Button>
      {describeImpact && changed && <Button type="button" variant="ghost" disabled={disabled || save.isPending}
        onClick={() => save.mutate(true)}>查看影响</Button>}
      <Button type="submit" form={formId} variant="primary" disabled={disabled || save.isPending || !changed}>
        {save.isPending ? "正在保存…" : "保存修改"}
      </Button>
    </> : <>
      {onReset && <Button type="button" variant="ghost" disabled={disabled} onClick={onReset}>恢复生成模式</Button>}
      <Button type="button" variant="ghost" className="icon-button workflow-edit-toggle" disabled={disabled || load.isPending}
        aria-label={editLabel} title={editLabel} aria-busy={load.isPending} onClick={() => load.mutate(source)}>
        <Pencil size={16} aria-hidden="true" />
      </Button>
    </>)}
  </div>;
  return <Modal open onOpenChange={open => { if (!open && !save.isPending) onClose(); }} title={item.title} actions={actions}
    className={media ? "workflow-full-preview workflow-media-dialog" : "workflow-document-dialog"}>
    <form id={formId} className={media ? "workflow-media-dialog-body" : "workflow-document-body"} onSubmit={event => {
      event.preventDefault();
      if (editing && changed && !disabled && !save.isPending) save.mutate(false);
    }}>
      {editing && impact && describeImpact && <div role="status" className="workflow-impact">{describeImpact(impact)}</div>}
      {error && <p className="form-error workflow-document-error" role="alert">{error}</p>}
      {copyStatus === "failed" && <p className="workflow-document-error" role="alert">复制失败，可以选中文字后按 Ctrl+C。</p>}
      <WorkflowProductPreview item={item} result={result} full editor={editor} />
      {editing && !editor?.fields.length && <p className="workflow-document-error">这份产物没有可编辑的制作文字。</p>}
    </form>
  </Modal>;
}
