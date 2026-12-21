import type { VisualReview } from "./engineControls";

export type Region = [number, number, number, number];
export function validRegion(box: Region | null) {
  if (!box || box.length !== 4 || !box.every(n => Number.isInteger(n) && n >= 0 && n <= 1000)) return false;
  const w = box[2] - box[0], h = box[3] - box[1];
  return w >= 20 && h >= 20 && w * h <= 800000;
}
export function severityLabel(issue: VisualReview["findings"][number]) {
  return issue.severity ? ({ major: "明确缺陷", minor: "轻微偏差", uncertain: "待核实" })[issue.severity] + " · " : "";
}

type Item = {
  type?: string; videoGuidance?: import("../../shared/api/client").VideoGuidance[];
  status: string; needsUpdate?: boolean; value?: unknown;
  mediaRevision?: string; repairAttempt?: number; lastAttempt?: string;
};
export function qualityIssues(nodes: { id: string; title: string }[], results: Record<string, Item>, active?: Set<string>) {
  return nodes.flatMap(({ id, title }) => {
    const row = results[id];
    if (active?.has(id) || row?.needsUpdate || row?.status !== "ready") return [];
    const data = row.value as { visualReview?: VisualReview; consistencyReview?: VisualReview } | undefined;
    const firstReview = data?.visualReview;
    const assessment = firstReview?.priority?.assessment;
    if (firstReview && assessment?.evidenceCheck?.conflicts.length) {
      return [{id, title, verdict: "unverified" as const, source: firstReview.model,
        problem: assessment.evidenceCheck.conflicts.join(" · ")}];
    }
    const kept = assessment?.action === "keep" && (firstReview?.verdict === "revise" || !!assessment.advisories?.length);
    const reports = [kept ? undefined : firstReview, data?.consistencyReview];
    const review = reports.find(r => r?.verdict === "reject" || r?.verdict === "revise")
      ?? reports.find(r => r?.verdict === "unverified");
    if (!review) return [];
    const first = review.findings?.[0];
    return [{ id, title, verdict: review.verdict, source: review.model,
      problem: first ? [first.sample, first.problem].filter(Boolean).join(" · ") : review.error || "样本不足" }];
  });
}

export function repairPrompt(base: string | undefined, review: VisualReview, index?: number, mark = false, instruction?: string) {
  const item = index === undefined ? undefined : review.findings[index];
  if (index !== undefined && !item) throw new Error("抽检意见已变化，请重新选择");
  const suggestions = (item ? [item] : review.findings).map(f => f.sample + " · " + f.problem + (f.suggestion ? "，" + f.suggestion : ""));
  const scope = item && constraints[item.category ?? ""];
  const start = "【本镜抽检返工】", end = "【返工要求结束】";
  const pos = base?.lastIndexOf(start) ?? -1;
  const brief = mark && pos >= 0 && base?.endsWith(end) ? base.slice(0, pos).trimEnd() : base;
  if (instruction) return [brief, start, instruction, end].filter(Boolean).join("\n");
  return [brief, mark && start, scope || "保留其他画面设定，仅修正以下问题", ...suggestions, mark && end].filter(Boolean).join("\n");
}

export const categories: Record<string, string> = {
  identity: "五官", costume: "服饰", scene: "场景", prop: "道具", action: "动作",
  stability: "画面稳定", story: "剧情", continuity: "连贯性", other: "其他",
};


export type FindingRef = { report: "visualReview" | "consistencyReview"; index: number | number[] };
export type VisualRepair = { report: FindingRef["report"]; index: number | "all"; nodeId: string; revision: string };

export function repairChoices(nodeId: string, row: Item, edit: import("./engineControls").NodeEdit = {}) {
  const revision = row.mediaRevision;
  if (row.status !== "ready" || row.needsUpdate || row.lastAttempt || !revision || !/^[a-f0-9]{64}$/.test(revision)
      || (row.repairAttempt ?? 0) >= 2 || edit.adoptReference || edit.mediaRevision || edit.seriesRevision != null) return [];
  const reports = row.value as Partial<Record<FindingRef["report"], VisualReview>> | undefined;
  return (["visualReview", "consistencyReview"] as const).flatMap(report => {
    const review = reports?.[report];
    if (!review?.model || !["reject", "revise"].includes(review.verdict)) return [];
    if (review.contract && review.priority?.assessment?.action !== "repair") return [];
    return (review.findings ?? []).flatMap((item, index) => item.sample && item.severity !== "uncertain" &&
        (!(row.type === "shot.video" || review.motionPolicy) || (report === "visualReview" && !row.repairAttempt &&
          row.videoGuidance?.some(hint => hint.index === index && hint.route === "retake"))) &&
        (!review.contract || review.priority?.assessment?.matched.includes(index)) ? [{
      pointer: { nodeId, revision, report, index }, source: review.model,
      sample: item.sample, problem: item.problem, category: severityLabel(item) + (categories[item.category ?? ""] || "其他"),
    }] : []);
  });
}

export type RepairCheck = {
  report: FindingRef["report"]; index: number | number[] | "all"; count?: number;
  model?: string;
  category: string; sample: string; status: "same_category" | "needs_review" | "unverified" | "sample_pass";
};
export function repairLabel(check: RepairCheck) {
  const result = {
    sample_pass: "本次抽检通过",
    same_category: "仍有同类问题",
    needs_review: "仍有问题待核对",
    unverified: "缺少可比的抽检结果",
  }[check.status];
  if (check.index === "all" || Array.isArray(check.index)) return [check.count + " 条意见", result].join(" · ");
  return [categories[check.category] || "其他", check.sample, result].join(" · ");
}

const constraints: Record<string, string> = {
  identity: "对照人物身份修正五官，保留当前发型、服装、动作与场景。",
  costume: "按本镜换装要求修正服饰，保留人物五官、体型、动作与场景。",
  scene: "对照绑定地点修正空间和固定陈设，保留本镜时段、天气、机位与人物。",
  action: "只调整人物动作与时序，保留身份、造型、场景和机位。",
  prop: "修正道具外观或持物关系，保留人物、场景和其他道具。",
};

export const settingNames: Record<string, string> = {
  width: "宽", height: "高", steps: "步数", seed: "种子", negativePrompt: "负面提示词",
  videoResolution: "分辨率", audioPolicy: "声音",
};

// Never copy a model, credentials, source material, upstream bindings or a review decision.
export function settingsFor(settings: import("./engineControls").NodeEdit = {}, type: string, allowAudio = false) {
  const values: import("./engineControls").NodeEdit = {};
  if (type === "shot.video") {
    if (settings.videoResolution) values.videoResolution = settings.videoResolution;
    if (allowAudio && (settings.audioPolicy === "auto" || settings.audioPolicy === "silent")) values.audioPolicy = settings.audioPolicy;
  } else if (type !== "cover.image") {
    for (const key of ["width", "height", "steps", "seed"] as const)
      if (Number.isInteger(settings[key])) values[key] = settings[key];
    if (typeof settings.negativePrompt === "string") values.negativePrompt = settings.negativePrompt;
  }
  return values;
}

export function fraction(a: number, b: number) {
  return b ? a + " / " + b : "—";
}

// A queue only pins evidence. It never contains a prompt, a model override or approval.
export type RepairTicket = { nodeId: string; title: string; revision: string; attempt: number; count: number };
export function frameRepairQueue(nodes: { id: string; title: string; artifact: string }[], results: Record<string, Item>,
  edits: Record<string, import("./engineControls").NodeEdit>, active?: Set<string>): RepairTicket[] {
  return nodes.flatMap(({ id, title, artifact }) => {
    const row = results[id];
    const edit = edits[id];
    if (artifact !== "shot.image" || !row || active?.has(id) || !edit?.vision) return [];
    const report = (row.value as { visualReview?: VisualReview } | undefined)?.visualReview;
    if (!report?.model || !["revise", "reject"].includes(report.verdict) || report.samplingIssues?.length ||
        edit?.visionModel && edit.visionModel !== report.model || !Array.isArray(report.samples) ||
        !Array.isArray(report.findings) || !report.findings.length || report.findings.length > 8 ||
        report.findings.some(f => !f?.sample || !report.samples?.includes(f.sample) || typeof f.problem !== "string" || !f.problem.trim())) return [];
    if (report.contract && report.priority?.assessment?.matched.length !== report.findings.length) return [];
    if (report.findings.some(f => f.severity === "uncertain") ||
        report.findings.every(f => f.severity === "minor")) return [];
    const choice = repairChoices(id, row, edit).find(c => c.pointer.report === "visualReview");
    return choice ? [{ nodeId: id, title, revision: choice.pointer.revision, attempt: row.repairAttempt ?? 0,
      count: report.findings.length }] : [];
  });
}

export type RepairOutcome = { state: string; steps: { id: string; repairRevision?: string;
  repairAttempt?: number; repairCheck?: RepairCheck }[] };

export function repairOutcome(ticket: RepairTicket, task: RepairOutcome) {
  if (["running", "pending", "pause-requested", "paused", "stop-requested"].includes(task.state)) return "wait";
  const step = task.steps[0];
  if (task.steps.length !== 1 || step?.id !== ticket.nodeId || !step.repairRevision ||
      step.repairRevision === ticket.revision || step.repairAttempt !== ticket.attempt + 1 ||
      step.repairCheck?.index !== "all" || step.repairCheck.report !== "visualReview" ||
      step.repairCheck.count !== ticket.count) return "stop";
  if (task.state === "verified" && step.repairCheck.status === "sample_pass") return "pass";
  if (task.state === "unverified" && ["same_category", "needs_review"].includes(step.repairCheck.status))
    return step.repairAttempt < 2 ? "retry" : "manual";
  return "stop";
}
