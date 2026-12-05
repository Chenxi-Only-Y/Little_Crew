import { BaseEdge, EdgeLabelRenderer, getBezierPath, type ConnectionLineComponentProps, type Edge, type EdgeProps } from "@xyflow/react";
import { Plus, Trash2 } from "lucide-react";
import { useId } from "react";
import { Button } from "../../shared/ui/primitives";
import type { BoardEdge } from "../../shared/workspace";

export type WorkflowEdge = Edge<{
  link: BoardEdge;
  spread: number;
  flowing?: boolean;
  insert?: (x: number, y: number) => void;
  remove?: () => void;
}, "workflow">;

export function WorkflowCurve({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition,
  markerEnd, style, interactionWidth, selected, data }: EdgeProps<WorkflowEdge>) {
  const glowId = useId();
  const flowDuration = "1.6s";
  let [path, x, y] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, curvature: .2 });
  // Separate parallel handoffs briefly so they can still be edited individually.
  const spread = data?.spread ?? 0;
  if (spread) {
    const distance = targetX - sourceX;
    const bend = distance >= 0 ? distance / 2 : 5 * Math.sqrt(-distance);
    path = `M${sourceX},${sourceY} C${sourceX + bend},${sourceY + spread} ${targetX - bend},${targetY + spread} ${targetX},${targetY}`;
    y += spread * .75;
  }
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} style={style} interactionWidth={interactionWidth} />
    {data?.flowing && <g className="workflow-edge-flow" aria-hidden="true">
      <defs>
        <radialGradient id={glowId}>
          <stop offset="0%" stopColor="#f3fffd" />
          <stop offset="38%" stopColor="#dafff7" stopOpacity={.88} />
          <stop offset="72%" stopColor="#b2fae9" stopOpacity={.35} />
          <stop offset="100%" stopColor="#b2fae9" stopOpacity={0} />
        </radialGradient>
      </defs>
      <ellipse rx={25} ry={5} fill={`url(#${glowId})`} opacity={0}>
        <animateMotion path={path} rotate="auto" dur={flowDuration} repeatCount="indefinite" />
        <animate attributeName="opacity" values="0;1;1;0" keyTimes="0;0.13;0.87;1"
          dur={flowDuration} repeatCount="indefinite" />
      </ellipse>
    </g>}
    {selected && (data?.insert || data?.remove) && <EdgeLabelRenderer>
      <div className="curve-actions nodrag nopan" style={{ left: x, top: y }}>
      {data.insert && <Button type="button" className="curve-insert"
        aria-label="在线上插入职业" title="在线上插入职业" onClick={event => {
          event.stopPropagation();
          const rect = event.currentTarget.getBoundingClientRect();
          data.insert?.(rect.right, rect.top + rect.height / 2);
        }}><Plus size={14} /></Button>}
      {data.remove && <Button type="button" variant="ghost" className="curve-remove" aria-label="删除连线"
        title="删除连线" onClick={event => { event.stopPropagation(); data.remove?.(); }}><Trash2 size={13} /></Button>}
      </div>
    </EdgeLabelRenderer>}
  </>;
}

export function ConnectionPreview({ fromX, fromY, toX, toY, fromPosition, toPosition, connectionStatus }: ConnectionLineComponentProps) {
  const [path] = getBezierPath({ sourceX: fromX, sourceY: fromY, targetX: toX, targetY: toY,
    sourcePosition: fromPosition, targetPosition: toPosition, curvature: .2 });
  return <g className={"curve-preview" + (connectionStatus === "invalid" ? " curve-preview--invalid" : "")}>
    <path d={path} />
    <circle cx={fromX} cy={fromY} r={3} />
    <circle cx={toX} cy={toY} r={5} />
  </g>;
}
