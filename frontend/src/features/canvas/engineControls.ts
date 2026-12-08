import catalog from "../../../../contracts/engines.json";
import type { CanvasVisionModels, WebReferenceResult } from "../../shared/api/client";
import type { Effort } from "./ModelTuning";
import type { TimelineEdit } from "./TimelineEditor";

export type ReferenceKind = "referenceImage" | "referenceVideo" | "referenceAudio";
export const maxImageReferences = 8;

export const numberControls = {
  width: [catalog.numericControls.width.label, catalog.numericControls.width.min, catalog.numericControls.width.max, catalog.numericControls.width.step],
  height: [catalog.numericControls.height.label, catalog.numericControls.height.min, catalog.numericControls.height.max, catalog.numericControls.height.step],
  steps: [catalog.numericControls.steps.label, catalog.numericControls.steps.min, catalog.numericControls.steps.max, catalog.numericControls.steps.step],
  seed: [catalog.numericControls.seed.label, catalog.numericControls.seed.min, catalog.numericControls.seed.max, catalog.numericControls.seed.step],
  temperature: [catalog.numericControls.temperature.label, catalog.numericControls.temperature.min, catalog.numericControls.temperature.max, catalog.numericControls.temperature.step],
} as const;

export const textControls = { negativePrompt: "负面提示词", voice: "音色", text: "配乐风格", title: "封面标题", instruction: "语气要求" } as const;
export const seriesEditModel = "Sudorelay · gpt-image-2.6-sunburst";
export const alternateEditModel = "gpt-image-2.5-sunburst";
export const seriesEditTitle = (value?: string) => value ? `Sudorelay · ${value}` : seriesEditModel;
export const registryImagePrefix = "registry-image:";
export const registryVideoPrefix = "registry-video:";
export const speechCloudModel = "百炼 · Qwen3 TTS Flash";
export const musicCloudModel = "云端配乐服务";
export const referenceVisionLabel = "提示词优化";
export const referenceVisionProducts: Record<string, keyof CanvasVisionModels> = {
  "character.anchor_set": "referencePrompt",
  "scene.image": "sceneReferencePrompt",
  "prop.image": "propReferencePrompt",
};
export const workflowVision = {
  "shot.image": { catalog: "verdict", label: "首帧对照验收" },
  "shot.video": { catalog: "verdict", label: "视频时序抽检" },
  "previs.layouts": { catalog: "previs", label: "参考图布局提取" },
} satisfies Record<string, { catalog: keyof CanvasVisionModels; label: string }>;

export function workflowVisionFor(artifact: string) {
  return (workflowVision as Record<string, { catalog: keyof CanvasVisionModels; label: string } | undefined>)[artifact];
}

export type VisualReview = {
  model: string; verdict: "pass" | "revise" | "reject" | "unverified";
  findings: { sample: string; problem: string; suggestion: string }[];
  samples?: string[]; samplingIssues?: string[]; error?: string;
};
export const visualReviewLabels = { pass: "通过", revise: "需返工", reject: "退回", unverified: "未能确认" };
export const defaultVisionModelId = "vlm-judge-cloud";
export const visualVerdictLabel = "视觉审片";
export const videoModelGroups = [
  { mode: "video.t2v", label: "文生视频" },
  { mode: "video.i2v", label: "图生视频" },
  { mode: "video.r2v", label: "参考视频生视频" },
];
export const modelLabels = {
  model: "文本模型", imageService: "出图模型", videoModel: "视频模型",
  voiceModel: "语音模型", musicModel: "配乐执行方式", visionModel: "视觉抽检模型", revisionModel: "改图模型", promptModel: "创意提示词模型",
} as const;
export type ModelField = keyof typeof modelLabels;
export type Control = keyof typeof numberControls | keyof typeof textControls | ModelField | "videoResolution" | "prompt" | "vision" | "adoptReference" | "stylePreset" | "lighting" | "colorPreset";
export type WebReferenceSource = Pick<WebReferenceResult, "title" | "url">;
export type NodeEdit = Partial<Record<ReferenceKind | keyof typeof textControls | ModelField | "prompt" | "seriesAssetId" | "seriesRevision", string> &
  Record<keyof typeof numberControls, number> & {
    promptTemperature: number; promptEffort: Effort;
    reasoningEffort: Effort; maxTokens: number; visionTemperature: number; visionEffort: Effort;
    vision: boolean; adoptReference: boolean; referenceImages: string[]; seriesReferenceIds: string[];
    webReferenceSources: Record<string, WebReferenceSource>;
    timelineEdit: TimelineEdit;
    sourceText: string; inputMode: "linked" | "manual"; videoResolution: string; textRevision: string;
    stylePreset: string; lighting: string; colorPreset: string;
  }>;

export const visualStyleOptions = [
  { value: "game_cg", label: "次世代游戏CG" }, { value: "anime_3d", label: "二次元三维漫剧" },
  { value: "live_action", label: "影视真人写实" }, { value: "oil_painting", label: "厚重油画" },
  { value: "cold_cinema", label: "冷调电影" }, { value: "jp_healing", label: "日系治愈胶片" },
  { value: "dunhuang", label: "敦煌壁画" }, { value: "new_chinese", label: "新中式平涂" },
  { value: "guofeng_anime", label: "治愈动画" }, { value: "oriental_ink", label: "写意东方" },
  { value: "korean_webtoon", label: "清新韩漫" }, { value: "retro_opera", label: "复古戏曲" },
  { value: "hk_film", label: "港式胶片" },
];
export const visualLightingOptions = [
  { value: "front", label: "顺光" }, { value: "side_45", label: "侧光45°" },
  { value: "rembrandt_45", label: "伦勃朗侧后45°" }, { value: "backlit", label: "逆光轮廓" },
  { value: "top", label: "顶光" }, { value: "bottom", label: "底光" },
];
export const visualColorOptions = [
  { value: "warm_gold", label: "暖金" }, { value: "neutral", label: "中性写实" },
  { value: "cool_cyan", label: "冷青" }, { value: "premium_gray", label: "高级灰" },
  { value: "ink_cyan", label: "单色墨青" }, { value: "blood_red", label: "血红" },
];

export function outputResolution(value?: string) {
  return Object.entries(catalog.videoOutputResolutions).find(([tier, dimensions]) =>
    tier === value || dimensions.join("x") === value)?.[0] ?? "480p";
}

export type Holding = { propId: string; prop: string; character: string; hand: "left" | "right" | "both" };
export type ContinuityIssue = {
  kind: "plan" | "frame" | "video" | "unknown"; expected: Holding; actual: Holding;
  shotId: string; shotNumber: number; targetNodeId?: string; frameNodeId?: string; videoNodeId?: string; canApply: boolean;
};
export type ContinuityPair = {
  shotIds: [string, string]; shotNumbers: [number, number]; status: "revise" | "pass" | "unverified"; reason: string;
  evidence: { label: string; image: string; seconds: number }[]; issues: ContinuityIssue[];
};
export const handNames = { left: "左手", right: "右手", both: "双手" };
export const checkLabels = { revise: "需修改", pass: "通过", unverified: "未验证" };
export const issueLabels = { plan: "分镜开场", frame: "首帧", video: "视频", unknown: "画面有差异，来源待确认" };
export type ContinuityEdits = Record<string, { shotNumber: number; holdings: Holding[] }>;

export function applyContinuityEdit(edits: ContinuityEdits | undefined, issue?: ContinuityIssue) {
  if (!issue) return edits;
  const current = edits?.[issue.shotId]?.holdings ?? [];
  return { ...edits, [issue.shotId]: { shotNumber: issue.shotNumber,
    holdings: [...current.filter(row => row.propId !== issue.expected.propId), issue.expected] } };
}
