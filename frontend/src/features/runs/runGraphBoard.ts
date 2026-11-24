import type { RunGraph } from "../../shared/api/client";
import type { Board, BoardItem } from "../../shared/workspace";

export type ReworkTarget = { title: string; artifacts: string[]; roles: string[]; shotLevel: boolean };

function layers(graph: RunGraph) {
  const known = new Set(graph.nodes.map(node => node.id));
  const edges = graph.edges.filter(edge => known.has(edge.from) && known.has(edge.to));
  const level = new Map(graph.nodes.map(node => [node.id, 0]));
  // Longest-path layering keeps producers left of their consumers; the pass
  // bound guards against cycles, which a running graph may briefly contain.
  for (let pass = 0; pass < graph.nodes.length; pass++) {
    let changed = false;
    for (const edge of edges) {
      const next = (level.get(edge.from) ?? 0) + 1;
      if (next > (level.get(edge.to) ?? 0) && next < graph.nodes.length) {
        level.set(edge.to, next);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return { edges, level };
}

// Map the live run graph onto the workspace card shapes: done reads as ready,
// pending/skipped stay waiting, and every edge is prefixed to match the ids.
export function runGraphBoard(graph: RunGraph, base: Pick<Board, "id" | "title" | "code">): Board {
  const { edges, level } = layers(graph);
  const rows = new Map<number, number>();
  const items: BoardItem[] = graph.nodes.map(node => {
    const depth = level.get(node.id) ?? 0;
    const row = rows.get(depth) ?? 0;
    rows.set(depth, row + 1);
    return {
      id: `crew:${node.id}`, kind: "crew", roleId: node.id, title: node.title,
      label: node.department || node.stage || (node.type === "channel" ? "通道" : "职位"),
      status: node.status === "done" ? "ready" : "waiting",
      position: { x: 40 + depth * 230, y: 32 + row * 96 },
      description: node.evidence?.length ? `关联证据 ${node.evidence.length} 项` : undefined,
    };
  });
  return {
    ...base, items,
    edges: edges.map(edge => ({ from: `crew:${edge.from}`, to: `crew:${edge.to}`, label: edge.artifact })),
  };
}

// 人工打回（2026-11-24）：从运行图节点反查打回目标。
// 产物优先取卡片自己的 artifactType，其次取图节点的 produces[0]；
// channel 节点没有职位，只打回产物。
// 镜头级：卡片声明 shot.image/shot.video，或卡片没有 artifactType、按职位打回时也算。
export function reworkTargetFor(item: BoardItem, nodes: RunGraph["nodes"] = []): ReworkTarget {
  const nodeId = item.id.startsWith("crew:") ? item.id.slice("crew:".length) : item.id;
  const graphNode = nodes.find(node => node.id === nodeId) ||
    nodes.find(node => !!node.agent && node.agent === item.roleId);
  const artifact = item.artifactType || graphNode?.produces?.[0];
  const role = graphNode?.type === "channel" ? "" : graphNode?.agent || item.roleId || "";
  const shotLevel = item.artifactType ? item.artifactType === "shot.image" || item.artifactType === "shot.video" : true;
  return { title: item.title, artifacts: artifact ? [artifact] : [],
    roles: role && !role.startsWith("code:") ? [role] : [], shotLevel };
}
