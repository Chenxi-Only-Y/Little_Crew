import { useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type {
  ComparePlanResponse, CompareRequest, ParamField, ParamValues, ParamsSchema,
} from "../../shared/api/client";
import { startCompare, startComparePlan } from "../../shared/api/client";
import { Button, Modal, WrappingInput } from "../../shared/ui/primitives";
import type { CrewRole } from "../crew/roles";
import {
  compareArtifactLabel, compareRoleLabel, compareSkipLabel, formatParamValue, planDiffSummary, projectParamLabel,
} from "./compareFormat";

// B 版最少能改的几项：画风、镜头数、配音、字幕（外加时长/封面）。
const editableKeys = ["styleHint", "shotsTarget", "targetSeconds", "voice", "subtitles", "cover"];

type CompareDialogProps = {
  open: boolean;
  onClose: () => void;
  script: string;
  episodeId: string;
  schema?: ParamsSchema;
  baseParams: ParamValues;
  roles: CrewRole[];
  onStarted: (groupId: string) => void;
};

export function CompareDialog({ open, onClose, script, episodeId, schema, baseParams, roles, onStarted }: CompareDialogProps) {
  const [bParams, setBParams] = useState<ParamValues>({});
  const [planResult, setPlanResult] = useState<ComparePlanResponse>();
  const planMutation = useMutation({ mutationFn: (body: CompareRequest) => startComparePlan(body), onSuccess: setPlanResult });
  const runMutation = useMutation({
    mutationFn: (body: CompareRequest) => startCompare(body),
    onSuccess: result => onStarted(result.groupId),
  });

  useEffect(() => {
    if (!open) return;
    setBParams({ ...baseParams });
    setPlanResult(undefined);
    planMutation.reset();
    runMutation.reset();
    // 打开时（或 schema 刚加载、A 参数刚补齐时）用 A 初始化 B；打开期间用户改 B 不会触发。
  }, [open, baseParams]);

  const fields = schema?.groups.project?.fields || {};
  const presets = schema?.presets || {};
  const request = (): CompareRequest => ({ script, episodeId, paramsA: baseParams, paramsB: bParams });
  const comparePlans = () => {
    if (!script.trim() || !episodeId.trim()) return;
    planMutation.mutate({ ...request(), planOnly: true });
  };
  const runBoth = () => {
    if (!script.trim() || !episodeId.trim()) return;
    runMutation.mutate(request());
  };
  const setBValue = (key: string, value: unknown) => setBParams(previous => ({ ...previous, [key]: value }));
  const control = (key: string, field: ParamField) => {
    const value = bParams[key];
    if (field.control === "switch") return (
      <input type="checkbox" checked={Boolean(value)} onChange={event => setBValue(key, event.target.checked)} />
    );
    if (field.control === "number") return (
      <input type="number" min={field.min} max={field.max} step={field.step}
        value={value === undefined || value === null ? "" : String(value)}
        onChange={event => setBValue(key, event.target.value === "" ? field.default : event.target.valueAsNumber)} />
    );
    return <WrappingInput value={value === undefined || value === null ? "" : String(value)}
      placeholder={field.help || ""} onValueChange={text => setBValue(key, text)} />;
  };
  const error = planMutation.error || runMutation.error;
  const diff = planResult?.planDiff;

  return <Modal open={open} onOpenChange={next => { if (!next) onClose(); }} className="dialog-content--wide"
    title="A/B 对比" description="同一份剧本、两套参数：先比计划（不运行），也可以直接并排跑两版，之后在对比页选一版交付。">
    <div className="run-form">
      <section className="compare-setup" aria-label="A/B 参数">
        <div className="compare-setup-side">
          <div className="compare-setup-head"><strong>A · 当前项目参数</strong><span>只读</span></div>
          <dl className="compare-setup-summary">
            {editableKeys.filter(key => fields[key]).map(key => <div key={key}>
              <dt>{projectParamLabel(key, schema)}</dt>
              <dd>{formatParamValue(baseParams[key])}</dd>
            </div>)}
          </dl>
        </div>
        <div className="compare-setup-side">
          <div className="compare-setup-head"><strong>B · 可调整</strong>
            <span>复制 A 后修改</span>
          </div>
          {Object.keys(presets).length > 0 && <div className="param-presets" aria-label="B 参数预设">
            <span>预设：</span>
            {Object.entries(presets).map(([key, preset]) => (
              <Button key={key} type="button" variant="ghost"
                onClick={() => setBParams({ ...baseParams, ...preset.params })}>{preset.title}</Button>
            ))}
            <Button type="button" variant="ghost" onClick={() => setBParams({ ...baseParams })}>重置为 A</Button>
          </div>}
          <div className="param-grid">
            {editableKeys.filter(key => fields[key]).map(key => {
              const field = fields[key];
              return <label key={key} title={field.help || ""}>{field.label}{control(key, field)}</label>;
            })}
          </div>
        </div>
      </section>

      {error && <p className="form-error" role="alert">{error.message}</p>}

      {planResult && diff && <section className="compare-plan-result" aria-label="计划差异">
        <p className={"compare-plan-headline" + (diff.identical ? " is-identical" : "")}>{planDiffSummary(diff)}</p>
        {!diff.identical && <ul className="compare-diff-list">
          <li>节点：A {diff.nodes.a} → B {diff.nodes.b}（{diff.nodes.delta >= 0 ? "+" : ""}{diff.nodes.delta}）</li>
          <li>连线：A {diff.edges.a} → B {diff.edges.b}（{diff.edges.delta >= 0 ? "+" : ""}{diff.edges.delta}）</li>
          <li>职位：A {diff.a.roles} → B {diff.b.roles}</li>
          {Object.entries(diff.params).map(([key, values]) => <li key={key}>
            参数 {projectParamLabel(key, schema)}：{formatParamValue(values.a)} → {formatParamValue(values.b)}
          </li>)}
          {diff.artifacts.onlyA.length > 0 && <li>A 独有产物：{diff.artifacts.onlyA.map(key => compareArtifactLabel(key, roles)).join("、")}</li>}
          {diff.artifacts.onlyB.length > 0 && <li>B 独有产物：{diff.artifacts.onlyB.map(key => compareArtifactLabel(key, roles)).join("、")}</li>}
          {diff.roles.onlyA.length > 0 && <li>A 独有职位：{diff.roles.onlyA.map(id => compareRoleLabel(id, roles)).join("、")}</li>}
          {diff.roles.onlyB.length > 0 && <li>B 独有职位：{diff.roles.onlyB.map(id => compareRoleLabel(id, roles)).join("、")}</li>}
          {diff.skipped.onlyA.length > 0 && <li>A 多跳过：{diff.skipped.onlyA.map(name => compareSkipLabel(name, planResult.plans.a.toggles)).join("、")}</li>}
          {diff.skipped.onlyB.length > 0 && <li>B 多跳过：{diff.skipped.onlyB.map(name => compareSkipLabel(name, planResult.plans.b.toggles)).join("、")}</li>}
        </ul>}
      </section>}

      <div className="form-actions">
        <Button type="button" onClick={onClose}>关闭</Button>
        <Button type="button" onClick={comparePlans} disabled={planMutation.isPending || runMutation.isPending}>
          {planMutation.isPending ? "对比中…" : "对比计划"}
        </Button>
        <Button variant="primary" type="button" onClick={runBoth} disabled={planMutation.isPending || runMutation.isPending}>
          {runMutation.isPending ? "正在发起…" : "同时运行 A/B"}
        </Button>
      </div>
    </div>
  </Modal>;
}
