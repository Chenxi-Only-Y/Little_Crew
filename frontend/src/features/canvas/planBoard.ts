import type { Board, BoardEdge, BoardItem } from "../../shared/workspace";
import type { GroupCard } from "./workflowPresentation";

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
