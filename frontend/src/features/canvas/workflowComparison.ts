type Snapshot = {
  workflow?: string;
  parameters?: Record<string, string | number>;
};

export function workflowChanges(before?: Snapshot, after?: Snapshot) {
  if (!before?.workflow || !after?.workflow) return [];
  const previous = before.parameters ?? {};
  const next = after.parameters ?? {};
  const changes: { field: string; old: string; next: string }[] = [];
  if (before.workflow !== after.workflow) {
    changes.push({ field: "工作流", old: before.workflow.slice(-8), next: after.workflow.slice(-8) });
  }
  for (const key of new Set([...Object.keys(previous), ...Object.keys(next)])) {
    const from = String(previous[key] ?? "—");
    const to = String(next[key] ?? (key === "width" || key === "height" ? "随底图" : "—"));
    if (from !== to) changes.push({ field: key, old: from, next: to });
  }
  return changes;
}
