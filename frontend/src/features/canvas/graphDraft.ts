import { canvasLayoutKey } from "../../shared/workspaceStorage";
import type { Viewport } from "@xyflow/react";
import type { Media } from "../../shared/media/MediaPreview";
import type { Position } from "../../shared/workspace";
import type { NodeWorkflowResult, PrevisEdit, PrevisLayout, PrevisMedia } from "../../shared/api/client";

type StoredCanvas = {
  configs?: Record<string, { previs?: PrevisSession; versions?: Array<{ media: Media }> }>;
  workflowRun?: { result: NodeWorkflowResult };
};

export type PrevisSession = {
  basis: string;
  layouts: PrevisLayout[];
  selected?: string;
  edits: Record<string, PrevisEdit>;
  previews: Record<string, { revision: string; media: PrevisMedia }>;
};
type CanvasLayout = { positions: Record<string, Position>; viewport?: Viewport; linksHidden?: boolean };
export { canvasLayoutKey };

export function readCanvasLayout(boardId: string): CanvasLayout {
  try {
    const saved = JSON.parse(localStorage.getItem(canvasLayoutKey(boardId)) || "{}") as Partial<CanvasLayout>;
    return { positions: saved.positions || {}, viewport: saved.viewport, linksHidden: saved.linksHidden };
  } catch {
    return { positions: {} };
  }
}

// Older project assets are read once by the series library migration.
export function readCanvasDrafts(): Record<string, StoredCanvas> {
  try { return JSON.parse(localStorage.getItem("lc-workspace-drafts:2") || "{}") || {}; }
  catch { return {}; }
}
