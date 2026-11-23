import type { Media } from "./media/MediaPreview";

export type Position = { x: number; y: number };
export type ItemKind = "crew" | "scene" | "shot" | "film" | "data";
export type ItemStatus = "ready" | "active" | "waiting" | "review" | "failed";

export interface BoardItem {
  id: string;
  kind: ItemKind;
  title: string;
  label: string;
  status: ItemStatus;
  position: Position;
  media?: Media;
  description?: string;
  roleId?: string;
  executionChannel?: boolean;
  requiredInputs?: string[];
  optionalInputs?: string[];
  manyInputs?: string[];
  ownerId?: string;
  artifactType?: string;
  artifactStage?: "final";
  groupWith?: string;
  groupTitle?: string;
  document?: string;
  upload?: { id: string; name: string };
  versionBadge?: string;
  workflowPreview?: string;
  workflowFrame?: string;
  workflowShotNumber?: number;
  workflowAudio?: string;
  workflowCard?: { metric?: string; detail?: string; issue?: string };
  facts?: Array<{ name: string; value: string }>;
}

export type BoardEdge = { from: string; to: string; label?: string; editable?: boolean; mode?: "after-review"; derived?: boolean };

export interface Board {
  id: string;
  title: string;
  code: string;
  items: BoardItem[];
  edges: BoardEdge[];
  example?: boolean;
  nodeWorkflow?: boolean;
  sections?: Array<{ title: string; itemIds: string[] }>;
}

export const statusLabel: Record<ItemStatus, string> = {
  ready: "已就绪", active: "进行中", waiting: "待执行", review: "待审片", failed: "需处理",
};
