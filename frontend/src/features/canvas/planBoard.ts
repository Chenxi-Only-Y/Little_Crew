import type { Plan, PlanNode } from "../../shared/api/client";
import type { Board, BoardEdge, BoardItem } from "../../shared/workspace";
import { roleItem, type CrewRole } from "../crew/roles";
import { artifactCard } from "./graphDraft";
import type { GroupCard } from "./workflowPresentation";

// The preview only reads the plan: items keep the card shapes the canvas already
// knows (crew cards from roleItem, product cards from artifactCard).
const planBoardId = (node: PlanNode) => node.id.startsWith(`${node.kind}:`) ? node.id : `${node.kind}:${node.id}`;

function fallbackRole(node: PlanNode): CrewRole {
  return { id: node.roleId || node.id, title: node.title, department: node.label || node.stage, summary: node.label || node.stage };
}

function planItem(node: PlanNode, id: string, roles: CrewRole[]): BoardItem {
  const shared = {
    id,
    title: node.title,
    label: node.label || node.stage,
    description: node.stage || undefined,
    requiredInputs: node.requiredInputs,
    optionalInputs: node.optionalInputs,
    toggle: node.toggle || undefined,
    skipped: node.status === "skipped",
  };
  if (node.kind === "crew") {
    const role = roles.find(entry => entry.id === (node.roleId || node.id)) || fallbackRole(node);
    return { ...roleItem(role, node.position), ...shared };
  }
  const type = node.artifactType || (node.kind === "source" ? "source.script" : node.kind === "channel" ? "plan.channel" : "plan.artifact");
  return { ...artifactCard(id, type, node.position), ...shared };
}

export function planBoard(plan: Plan, roles: CrewRole[] = []): Board {
  const ids = new Map(plan.nodes.map(node => [node.id, planBoardId(node)]));
  const items = plan.nodes.map(node => planItem(node, ids.get(node.id)!, roles));
  const edges: BoardEdge[] = plan.edges.flatMap(edge => {
    const from = ids.get(edge.from);
    const to = ids.get(edge.to);
    return from && to ? [{ from, to, label: edge.label, optional: edge.optional }] : [];
  });
  const sections = plan.sections.map(section => ({
    title: section.title,
    itemIds: section.itemIds.flatMap(id => ids.get(id) ? [ids.get(id)!] : []),
  }));
  return { id: `plan:${plan.hash || plan.episodeId}`, title: "计划预览", code: plan.episodeId, items, edges, sections };
}

// Plan cards are never auto-grouped: the preview shows exactly the nodes the
// backend planned, in the order it planned them.
export type PlanDisplay = {
  cards: Map<string, GroupCard>;
  nodeId: (id: string) => string;
  sections: Board["sections"];
  edges: Array<BoardEdge & { producedMembers?: string[] }>;
  replacedBy: Map<string, string>;
  inferredLinks: Map<string, string>;
  items: BoardItem[];
};

export function planDisplay(board: Board): PlanDisplay {
  return {
    cards: new Map(), nodeId: id => id, sections: board.sections, edges: board.edges,
    replacedBy: new Map(), inferredLinks: new Map(), items: board.items,
  };
}

// Run switches are derived from the plan itself, so re-previewing sends the
// options the user left on. Some backends keep them under `run.options`, others
// only on the node toggles; both are merged here.
export function planToggleState(plan: Plan) {
  const state: Record<string, boolean> = {};
  for (const [name, value] of Object.entries(plan.run?.options || {})) state[name] = !!value;
  for (const node of plan.nodes) {
    if (node.toggle && !(node.toggle in state)) state[node.toggle] = node.status !== "skipped";
  }
  return state;
}

export function togglePlanOption(plan: Plan, name: string, enabled: boolean): Plan {
  return {
    ...plan,
    nodes: plan.nodes.map(node => node.toggle === name ? { ...node, status: enabled ? "planned" as const : "skipped" as const } : node),
    ...(plan.options ? { options: { ...plan.options, [name]: enabled } } : {}),
    ...(plan.run ? { run: { ...plan.run, options: { ...(plan.run.options || {}), [name]: enabled } } } : {}),
  };
}
