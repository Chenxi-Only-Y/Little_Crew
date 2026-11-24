import type { FitViewOptions } from "@xyflow/react";
import { useMemo } from "react";
import type { Plan } from "../../shared/api/client";
import { ProductionCanvas } from "./ProductionCanvas";
import { planBoard, planDisplay } from "./planBoard";

const noop = () => {};
const fitPadding = (): FitViewOptions["padding"] => ({ x: "16px", top: "16px", bottom: "16px" });

export function PlanPreview({ plan, onToggle }: { plan: Plan; onToggle: (toggle: string) => void }) {
  const board = useMemo(() => planBoard(plan), [plan]);
  const display = useMemo(() => planDisplay(board), [board]);
  return <div className="plan-preview-canvas">
    <ProductionCanvas board={board} display={display} selected={null} onSelect={noop} roles={[]} onAddRole={noop}
      onImport={noop} getFitPadding={fitPadding} onCreateProduct={() => undefined} onUploadProduct={noop}
      onInsertRole={noop} onDeleteCards={noop} connectionError={() => "计划预览为只读画布"}
      onConnectCards={noop} onRemoveLinks={noop} readOnly onTogglePlan={onToggle} />
  </div>;
}
