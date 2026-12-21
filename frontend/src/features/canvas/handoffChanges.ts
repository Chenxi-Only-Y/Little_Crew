import type { NodeWorkflowResult } from "../../shared/api/client";

type Row = NodeWorkflowResult["nodes"][string] & { needsUpdate?: boolean };

export function sameShotInput(input: { shotHashes?: Record<string,string>; contentHash?: string }, board: Row) {
  if (board.status !== "ready" || board.needsUpdate) return false;
  const used = Object.entries(input.shotHashes ?? {});
  if (used.length && board.shotHashes) return used.every(([id, hash]) => board.shotHashes?.[id] === hash);
  return !!input.contentHash && board.contentHash === input.contentHash;
}

// Follow recorded inputs. A visible wire can be inactive (manual prompt, upload or pinned output).
export function handoffChanges(
  edges: ReadonlyArray<{ from: string; to: string }>,
  saved: Record<string, Row>, incoming: Record<string, Row>,
) {
  const changed = new Set<string>();
  const queue = new Set<string>();
  for (const [id, result] of Object.entries(incoming)) {
    if (result.needsUpdate) continue;
    const old = saved[id];
    const different = old?.contentHash && result.contentHash
      ? old.contentHash !== result.contentHash
      : JSON.stringify(old?.value) !== JSON.stringify(result.value);
    if (result.status === "ready" ? different : old?.status === "ready") queue.add(id);
  }
  const children = new Map<string, string[]>();
  for (const { from, to } of edges) {
    const trace = saved[to]?.handoff;
    const source = trace?.inputs.find(input => input.nodeId === from);
    if (source?.artifact === "shot.list" && incoming[from] && sameShotInput(source, incoming[from])) continue;
    if (trace && (trace.mode === "revision" || trace.mode === "upload" ||
        !trace.inputs.some(input => input.nodeId === from))) continue;
    if (!children.has(from)) children.set(from, []);
    children.get(from)!.push(to);
  }
  for (const id of queue) {
    for (const child of children.get(id) ?? []) {
      // A newly verified output with unchanged content stops propagation.
      if (incoming[child]?.status === "ready" && !incoming[child].needsUpdate) continue;
      changed.add(child);
      queue.add(child);
    }
  }
  return changed;
}
