import type { CompareSide, ParamValues, ParamsSchema, PlanDiff } from "../../shared/api/client";
import { dependencyLabel } from "../crew/dependencies";
import { roles as fallbackRoles } from "../crew/roles";

// A/B 对比（2026-11-24）：两边共享的文案/格式化函数，让弹窗与对比页不各写一套。

export const compareStateLabels: Record<string, string> = {
  pending: "排队中", running: "运行中", succeeded: "已完成", failed: "失败",
  cancelled: "已取消", unknown: "待核对",
};

export function compareStateLabel(state?: string) {
  return state ? compareStateLabels[state] || state : "待核对";
}

export function formatParamValue(value: unknown) {
  if (value === null || value === undefined) return "默认";
  if (typeof value === "boolean") return value ? "开" : "关";
  if (value === "") return "（空）";
  return String(value);
}

export function projectParamLabel(key: string, schema?: ParamsSchema) {
  return schema?.groups.project?.fields?.[key]?.label || key;
}

export function compareRoleLabel(id: string, roleList: Array<{ id: string; title: string }> = fallbackRoles) {
  return roleList.find(role => role.id === id)?.title || id;
}

// 计划差异里的产物是 `role:artifact` 键；channel 节点的键是 `channel:<artifact>`。
export function compareArtifactLabel(key: string, roleList: Array<{ id: string; title: string }> = fallbackRoles) {
  const at = key.indexOf(":");
  const role = at >= 0 ? key.slice(0, at) : "";
  const artifact = at >= 0 ? key.slice(at + 1) : key;
  const label = dependencyLabel(artifact);
  if (!role || role === "channel" || role === "source" || role === "artifact") return label;
  return compareRoleLabel(role, roleList) + " · " + label;
}

const optionTitles: Record<string, string> = {
  cover: "封面", visionReview: "视觉抽检", voice: "配音", lipsync: "口型",
  charSheets: "角色设定板", sceneConcepts: "逐场概念图",
  script: "剧本", asset: "资产", storyboard: "分镜", render: "渲染", assemble: "合成与交付",
};

export function compareSkipLabel(name: string, toggles?: Record<string, string>) {
  return toggles?.[name] || optionTitles[name] || name;
}

export function planDiffSummary(diff: PlanDiff) {
  if (diff.identical) return "两份计划一致";
  const bits: string[] = [];
  if (diff.nodes.delta) bits.push(`节点 ${diff.nodes.a} → ${diff.nodes.b}`);
  else if (diff.nodes.a !== diff.nodes.b) bits.push(`节点 ${diff.nodes.a} / ${diff.nodes.b}`);
  if (diff.artifacts.onlyA.length || diff.artifacts.onlyB.length) {
    bits.push(`产物 A 独有 ${diff.artifacts.onlyA.length} · B 独有 ${diff.artifacts.onlyB.length}`);
  }
  if (diff.roles.onlyA.length || diff.roles.onlyB.length) {
    bits.push(`职位 A 独有 ${diff.roles.onlyA.length} · B 独有 ${diff.roles.onlyB.length}`);
  }
  if (diff.skipped.onlyA.length || diff.skipped.onlyB.length) bits.push("跳过阶段不同");
  const params = Object.keys(diff.params).length;
  if (params) bits.push(`参数 ${params} 项不同`);
  return "计划差异：" + (bits.join(" · ") || "结构或参数不同");
}

export function compareMetricRows(side?: CompareSide) {
  const result = side?.result;
  if (!result) return [] as Array<{ label: string; value: string }>;
  const rows: Array<{ label: string; value: string }> = [];
  if (typeof result.coverage === "number") {
    rows.push({ label: "覆盖率", value: result.coverage <= 1 ? Math.round(result.coverage * 100) + "%" : String(result.coverage) });
  }
  if (typeof result.totalSeconds === "number") rows.push({ label: "片长", value: Math.round(result.totalSeconds) + "s" });
  if (typeof result.wallSeconds === "number") rows.push({ label: "耗时", value: Math.round(result.wallSeconds) + "s" });
  if (typeof result.rendered === "number") rows.push({ label: "渲染", value: String(result.rendered) });
  if (typeof result.plannedShots === "number") rows.push({ label: "计划镜头", value: String(result.plannedShots) });
  if (typeof result.cacheHits === "number") rows.push({ label: "缓存命中", value: String(result.cacheHits) });
  return rows;
}

// 两列参数摘要：展示非高级字段 + 任何有差异的字段（差异行由调用方高亮）。
export function compareParamRows(
  params: { a: ParamValues; b: ParamValues }, schema?: ParamsSchema,
): Array<{ key: string; label: string; a: unknown; b: unknown; diff: boolean }> {
  const fields = schema?.groups.project?.fields || {};
  const keys = [...new Set([...Object.keys(params.a || {}), ...Object.keys(params.b || {})])];
  return keys
    .filter(key => params.a?.[key] !== params.b?.[key] || !fields[key]?.advanced)
    .map(key => ({ key, label: projectParamLabel(key, schema), a: params.a?.[key], b: params.b?.[key],
      diff: params.a?.[key] !== params.b?.[key] }));
}
