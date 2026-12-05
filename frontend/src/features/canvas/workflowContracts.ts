// 前后端共用的唯一契约：仓库根 `contracts/workflow_contracts.json`。
//
// 为什么不在 `src/little_crew/runtime/` 里：那是后端包内部，前端用
// `../../../../src/...` 伸手进去会把"前后端分离"变成一句口号。
// 放在根 `contracts/` 后，两端读**同一份文件**（后端运行期、前端构建期），
// 既没有副本漂移，也让边界能被 `tests/test_architecture.py` 的守卫检查。
import contracts from "../../../../contracts/workflow_contracts.json";
import type { BoardItem } from "../../shared/workspace";

type Ports = { required: string[]; optional: string[]; many?: string[]; any?: string[] };
type WorkflowContract = Ports & {
  outputs: string[];
  title?: string;
  department?: string;
  summary?: string;
  scene?: boolean;
  model?: boolean;
  variants?: Record<string, Partial<Ports> & { model?: boolean }>;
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
    spec.outputs.some(output => acceptsWorkflowInput(id, output, type)));
}

export type WorkflowConsumer = { roleId: string; title: string; required: boolean };

/** 谁消费这个产物：required=true 必选，false 可选（可选 = 不连也能跑）。 */
export function workflowConsumers(type: string | undefined): WorkflowConsumer[] {
  if (!type) return [];
  const out: WorkflowConsumer[] = [];
  for (const [roleId, spec] of Object.entries(workflowContracts)) {
    let required = false;
    let optional = false;
    for (const ports of [spec, ...Object.values(spec.variants || {})]) {
      if (ports?.required?.includes(type)) required = true;
      if (ports?.optional?.includes(type)) optional = true;
    }
    if (required || optional) {
      out.push({ roleId, title: spec.title || roleId, required });
    }
  }
  return out;
}
