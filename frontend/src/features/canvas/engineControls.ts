import catalog from "../../../../contracts/engines.json" with { type: "json" };
import type { SeriesProfile, CanvasVisionModels, WebReferenceResult } from "../../shared/api/client";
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
export const defaultRevisionModel = "gpt-image-2.6-sunburst";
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
  "continuity.report": { catalog: "review", label: "跨镜检查" },
  "shot.image": { catalog: "verdict", label: "首帧对照验收" },
  "shot.video": { catalog: "verdict", label: "视频时序抽检" },
  "previs.layouts": { catalog: "previs", label: "参考图布局提取" },
} satisfies Record<string, { catalog: keyof CanvasVisionModels; label: string }>;

export function workflowVisionFor(artifact: string) {
  return (workflowVision as Record<string, { catalog: keyof CanvasVisionModels; label: string } | undefined>)[artifact];
}

export type FrameScoring = { label: string; kind: string; threshold: number; version: string; required: string[] };
export type FrameRating = {
  score: number | null; passed: boolean; band: string; reasons: string[];
  breakdown: { key: string; label: string; loss: number; weight: number; finding: number | null }[];
};
type FeatureTrack = { score: number | null; same: string[]; diff: string[] };
export type CharacterComparison = {
  actors: { name: string; ref: number; view: string; identity: FeatureTrack; wardrobe: FeatureTrack; note: string }[];
  style?: FeatureTrack & { note: string };
  hold: string[];
};
export type VisualReview = {
  motionPolicy?: string;
  characterComparison?: CharacterComparison;
  faceRatios?: { summary: string; ratios?: { label: string; frame: number; reference: number }[] };
  secondOpinion?: FrameOpinion;
  contract?: { releasePolicy?: string; visibility: string; priority: string[]; references: string[]; opening?: string; hash: string; scoring?: FrameScoring; checks?: Record<string, string> };
  inputs?: { images: {file: string; label: string}[] };
  priority?: { level: string; label: string; assessment?: { evidenceCheck?: {
    total: number; covered: number; conflicts: string[]; notes: string[];
    facts: {target: number; character: string; prop: string; arm: [number,number][]; otherArm: [number,number][]; tipSide?: "left"|"right"|"unknown"; hand: "left"|"right"|"both"|"unknown"; evidence: string}[];
  }; partialBreakdown?: FrameRating["breakdown"]; relationNotes?: Record<string, string>; motionReview?: number[]; advisories?: string[]; blockers?: string[]; rating?: FrameRating; blockedZoom?: Record<string, string>; repairBlocked?: string; grade: string; levels: string[]; action: string; matched: number[] } };
  visionRecovery?: { reason: string; retried: boolean }[];
  preservation?: { reframe?: boolean; composition: "same" | "changed" | "unknown"; identity: "same" | "changed" | "unknown"; reason: string };
  model: string; verdict: "pass" | "revise" | "reject" | "unverified";
  reviewDiagnostics?: { stage: string; code: string; field?: string; httpStatus?: number; kind?: string;
    observations?: string[]; responseHash?: string; chars?: number; normalized?: boolean; unwrapped?: boolean; localConflict?: boolean };
  pixelGeometry?: { summary: string; lines: number[]; width: number; viewport: number[] };
  pixelGeometryUnavailable?: boolean;
  localGeometry?: {
    viewport?: number[];
    state: "unknown" | "partial" | "measured"; summary: string;
    irises?: number[][];
    composition?: { notes: string[]; points?: Record<string, number[]>; crossings?: number[][] };
  };
  geometry?: { state: "match" | "unknown" | "conflict" | "deviation"; summary: string };
  cropObservations?: { problem: string }[];
  findings: { area?: string; evidence?: string; evidenceFrames?: string[]; visibility?: string; impact?: string; severity?: "major" | "minor" | "uncertain"; region?: [number, number, number, number]; category?: string; sample: string; problem: string; suggestion: string }[];
  samples?: string[]; samplingIssues?: string[]; error?: string;
};
export type FrameOpinion = {
  characterComparison?: CharacterComparison;
  model: string; state: "same" | "different" | "unverified" | "pending"; error?: string;
  assessment?: NonNullable<VisualReview["priority"]>["assessment"];
  localGeometry?: VisualReview["localGeometry"];
  pixelGeometry?: VisualReview["pixelGeometry"];
  pixelGeometryUnavailable?: boolean;
  reviewDiagnostics?: VisualReview["reviewDiagnostics"];
  geometry?: VisualReview["geometry"];
  cropObservations?: VisualReview["cropObservations"];
  findings?: VisualReview["findings"]; verdict?: VisualReview["verdict"];
};
export function preservationLabel(check: NonNullable<VisualReview["preservation"]>) {
  const labels = { same: "一致", changed: "变化", unknown: "待核对" };
  return (check.reframe && check.composition === "changed" ? "构图已变化" : "构图" + labels[check.composition]) + " · 人物身份" + labels[check.identity];
}

export const visualReviewLabels = { pass: "通过", revise: "需返工", reject: "退回", unverified: "未能确认" };
export function reviewLabel(review: VisualReview) {
  if (review.motionPolicy && review.verdict === "pass" && review.findings.length) return "可继续 · 有提示";
  const assessment = review.priority?.assessment;
  const rating = assessment?.rating;
  if (!rating) return visualReviewLabels[review.verdict];
  if (assessment.evidenceCheck?.conflicts.length) return "待核对 · 持物记录有分歧";
  if (assessment.advisories?.length) return "可继续 · 有提示";
  if (assessment.blockers?.length) return "暂缓 · 发现明显问题";
  const label = assessment.action === "pass" ? "严格通过" : assessment.action === "keep" ? "加权通过"
    : assessment.action === "repair" ? "待确认返工" : "待复核";
  const status = assessment.action === "keep" && rating.band === "保留并提示" ? "保留并提示" : label;
  return rating.score == null ? status : status + " · " + rating.score + " 分";
}
export function defaultVisionModelId(artifact: string) {
  return artifact === "review.verdict" || workflowVisionFor(artifact)?.catalog === "verdict"
    ? "deepseek-flash" : "vlm-judge-cloud";
}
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
export type Control = keyof typeof numberControls | keyof typeof textControls | ModelField | "videoResolution" | "videoInput" | "prompt" | "vision" | "adoptReference" | "stylePreset" | "lighting" | "colorPreset";
export type WebReferenceSource = Pick<WebReferenceResult, "title" | "url">;
export type NodeEdit = Partial<Record<ReferenceKind | keyof typeof textControls | ModelField | "prompt" | "seriesAssetId" | "seriesRevision", string> &
  Record<keyof typeof numberControls, number> & {
    promptStrategy: "original" | "smart" | "faithful" | "explore"; promptVariant: number;
    audioPolicy: "auto" | "native" | "silent";
    motionReference: import("../../shared/api/client").MotionReference;
    framePromptMode: "standard" | "compact";
    characterSkill: "design" | "clean" | "dream";
    characterReferenceUse: "style" | "identity";
    frameReviewMode: "production" | "strict";
    frameGuideMode: "auto" | "text"; strictFraming: boolean;
    comfyInput: "image" | "layout" | "multi"; comfyStrength: number;
    promptTemperature: number; promptEffort: Effort;
    reasoningEffort: Effort; maxTokens: number; visionTemperature: number; visionEffort: Effort;
    vision: boolean; adoptReference: boolean; referenceImages: string[]; seriesReferenceIds: string[];
    webReferenceSources: Record<string, WebReferenceSource>;
    timelineEdit: TimelineEdit;
    sourceText: string; inputMode: "linked" | "manual"; videoResolution: string; videoInput: "auto" | "text"; textRevision: string; mediaRevision: string;
    stylePreset: string; lighting: string; colorPreset: string;
    styleBinding: SeriesProfile; voiceBindings: SeriesProfile[]; checkConsistency: boolean;
  }>;

export const visualStyleOptions = [
  { value: "guoman_3d", label: "3D 半写实国漫" },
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
export type BoundaryFinding = Omit<VisualReview["findings"][number], "sample"> & {
  basis?: "opening"; verdict?: "mismatch"; key?: string; expected?: string; subject: string; targetNodeId?: string; sourceMedia?: string; shotId?: string; shotNumber?: number;
};
export type ContinuityPair = {
  visionRecovery?: { reason: string; retried: boolean }[];
  detailReview?: { shotNumber: number; status: "checked" | "unverified" };
  deferred?: boolean; openingOnly?: boolean;
  visual?: { status: "revise" | "pass" | "unverified"; mode: "frames" | "clips";
    boundaryStatus?: "revise" | "pass" | "unverified";
    checks?: { shotNumber: number; expected: string; subject: string; observed: string; verdict: "match" | "mismatch" | "unknown" }[];
    reason: string; model: string; findings: BoundaryFinding[] };
  shotIds: string[]; shotNumbers: number[]; status: "revise" | "pass" | "unverified"; reason: string;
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
