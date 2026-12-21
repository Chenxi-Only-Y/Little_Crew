import type { NodeScope } from "./nodeRunLocks";
import { CHARACTER_STATES, type CharacterState } from "@aora-bot/react";
import catalog from "../../../../contracts/engines.json" with { type: "json" };
import { readJson, type NodeWorkflowResult } from "../../shared/api/client";
import type { EngineNode, EnginePlanRequest } from "./enginePlan";
import { type ProcessStep } from "./DirectorProcess";
import { type CrewState } from "./CrewPanel";
import { type DirectorAttachment, type DirectorMode, type DirectorScope } from "./DirectorComposer";
import { type Work, type workIndex } from "../../app/workspace/seasons";
import { type DirectorInputPart } from "./directorInput";
import { type Effort } from "./ModelTuning";

export type DirectorResult = NodeWorkflowResult["nodes"][string] & {
  needsUpdate?: boolean; lastAttempt?: string; mediaRevision?: string; repairAttempt?: number;
  evidence?: { provider?: string; model?: string; implementations?: string[] };
  cacheHit?: boolean; costCny?: number | null; seconds?: number;
};

export type DirectorContext = {
  request: EnginePlanRequest;
  edits: Record<string, Record<string, unknown>>;
  selected?: string | null;
  seriesKey?: string;
  boardId?: string;
  runId?: string;
  failed?: string[];
  nextEpisodeId?: string;
  seasonId?: string; workIndex?: ReturnType<typeof workIndex>; directorScope?: DirectorScope;
  editingBackend?: "none" | "openfilm" | "jianying";
  continuityEdits?: unknown;
  previsEdits?: unknown;
  assets?: { id: string; label: string; type: string; episode?: string; sheet?: string; nodeId?: string }[];
};

type ExecutionScope = { target?: string; downstream?: boolean; reuseInputs?: boolean; force?: boolean; directorRequireReview?: boolean };

export type DirectorChange = {
  scriptArtifact?: { revisionId: string; value: unknown };
  reuseBoard?: string;
  episodePlans?: { title: string; request: EnginePlanRequest; edits: DirectorContext["edits"]; hash: string }[];
  nodeScope?: NodeScope;
  op: string; target?: string; targets?: string[]; request: EnginePlanRequest; edits: DirectorContext["edits"];
  assetKind?: "character" | "scene" | "prop"; name?: string; url?: string;
  runId?: string; runIds?: string[]; queuedRunCount?: number; planRepair?: boolean; state?: string; handoff?: ExecutionScope; productionTitle?: string;
  previsEdits?: Record<string, Record<string, Record<string, unknown>>>;
};

type Step = { label: string; before?: unknown; after?: unknown; nodeId?: string };

type ProductionBrief = { format: string; theme: string; style: string; audience: string; seconds: number; preproduction: boolean;
  sceneTarget?: number; shotTarget?: number };

type Observation = { planHash: string; shotCount: number; sceneCount: number; nodeCount: number;
  readyCount?: number; retainedCount?: number; failedCount?: number; activeCount?: number;
  nodes?: Record<string, { previousPlan?: boolean; runId?: string; status?: string; staleInputs?: string[] }>;
  budget: { enabled?: boolean; spentCny?: number; reservedCny?: number; remainingCny?: number | null } };

type ReplyChoice = { label: string; message: string };

export type DirectorSource = { id: string; kind: string; title: string; location: string; excerpt: string; nodeId?: string; mediaUrl?: string };

export type Assignment = {
  mode: "layout" | "run"; count: number; waves: number;
  steps: { nodeId:string; title:string; role:string; level:number; inputCount:number;
    inputs:{nodeId:string; title:string; role:string; external:boolean}[] }[];
};
export type Feedback = { vote:"helpful"|"correct"; text:string; scope:"session"|"work" };
export type Evaluation = { helpful:number; corrections:number; runs:number; advanced:number;
  blocked:number; review:number; expand:number };
export type Proposal = {
  assignment?:Assignment;
  scriptImport?:boolean;
  discardedIds?:string[];
  nodeExecution?: { target: string; reuseInputs: boolean };
  kind: "proposal"; id: string; op: string; diff: Step[]; cost: { status: string; estimatedCny: number | null };
  risks: string[]; affected: { id: string; title: string; agent: string;
    requires?: string[]; defaultSelected?: boolean }[]; manualRun: boolean;
  brief?: ProductionBrief; reply?: string; controlRunId?: string; observation?: Observation;
  expectedPlanVersion: string; risk: "low" | "confirm"; paid?: false; stale?: boolean;
  draftOnly?: boolean; draftPrompt?: string; workflowOnly?: boolean; planOnly?: boolean;
  autoApply?: boolean; autoRun?: boolean; highRisk?: boolean; needsRerun?: { id: string; title: string }[];
  workflowVersion?: number; requiresAuthorization?: boolean; continueGoal?: boolean; riskTier?: "low" | "medium" | "high";
  origin?: "external-harness";
  adjustment?: { nodeId: string; report: string; index: number; revision: string };
  previewNodes?: DirectorPreviewNode[];
  supportsSelection?: boolean;
  actionScope?: Exclude<DirectorScope, "auto">;
  assetPreview?: string;
};

export function supportsSelection(card: Proposal) {
  return !!card.affected?.length && (card.supportsSelection ?? ["plan", "production", "run", "retry", "rework"].includes(card.op));
}

export type DirectorPreviewNode = Pick<EngineNode, "id" | "title" | "position"> & { manual?: boolean };

export type Reply = Proposal | { kind: "inspect" | "compare"; target?: string | null; observation?: Observation; versionRunIds?: string[] }
  | { kind: "clarification"; reply: string; discardedIds?: string[]; editorBrief?: string; editorTask?: string; brief?: ProductionBrief; modelSuggested?: boolean; choices?: ReplyChoice[] }
  | { kind: "retrieval"; reply: string; sources: DirectorSource[] } | { kind: "blocked"; reply: string };

export type CardNode = Pick<EngineNode, "id" | "artifact" | "title" | "source">;

export type CardData = { node: CardNode; result?: DirectorResult; active?: boolean; variant?: string; runId?: string };

export type ModelOffer = {
  kind: "offer"; id: string; model: string; maxRounds: number; maxCostCny: number | null; message: string;
  directorMode?: Exclude<DirectorMode, "auto">; maxOutputTokens?: number; maxInputTokens?: number;
  expectedPlanVersion: string; paid: true; stale?: boolean; reasoningEffort?: Effort;
};

export type ModelStarted = { kind: "model-running"; actionId: string; model: string; readOnlyResult?: Reply };

export type DirectorGoal = { id: string; phase: string; stepActionId: string; runId?: string;
  feedback?:Feedback;
  detail?: { objective?:string; assignment?:Assignment;
    deliveries?:{runId:string;accepted:number;expected:number;
      steps:{nodeId:string;title:string;role?:string;state:string}[]}[];
    recovery?:{kind:"original"|"retry"|"review"|"inspect";label:string;runId:string;nodeIds?:string[]};
    error?: string; reason?: string; title?: string; question?: string; verifiedNodes?: string[];
    seasonTargets?: Record<string, string>; verifiedEpisodes?: string[]; usableEpisodes?: string[];
    adjustment?: { kind: string; nodeId: string; title: string; role?: string; model?: string };
    diagnosis?: { headline?: string } };
  timeline?: { phase: string; runId?: string }[] };

export const goalLabels: Record<string, string> = {
  thinking: "正在编排", waiting_analysis: "等待确认分析", waiting_approval: "等待确认执行",
  waiting_receipt: "正在应用画布", waiting_run: "等待节点交付", waiting_canvas: "等待工作台同步",
  ready: "正在核对结果", waiting_user: "等你补充条件", completed: "调度结束",
  paused: "已暂停", failed: "需要处理", stopped: "已接管",
};

export type Session = {
  crew?: CrewState;
  id: string; projectId: string; episodeId: string; mode: "propose" | "execute";
  planVersion: string; pending: (Proposal | ModelOffer)[]; running: string[]; lastEventId: number;
  unresolved: { id: string; state: string }[];
  recent: { seq: number; kind: string; reply?: string; message?: string; messageId?: string; expression?: string; attachments?: DirectorAttachment[];
    originEpisode?: string; originBoard?: string;
    editorBrief?: string; editorTask?: string; filmVideo?: string; choices?: ReplyChoice[]; sources?: DirectorSource[] }[];
  tasks: { runId: string; proposalId?: string }[];
  presentation?: PresentationEvent[];
  proposals?: { card: Proposal; state: string }[];
  goals?: DirectorGoal[];
  externalLinkExpiresAt?: number | null;
  externalPlugins?: Record<string, number>;
  legacyLinkExpiresAt?: number | null;
};

type AuditEvent = {
  seq: number; kind: string; timestamp: number; message?: string; reply?: string; state?: string;
  op?: string; actionId?: string; costCny?: number; seconds?: number;
};

export type Audit = {
  events: AuditEvent[]; next: number; tasks: { runId: string; state: string }[];
  metrics?: { evaluation?: Evaluation; commands: number; confirmations: number; tools: number; directorBudgetCny: number; unpricedRequests?: number };
};

export type DirectorNote = { scope?: "global"; id: string; category: string; text: string; episode?: string | null; updatedAt?: number };

export const noteCategoryLabels: Record<string, string> = {
  style: "画风", character: "人物", camera: "机位", pacing: "节奏", avoid: "避坑", general: "通用",
};

export type ModelEvent = ToolResult | { kind: "token"; text: string } | { kind: "tool"; tool: string }
  | { kind: "round"; round: number; estimatedInputTokens?:number; maxInputTokens?:number; maxOutputTokens?:number } | { kind: "artifact"; nodeId: string; runId?: string | null; previousPlan?: boolean; node?: CardNode }
  | { kind: "sources"; sources: DirectorSource[] }
  | { kind: "memory"; action?: string; note?: DirectorNote; noteId?: string }
  | { kind: "result"; value: Reply } | { kind: "answer" | "error"; reply: string; expression?: string; publicBasis?: string }
  | { kind: "done" | "interrupted"; state: string; seconds?: number } | { kind: "cost"; costCny: number | null };

export type EvidenceEvent = Extract<ModelEvent, { kind: "artifact" | "sources" }>;

type PresentationEvent = { seq: number } & (EvidenceEvent
  | { kind: "reply"; messageId: string; input?: string; value: Reply; readOnlyResult?: Reply });

type ToolResult = { kind: "tool-result"; tool: string; ok: boolean; reason?: string; nodeId?: string; nodeCount?: number;
  readyCount?: number; failedCount?: number; activeCount?: number; missingRequiredCount?: number; downstreamCount?: number };

export type MessageContent =
  | { type: "process"; steps: ProcessStep[] }
  | { type: "user" | "assistant"; text: string; at?: number; modelInput?: string; modelReferences?: DirectorAttachment[]; attachmentNames?: string[]; images?: SentImage[];
      originEpisode?: string; originBoard?: string;
      editorBrief?: string; editorTask?: string; filmVideo?: string; choices?: ReplyChoice[]; sources?: DirectorSource[]; expression?: string; actionLabel?: string; actionPlanHash?: string }
  | { type: "offer"; value: ModelOffer; rejected?: boolean }
  | { type: "proposal"; value: Proposal; state?: "applied" | "discarded" | "failed" | "unverified"; note?: string }
  | { type: "task"; runId: string; proposalId?: string }
  | { type: "cards"; title: string; cards: CardData[]; note?: string };

export type Message = { id: string; serverSeq?: number } & MessageContent;

export const toolStages: Record<string, string> = {
  read_state: "正在读取集状态和报错…",
  read_plan: "正在读取画布节点与连线…",
  read_artifact: "正在读取节点产物和审片结论…",
  read_series_bible: "正在查阅系列设定和资产库…",
  search_project: "正在检索剧本、审片和决策档案…",
  save_director_note: "正在更新导演备忘录…",
  propose_plan_changes: "正在整理画布变更提案卡…",
  propose_run: "正在生成运行提案卡…",
  propose_rerun: "正在生成重跑/返工提案卡…",
  propose_episode_brief: "正在生成分集编排提案卡…",
  search_assets: "正在检索项目素材…",
  read_canvas: "正在核对画布、依赖与任务状态…",
  read_attachment: "正在阅读附件正文…",
  control_run: "正在核对要控制的任务…",
  ask_user: "正在整理需要你决定的选项…",
  remember: "正在记录创作偏好…",
  edit_canvas: "正在校验画布变更…",
  run_nodes: "正在校验运行范围…",
  wait_for: "正在登记交付检查点…",
};

// Only present public workflow events. Never render model internals, raw arguments or prompts.
export function describeReply(reply: Reply) {
  switch (reply.kind) {
    case "proposal": return "已生成计划差异";
    case "inspect": return "已查询画布状态";
    case "compare": return "已查询产物版本";
    case "retrieval": return "检索到 " + reply.sources.length + " 条来源";
    case "clarification": return reply.choices?.length ? "已整理可选方案" : "已整理回复";
    case "blocked": return "操作受限，未执行";
  }
}

export function replyEvidence(reply: Reply): string | undefined {
  if (reply.kind === "proposal") {
    const risk = reply.risks.filter(Boolean).slice(0, 2).join("；");
    return risk || undefined;
  }
  if (reply.kind === "inspect" && reply.observation) {
    const o = reply.observation;
    return ["本轮画布快照共 " + o.nodeCount + " 个节点", o.readyCount != null && o.readyCount + " 个就绪",
      o.activeCount != null && o.activeCount + " 个运行中", o.failedCount != null && o.failedCount + " 个失败"].filter(Boolean).join("，") + "。";
  }
  if (reply.kind === "retrieval" && reply.sources.length) {
    return "检索来源 · " + reply.sources.slice(0, 3).map(source => source.title).join("、");
  }
}

function toolReceipt(event: ToolResult) {
  const action = (toolStages[event.tool] ?? "调用工具").replace(/^正在|…$/g, "");
  if (!event.ok) return event.reason ? action + "未成功 · " + event.reason : action + "未成功";
  if (event.tool === "search_project") return "未找到匹配资料";
  if (event.missingRequiredCount != null) {
    return ["已核对依赖", event.missingRequiredCount ? "缺少 " + event.missingRequiredCount + " 项输入" : "必需输入无缺失",
      event.downstreamCount != null && "下游 " + event.downstreamCount + " 个节点"].filter(Boolean).join(" · ");
  }
  if (event.nodeCount != null) {
    return ["已核对画布", event.readyCount != null && event.readyCount + " 个就绪",
      event.activeCount ? event.activeCount + " 个运行中" : "", event.failedCount ? event.failedCount + " 个失败" : ""].filter(Boolean).join(" · ");
  }
  return "已" + action;
}

export function resultDetails(reply: Reply, id: string): Partial<ProcessStep> {
  if (reply.kind === "proposal") return { phase: "waiting", messageId: reply.id, basisSource: "计划风险" };
  if (reply.kind === "blocked") return { phase: "failed" };
  if (reply.kind === "inspect" || reply.kind === "compare") return { nodeId: reply.target ?? undefined, messageId: id };
  if (reply.kind === "retrieval") return { messageId: id };
  return {};
}

export function stepDetails(event: ModelEvent, seq: number): Partial<ProcessStep> {
  const messageId = "event:" + seq;
  switch (event.kind) {
    case "tool": case "round": return { phase: event.kind };
    case "tool-result": return { nodeId: event.nodeId, phase: event.ok ? undefined : "failed" };
    case "artifact": return { nodeId: event.nodeId, messageId, phase: event.runId ? undefined : "missing" };
    case "sources": return { messageId };
    case "result": return resultDetails(event.value, messageId);
    case "answer": return { basisSource: "模型" };
    case "error": return { phase: "failed", transientError: true };
    case "interrupted": return { phase: "stopped", seconds: event.seconds };
    case "done": return { seconds: event.seconds, phase: event.state === "stopped" ? "stopped" :
      event.state === "completed" ? "done" : "failed" };
    default: return {};
  }
}

export function describeStep(event: ModelEvent): string | undefined {
  switch (event.kind) {
    case "round": return "第 " + event.round + " 轮分析" + (event.estimatedInputTokens && event.maxInputTokens
      ? ` · 预估输入 ${event.estimatedInputTokens.toLocaleString()} / ${event.maxInputTokens.toLocaleString()} tokens` : "");
    case "tool": return "调用工具 · " + (toolStages[event.tool] ?? "校验操作").replace(/^正在|…$/g, "");
    case "done": return event.state === "stopped" ? "已停止分析" : event.state === "completed" ? "本轮分析结束" : "分析未完成";
    case "tool-result": return toolReceipt(event);
    case "artifact": return !event.runId ? "该节点尚无可验证的生成记录" : "已查到节点记录" + (event.previousPlan ? "（历史版本）" : "");
    case "sources": return "收到 " + event.sources.length + " 条引用";
    case "memory": return event.action === "remove" ? "已移除备忘录" : "已记录创作偏好";
    case "result": return describeReply(event.value);
    case "answer": return "已整理答复";
    case "error": return "本轮处理出错";
    case "interrupted": return "已中断";
  }
}

export function messageClock(at: number) {
  try {
    return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(at));
  } catch {
    return "";
  }
}

type SentImage = { kind: "image"; name: string; url: string };

export function sentImages(items: DirectorAttachment[] = []): SentImage[] {
  return items.flatMap(item => {
    if (item.kind !== "image" || !/^(?:\/v1\/workflow-media\/)?[a-f0-9]{32}\.png$/.test(item.url)) return [];
    return [{ kind: "image" as const, name: item.name,
      url: item.url.startsWith("/") ? item.url : "/v1/workflow-media/" + item.url }];
  });
}

export function mergeRecentMessages(messages: Message[], recent: Session["recent"]): Message[] {
  const merged = messages.filter(m => !("originBoard" in m && m.originBoard));
  const unseen: Message[] = [];
  for (const entry of [...recent].reverse()) {
    const text = entry.message ?? entry.reply;
    if (!text) continue;
    const type = entry.kind === "user" ? "user" : "assistant";
    const id = entry.messageId ? `${type}:${entry.messageId}` : `event:${entry.seq}`;
    const exact = merged.findIndex(message => message.serverSeq === entry.seq || message.id === id || message.id === String(entry.seq));
    let index = exact;
    if (index < 0 && !entry.originBoard) {
      for (let candidate = merged.length - 1; candidate >= 0; candidate--) {
        const message = merged[candidate];
        if (message.serverSeq === undefined && !message.id.includes(":") && message.type === type && message.text === text) {
          index = candidate;
          break;
        }
      }
    }
    const restored = { id, type, text, serverSeq: entry.seq, images: sentImages(entry.attachments), editorBrief: entry.editorBrief, editorTask: entry.editorTask, filmVideo: entry.filmVideo, choices: entry.choices, sources: entry.sources,
      originBoard: entry.originBoard, originEpisode: entry.originEpisode,
      expression: entry.kind === "error" ? "alerting" : entry.kind === "blocked" ? "refusing" : entry.expression } as const;
    if (index < 0) unseen.push(restored);
    else merged[index] = { ...restored, ...merged[index], serverSeq: entry.seq };
  }
  for (const message of unseen.reverse()) {
    const successor = merged.findIndex(candidate => (candidate.serverSeq ?? 0) > message.serverSeq!);
    merged.splice(successor < 0 ? merged.length : successor, 0, message);
  }
  return merged;
}

const expressions = new Set<string>(CHARACTER_STATES);

export const taskExpressions: Record<string, CharacterState> = {
  pending: "waiting", running: "working", verified: "celebrate", failed: "alerting", "pause-requested": "waiting",
  paused: "waiting", "stop-requested": "waiting", stopped: "idle", "needs-confirmation": "notifying", unverified: "suspicious",
};

export function replyExpression(message: Extract<MessageContent, { text: string }>): CharacterState {
  if (message.expression && expressions.has(message.expression)) return message.expression as CharacterState;
  const { text } = message;
  if (/失败|出错|异常|暂时无法|不可用/.test(text)) return "alerting";
  if (/^(?:我)?(?:不能|无法|不允许)|超出.*权限/.test(text)) return "refusing";
  if (/已核验通过|全部完成|顺利完成/.test(text)) return "celebrate";
  if (/^(?:你好|嗨|很高兴|不客气|谢谢)/.test(text)) return "happy";
  if (message.choices?.length || /[？?]/.test(text)) return "curious";
  return "idle";
}

function directorRequest(body: unknown, signal?: AbortSignal): RequestInit {
  return {
    method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Director": "1" },
    body: JSON.stringify(body), signal,
  };
}

export function directorPost<T>(endpoint: string, body: unknown, signal?: AbortSignal) {
  return readJson<T>("/v1/director/" + endpoint, directorRequest(body, signal));
}

export const roleLabels: Record<string, string> = {
  uploaded_script: "上传剧本", screenwriter: "编剧", storyboard_artist: "分镜师",
  character_designer: "人物设计师", scene_designer: "场景设计师", prop_designer: "道具设计师",
  review_board: "审片", post_production: "后期统筹", cinematographer: "摄影指导",
  compliance_officer: "合规审核",
};

export const products = Object.assign({}, ...Object.values(catalog.engines).map(engine => engine.products)) as Record<string, { provider: string }>;

export const states: Record<string, string> = { ready: "已就绪", blocked: "等待上游", failed: "失败" };

export const verdicts: Record<string, string> = { pass: "通过", revise: "需返工", reject: "退回", unverified: "未验证" };

export const auditLabels: Record<string, string> = {
  "season-result": "分集核验", "season-preview": "整季预览", "season-confirm": "整季确认", "season-dispatch": "分集提交", "season-error": "分集提交异常",
  user: "用户指令", answer: "小导回复", context: "上下文快照", proposal: "计划差异", confirmation: "确认",
  dispatch: "运行派发", "task-update": "任务进度", "canvas-receipt": "画布回执", tool: "工具调用", "tool-result": "工具回执", artifact: "产物读取",
  memory: "导演备忘", diagnosis: "失败诊断",
  cost: "费用台账", done: "会话动作结束", blocked: "权限拒绝", error: "异常",
};

export const runControls = ["pause", "resume", "cancel"];

export const availableWhileBusy = [...runControls, "production"];

export function redactThreadText(_key: string, value: unknown) {
  if (typeof value !== "string") return value;
  return value.replace(
    /(\bBearer\s+)[A-Za-z0-9._~+/-]{8,}|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AIza[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})|((?:[A-Z][A-Z0-9_]*_)?(?:API[_-]?KEY|ACCESS[_-]?TOKEN|AUTHORIZATION|SECRET[_-]?KEY|PASSWORD)\s*['"]?\s*[:=]\s*['"]?)[^\s'";,}\]]{4,}|(['"]key['"]\s*:\s*['"])[^\s'"]{8,}/gi,
    (_match, bearer, named, channel) => (bearer || named || channel || "") + "[已隐藏]",
  );
}

export function readThread(key: string): { messages?: Message[]; modelId?: string; analysisModelId?: string; effort?: Effort; sessionId?: string;
  nodeSelection?: Record<string, string[]>;
  directorMode?: DirectorMode; draftInput?: DirectorInputPart[]; attachments?: DirectorAttachment[] } {
  try { return JSON.parse(localStorage.getItem(key) ?? "{}", redactThreadText) ?? {}; }
  catch { return {}; }
}

export function valueText(value: unknown) {
  if (value === undefined || value === null || value === "") return "未设置";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

export function readPref(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}

export function savePref(key: string, value: string | undefined) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch { /* optional */ }
}

export const DIRECTOR_MODEL_KEY = "littlecrew.director.modelId";

export const DIRECTOR_ANALYSIS_MODEL_KEY = "littlecrew.director.analysisModelId";

export const DIRECTOR_EFFORT_KEY = "littlecrew.director.effort";

export const DIRECTOR_MODE_KEY = "littlecrew.director.mode";

export type DirectorCanvasPicker = {
  canvasProjects: Work[];
  surfaceCanvasId: string;
  onChooseCanvas: (projectId: string, episodeId: string) => void;
};
