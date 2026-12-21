import type { NodeWorkflowResult } from "../../shared/api/client";

type Data = Record<string, unknown>;
type Metric = { value: number | string; label: string };
type ArtifactRow = { title: string; detail?: string; tags?: string[]; seconds?: number; tone?: "warn" | "good";
  positions?: Array<{ name: string; x: number; y: number }> };

export type WorkflowArtifactView = {
  metrics: Metric[];
  rows: ArtifactRow[];
  note?: string;
};

export const editableTextProducts = new Set([
  "script.draft", "script.final", "script.planning", "episode.plan", "production.schedule",
  "art.bible", "scene.library", "character.sheet", "shot.list", "lighting.plan", "post.plan",
]);

const record = (value: unknown): Data =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Data : {};
const rows = (value: unknown) => Array.isArray(value) ? value.map(record) : [];
const text = (value: unknown) => typeof value === "string" ? value.trim() : "";
const amount = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? value : undefined;
const words = (...values: unknown[]) => values.flatMap(value =>
  Array.isArray(value) ? value.map(text).filter(Boolean) : text(value) ? [text(value)] : []);
const metric = (value: number | string | undefined, label: string): Metric[] => value === undefined ? [] : [{ value, label }];
const title = (fallback: string, ...values: unknown[]) => words(...values)[0] || fallback;
const time = (value: unknown) => {
  const seconds = amount(value);
  return seconds === undefined ? undefined : Math.round(seconds * 100) / 100;
};
const lens: Record<string, string> = {
  full: "全景", medium: "中景", medium_close: "中近景", close: "近景", medium_full: "中全景",
  wide: "远景", close_up: "特写",
};
const movement: Record<string, string> = {
  static: "固定", dolly_in: "推进", dolly_out: "拉远", truck_left: "左移", truck_right: "右移",
};
const verdicts: Record<string, string> = {
  pass: "通过", revise: "需修改", reject: "退回", blocked: "需处理", needs_human_review: "待人工复核",
  keep: "布局通过", retry: "需调整布局", escalate: "需人工调整",
};

export function workflowArtifact(result?: NodeWorkflowResult["nodes"][string]): WorkflowArtifactView | undefined {
  if (result?.status !== "ready" || result.value == null) return;
  const value = record(result.value);
  const type = result.type;
  if (type === "script.planning") {
    return {
      metrics: [...metric(verdicts[text(value.verdict)], "结论"), ...metric(rows(value.issues).length, "条意见")],
      rows: rows(value.sections).map(section => ({
        title: title("策划意见", section.title),
        detail: rows(section.issues).map(issue => words(issue.problem, issue.suggestion).join("\n")).filter(Boolean).join("\n\n") || "暂无修改意见",
        tags: words(verdicts[text(section.verdict)]),
        tone: section.verdict === "pass" ? "good" : "warn",
      })),
    };
  }
  const dataRows = rows(value.scenes);
  if (type === "script.draft" && value.title === "自由文本" && dataRows[0]?.id === "text-001") {
    const body = text(dataRows[0].text);
    return { metrics: [{ value: body.length, label: "字" }], rows: [{ title: "正文", detail: body, tags: [] }] };
  }
  if (type === "script.final" || type === "script.draft") {
    return { metrics: [{ value: dataRows.length, label: "场戏" }], rows: dataRows.map((row, i) => ({
      title: `第 ${row.index ?? i + 1} 场 · ${title("场景", row.heading, row.location)}`,
      detail: sceneText(row),
      tags: words(row.characters, row.location, row.timeOfDay),
    })) };
  }
  if (type === "scene.library" || type === "art.bible" || type === "lighting.plan" || type === "episode.plan") {
    return { metrics: [...metric(dataRows.length, "场戏"), ...metric(amount(value.totalShots), "镜头预算")],
      rows: dataRows.map((row, i) => ({
        title: title(`场次 ${i + 1}`, row.sceneId, row.id),
        detail: type === "episode.plan" ? words(row.focus, row.sceneArc).join("\n") || text(row.note)
          : title("", row.space, row.keyLight, row.focus, row.note),
        tags: [...words(row.era, row.materials, row.props, row.palette, row.colorTemp, row.contrast, row.role),
          ...metric(amount(row.shotBudget), "镜").map(({ value, label }) => `${value} ${label}`)],
      })), note: title("", value.throughLine, value.tone, value.pacing) };
  }
  if (type === "character.sheet") {
    const sheets = rows(value.sheets);
    return { metrics: metric(sheets.length, "个角色"), rows: sheets.map((row, i) => ({
      title: title(`角色 ${i + 1}`, row.name),
      detail: words(...Object.values(record(row.appearance))).join(" · ") || text(row.promptFragment) || text(row.notes),
      tags: words(row.aliases),
    })) };
  }
  if (type === "shot.list" || type === "shot.breakdown") {
    const shots = rows(value.shots);
    return {
      metrics: [...metric(amount(value.shotCount) ?? shots.length, "个镜头"), ...metric(time(value.totalSeconds), "秒")],
      rows: shots.length ? shots.map((row, i) => ({
        title: `镜头 ${String(i + 1).padStart(2, "0")}`,
        detail: text(row.description), tags: words(lens[text(row.shotSize)] || row.shotSize,
          movement[text(row.cameraMovement)] || row.cameraMovement, row.characters),
        seconds: time(row.durationSec),
      })) : Object.entries(record(value.bySize)).map(([size, count]) => ({
        title: lens[size] || size, detail: `${amount(count) ?? 0} 个镜头`,
      })),
    };
  }
  if (type === "dialogue.plan") return {
    metrics: [...metric(amount(value.lineCount), "句对白"), ...metric(time(value.totalSeconds), "预估秒数")],
    rows: rows(value.lines).map((row, i) => ({
      title: title(`对白 ${i + 1}`, row.character), detail: text(row.text), seconds: time(row.estimateSeconds),
    })),
  };
  if (type === "previs.layouts") {
    const layouts = rows(result.value);
    return { metrics: metric(layouts.length, "个布局"), rows: layouts.map((row, i) => {
      const shot = record(row.shot);
      return { title: `镜头 ${i + 1}`, detail: text(row.reason), tags: words(lens[text(shot.shot_size)] || shot.shot_size,
        amount(shot.lens_mm) === undefined ? "" : `${shot.lens_mm} mm`, verdicts[text(row.verdict)]),
        tone: row.verdict === "keep" ? "good" : "warn",
        positions: rows(row.subjects).map((subject, index) => ({
          name: title(`人物 ${index + 1}`, subject.who),
          x: Math.max(8, Math.min(92, 50 + (amount(subject.x) ?? 0) * 22)),
          y: Math.max(13, Math.min(77, 48 - (amount(subject.z) ?? 0) * 14)),
        })) };
    }) };
  }
  if (type === "production.schedule") return {
    metrics: [...metric(amount(value.shots), "个镜头"), ...metric(amount(value.totalHours), "预计小时")],
    rows: rows(value.riskShots).map((row, i) => ({ title: title(`风险镜头 ${i + 1}`, row.shotId), detail: text(row.why), tone: "warn" })),
    note: text(value.note) || words(value.advice).join(" · "),
  };
  if (type === "post.plan") return {
    metrics: [...metric(amount(value.shotCount), "个镜头"), ...metric(amount(record(value.subtitle).estimatedCount), "预计字幕")],
    rows: rows(record(value.transitions).sequence).map((row, i) => ({
      title: title(`转场 ${i + 1}`, row.to), detail: title("", row.type, row.reason),
    })), note: text(value.audioNativeNote),
  };
  if (type === "continuity.report") {
    const pairs = rows(value.pairs);
    if (pairs.length) {
      const pending = pairs.filter(pair => pair.status === "unverified").length;
      const changes = pairs.filter(pair => pair.status === "revise").length;
      return { metrics: [...metric(pairs.length, "组检查"), ...metric(changes, "组需修改"), ...metric(pending, "组待核实")],
        rows: pairs.map(pair => ({ title: "第 " + (Array.isArray(pair.shotNumbers) ? pair.shotNumbers.join(pair.openingOnly ? "、" : " → ") : "") + " 镜",
          detail: text(pair.reason), tone: pair.status === "revise" ? "warn" : undefined })),
        note: text(value.scope) };
    }
    const frames = rows(value.frames);
    return { metrics: [...metric(frames.length, "张首帧"), ...metric(amount(value.characterCount), "个角色")],
      rows: frames.map((row, i) => ({ title: `首帧 ${i + 1}`, detail: `${row.width} × ${row.height}`, tags: words(row.format) })),
      note: value.visualJudgment === "unverified" ? "已登记帧和角色资料，画面连续性待复核。" : text(value.scope) };
  }
  if (["script.critique", "style.guard", "review.precompose", "review.verdict", "compliance.report"].includes(type || "")) {
    const issues = [...rows(value.issues ?? value.actions ?? value.findings ?? value.humanReview), ...rows(value.mediaIssues)];
    const samples = rows(value.mediaChecks);
    const visualCount = amount(value.visualSampleCount ?? record(value.contentFirstPass).reviewed) ?? 0;
    const status = verdicts[text(value.effectiveVerdict || value.verdict || value.status).toLowerCase()];
    return { metrics: [...metric(status, "结论"), ...metric(issues.length, "条意见"),
      ...(samples.length ? metric(samples.length, "帧已检查") : [])],
      rows: issues.map((row, i) => ({ title: title(`意见 ${i + 1}`, row.problem, row.action, row.title, row.kind, row.owner),
        detail: title("", row.suggestion, row.why, row.reason), tone: "warn" })),
      note: visualCount > 0 ? `已完成 ${visualCount} 帧视觉抽检。`
        : value.mediaJudgment === "unverified" ? (samples.length ? "已做抽帧技术检查，画面内容待复核。" : "镜头规则已检查，画面内容待复核。") : text(value.note) };
  }
}

function sceneText(row: Data) {
  const paragraphs = [...new Set(words(row.text, row.summary, row.action))];
  for (const line of rows(row.dialogue)) {
    const content = title("", line.line, line.text);
    if (content && !paragraphs.some(paragraph => paragraph.includes(content))) {
      const speaker = text(line.character);
      paragraphs.push(speaker ? `${speaker}：${content}` : content);
    }
  }
  return paragraphs.join("\n");
}

export function workflowArtifactText(result?: NodeWorkflowResult["nodes"][string], document?: string) {
  if (typeof result?.value === "string") return result.value;
  const view = workflowArtifact(result);
  if ((result?.type === "script.final" || result?.type === "script.draft") && view?.rows.length) {
    if (view.metrics[0]?.label === "字") return view.rows[0].detail ?? "";
    return view.rows.map(row => [row.title, row.detail].filter(Boolean).join("\n")).join("\n\n");
  }
  // Preserve the complete document, including fields collapsed or abbreviated by the reader.
  if (result?.value != null) return JSON.stringify(result.value, null, 2);
  return document ?? "";
}
