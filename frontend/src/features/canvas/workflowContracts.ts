import contracts from "../../../../src/little_crew/runtime/workflow_contracts.json";
import type { BoardItem } from "../../shared/workspace";

type Ports = { required: string[]; optional: string[]; many?: string[]; any?: string[] };
type WorkflowContract = Ports & {
  outputs: string[];
  legacyOutputs?: string[];
  legacyRole?: boolean;
  title?: string;
  department?: string;
  summary?: string;
  scene?: boolean;
  model?: boolean;
  variants?: Record<string, Partial<Ports>>;
};

export const workflowContracts: Record<string, WorkflowContract> = contracts;

export const firstFrameDesigner = "first_frame_designer";
export const scriptPlanner = "script_planner";
export const storyboardArtist = "storyboard_artist";
export const workflowShotList = (items: BoardItem[]) => items.find(item => item.artifactType === "shot.list");

export function workflowPorts(roleId: string | undefined, output: string | undefined) {
  const spec = roleId && workflowContracts[roleId];
  return spec ? { ...spec, ...(output && spec.variants?.[output] || {}) } : undefined;
}

export function acceptsWorkflowInput(roleId: string | undefined, output: string | undefined, input: string) {
  const ports = workflowPorts(roleId, output);
  return !!ports && (ports.required.includes(input) || ports.optional.includes(input));
}

export function workflowOutputForInput(roleId: string, input?: string) {
  const outputs = workflowContracts[roleId]?.outputs ?? [];
  return input ? outputs.find(output => acceptsWorkflowInput(roleId, output, input)) : outputs[0];
}

export function hasWorkflowConsumer(type: string | undefined) {
  return !!type && Object.entries(workflowContracts).some(([id, spec]) =>
    !spec.legacyRole && spec.outputs.some(output => acceptsWorkflowInput(id, output, type)));
}
