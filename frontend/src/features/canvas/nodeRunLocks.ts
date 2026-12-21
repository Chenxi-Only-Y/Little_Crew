export type NodeScope = { target: string; reads: string[]; writes: string[] };
type Execution = { onlyTargets?: string[]; target?: string; downstream?: boolean; reuseInputs?: boolean; repairFrameNodeId?: string };

// A running branch owns its submitted inputs even when the user edits a connection later.
// Incoming requests use today's effective edges. Two readers of the same input can coexist.
export function nodeRunLocks(
  edges: { from: string; to: string }[],
  sources: Set<string>,
  runs: Record<string, string>,
  scopes: Record<string, NodeScope>,
  submitting: Execution[],
) {
  const parents = new Map<string, string[]>();
  for (const edge of edges) {
    const group = parents.get(edge.to) ?? [];
    group.push(edge.from);
    parents.set(edge.to, group);
  }
  function describe({ target, onlyTargets, reuseInputs, downstream, repairFrameNodeId }: Execution): NodeScope | undefined {
    if (repairFrameNodeId || (!onlyTargets && downstream)) return;
    const visited = new Set(onlyTargets ?? (target ? [target] : []));
    if (!visited.size) return;
    const writes = [...visited], reads: string[] = [];
    for (const id of visited) {
      for (const parent of parents.get(id) ?? []) {
        if (visited.has(parent)) continue;
        visited.add(parent);
        (reuseInputs || sources.has(parent) ? reads : writes).push(parent);
      }
    }
    return { target: writes[0], reads, writes };
  }
  const writes = new Set<string>(), reads = new Set<string>();
  let exclusive = false;
  function reserve(scope?: NodeScope) {
    if (!scope) { exclusive = true; return; }
    for (const id of scope.writes) writes.add(id);
    for (const id of scope.reads) reads.add(id);
  }
  for (const [target, runId] of Object.entries(runs)) {
    // Older saved nodeRuns only contained single-node, reuse-only jobs.
    reserve(scopes[runId] ?? describe({ target, reuseInputs: true }));
  }
  for (const scope of submitting) reserve(describe(scope));
  function blocked(request: Execution) {
    if (exclusive) return true;
    if (!writes.size) return false;
    const next = describe(request);
    return !next || next.writes.some(id => writes.has(id) || reads.has(id)) || next.reads.some(id => writes.has(id));
  }
  return { writes, blocked, reserved: (id: string) => writes.has(id) || reads.has(id) };
}
