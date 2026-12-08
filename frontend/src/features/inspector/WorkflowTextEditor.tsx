import { useId, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { readJson, type NodeWorkflowRequest, type NodeWorkflowResult } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import type { BoardItem } from "../../shared/workspace";
import type { EnginePlan, EnginePlanRequest } from "../canvas/enginePlan";
import { WorkflowProductPreview, type TextEditField } from "./WorkflowProductPreview";
import "./workflowDocument.css";

export type EditedText = { revisionId: string; value: unknown; replan?: { request: EnginePlanRequest; plan: EnginePlan } };
export type EditorSource = { nodeId: string; seriesKey?: string; revisionId?: string; base: unknown } & (
  { plan: EnginePlanRequest; confirmedHash: string; runIds: string[] } |
  { workflow: NodeWorkflowRequest; boardId: string; episode: string }
);

function request<T>(body: object) {
  return readJson<T>("/v1/engine-text-artifact", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export function WorkflowTextEditor({ item, result, onClose, source, disabled, onSave, onReset }: {
  item: BoardItem; result?: NodeWorkflowResult["nodes"][string]; onClose: () => void; source?: EditorSource; disabled: boolean;
  onSave: (edited: EditedText) => void; onReset?: () => void;
}) {
  const formId = useId();
  const media = !!(item.media || item.workflowAudio);
  const [editing, setEditing] = useState(false);
  const [changes, setChanges] = useState<Record<string, string>>({});
  const [removedGroups, setRemovedGroups] = useState<Set<number>>(() => new Set());
  const load = useMutation({
    mutationFn: (source: EditorSource) => request<{ fields: TextEditField[]; runId: string }>(source),
    onSuccess: () => { setChanges({}); setRemovedGroups(new Set()); setEditing(true); },
  });
  const save = useMutation({
    mutationFn: () => {
      if (!load.variables || !load.data) throw new Error("请重新打开文字产物");
      const removeIndices = [...removedGroups].sort((a, b) => a - b);
      const removedSet = new Set(removeIndices);
      const filteredChanges = Object.fromEntries(
        Object.entries(changes).filter(([fieldId]) => {
          const meta = load.data.fields.find(f => f.id === fieldId);
          return meta?.groupIndex === undefined || !removedSet.has(meta.groupIndex);
        }),
      );
      return request<EditedText>({
        ...load.variables, runIds: load.data.runId ? [load.data.runId] : [],
        changes: filteredChanges,
        ...(removeIndices.length ? { removeIndices } : {}),
      });
    },
    onSuccess: edited => { onSave(edited); setEditing(false); setChanges({}); setRemovedGroups(new Set()); },
  });
  const error = (editing ? save.error : load.error)?.message;
  const changed = Object.keys(changes).length > 0 || removedGroups.size > 0;
  const editor = editing && load.data ? {
    fields: load.data.fields, changes, disabled: save.isPending, removedGroups,
    onChange: (field: TextEditField, value: string) => setChanges(current => {
      const next = { ...current };
      if (value === field.value) delete next[field.id]; else next[field.id] = value;
      return next;
    }),
    onToggleRemoveGroup: (groupIndex: number) => setRemovedGroups(current => {
      const next = new Set(current);
      if (next.has(groupIndex)) next.delete(groupIndex); else next.add(groupIndex);
      return next;
    }),
  } : undefined;
  const editLabel = item.artifactType === "character.sheet" ? "编辑 / 删改角色" : "编辑文字";
  const actions = !media && source && <div className="workflow-document-actions">
    {editing ? <>
      <Button type="button" variant="ghost" disabled={save.isPending} onClick={() => { save.reset(); setRemovedGroups(new Set()); setEditing(false); }}>取消</Button>
      <Button type="submit" form={formId} variant="primary" disabled={disabled || save.isPending || !changed}>
        {save.isPending ? "正在保存…" : "保存修改"}
      </Button>
    </> : <>
      {onReset && <Button type="button" variant="ghost" disabled={disabled} onClick={onReset}>恢复生成模式</Button>}
      <Button type="button" variant="ghost" className="icon-button workflow-edit-toggle" disabled={disabled || load.isPending}
        aria-label={editLabel} title={editLabel} aria-busy={load.isPending} onClick={() => load.mutate(source)}>
        <Pencil size={16} aria-hidden="true" />
      </Button>
    </>}
  </div>;
  return <Modal open onOpenChange={open => { if (!open && !save.isPending) onClose(); }} title={item.title} actions={actions}
    className={media ? "workflow-full-preview workflow-media-dialog" : "workflow-document-dialog"}>
    <form id={formId} className={media ? "workflow-media-dialog-body" : "workflow-document-body"} onSubmit={event => {
      event.preventDefault();
      if (editing && changed && !disabled && !save.isPending) save.mutate();
    }}>
      {error && <p className="form-error workflow-document-error" role="alert">{error}</p>}
      <WorkflowProductPreview item={item} result={result} full editor={editor} />
      {editing && !editor?.fields.length && <p className="workflow-document-error">这份产物没有可编辑的制作文字。</p>}
    </form>
  </Modal>;
}
