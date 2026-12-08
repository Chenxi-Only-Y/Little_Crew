import { createPortal } from "react-dom";
import { CHARACTER_STATES, type CharacterState } from "@aora-bot/react";
import { useEffect, useId, useRef, useState, type MouseEvent as ReactMouseEvent, type Ref } from "react";
import { Bookmark, Check, ChevronDown, Clapperboard, Copy, Download, ExternalLink, GitCompareArrows, History, Minus, PanelBottomOpen, PanelRightOpen, Trash2, WandSparkles, X } from "lucide-react";
import catalog from "../../../../contracts/engines.json";
import { modelCatalogRevisionKey, readJson, uploadWorkflowFrame, uploadWorkflowVideo, uploadWorkflowAudio,
  type CanvasModelChoice, type NodeWorkflowResult } from "../../shared/api/client";
import { directorThreadStorageKey } from "../../shared/workspaceStorage";
import { Button, Modal } from "../../shared/ui/primitives";
import type { DirectorView } from "../../app/AppNavigation";
import type { EngineNode, EnginePlanRequest } from "./enginePlan";
import { workflowAudio, workflowClip, workflowImage } from "./nodeWorkflow";
import { workflowArtifact } from "./workflowArtifact";
import { DirectorTaskCard } from "./DirectorTaskCard";
import { DirectorComposer, directorModeLabels, type DirectorAttachment, type DirectorMentionHandle, type DirectorMode, type DirectorStrategy } from "./DirectorComposer";
import { directorInputMessage, directorInputReferences, type DirectorInputPart } from "./directorInput";
import { effortLabels, type Effort } from "./ModelTuning";
import "./directorDrawer.css";

export type DirectorResult = NodeWorkflowResult["nodes"][string] & {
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
  continuityEdits?: unknown;
  previsEdits?: unknown;
  assets?: { id: string; label: string; type: string; episode?: string; sheet?: string; nodeId?: string }[];
};
type ExecutionScope = { target?: string; downstream?: boolean; reuseInputs?: boolean; force?: boolean; directorRequireReview?: boolean };
export type DirectorChange = {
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
  nodes?: Record<string, { previousPlan?: boolean; runId?: string; status?: string }>;
  budget: { enabled?: boolean; spentCny?: number; reservedCny?: number; remainingCny?: number | null } };
type ReplyChoice = { label: string; message: string };
type DirectorSource = { id: string; kind: string; title: string; location: string; excerpt: string; nodeId?: string; mediaUrl?: string };
type Proposal = {
  kind: "proposal"; id: string; op: string; diff: Step[]; cost: { status: string; estimatedCny: number | null };
  risks: string[]; affected: { id: string; title: string; agent: string;
    requires?: string[]; defaultSelected?: boolean }[]; manualRun: boolean;
  brief?: ProductionBrief; reply?: string; controlRunId?: string; observation?: Observation;
  expectedPlanVersion: string; risk: "low" | "confirm"; paid?: false; stale?: boolean;
  autoApply?: boolean; autoRun?: boolean; highRisk?: boolean; needsRerun?: { id: string; title: string }[];
};
type Reply = Proposal | { kind: "inspect" | "compare"; target?: string | null; observation?: Observation; versionRunIds?: string[] }
  | { kind: "clarification"; reply: string; brief?: ProductionBrief; modelSuggested?: boolean; choices?: ReplyChoice[] }
  | { kind: "retrieval"; reply: string; sources: DirectorSource[] } | { kind: "blocked"; reply: string };
type CardNode = Pick<EngineNode, "id" | "artifact" | "title" | "source">;
type CardData = { node: CardNode; result?: DirectorResult; active?: boolean; variant?: string; runId?: string };
type ModelOffer = {
  kind: "offer"; id: string; model: string; maxRounds: number; maxCostCny: number | null; message: string;
  directorMode?: Exclude<DirectorMode, "auto">; maxOutputTokens?: number;
  expectedPlanVersion: string; paid: true; stale?: boolean; reasoningEffort?: Effort;
};
type ModelStarted = { kind: "model-running"; actionId: string; model: string; readOnlyResult?: Reply };
type Session = {
  id: string; projectId: string; episodeId: string; mode: "propose" | "execute";
  planVersion: string; pending: (Proposal | ModelOffer)[]; running: string[]; lastEventId: number;
  unresolved: { id: string; state: string }[];
  recent: { seq: number; kind: string; reply?: string; message?: string; messageId?: string; expression?: string;
    choices?: ReplyChoice[]; sources?: DirectorSource[] }[];
  tasks: { runId: string }[];
  presentation?: PresentationEvent[];
  proposals?: { card: Proposal; state: string }[];
};
type AuditEvent = {
  seq: number; kind: string; timestamp: number; message?: string; reply?: string; state?: string;
  op?: string; actionId?: string; costCny?: number; seconds?: number;
};
type Audit = {
  events: AuditEvent[]; next: number; tasks: { runId: string; state: string }[];
  metrics?: { commands: number; confirmations: number; tools: number; directorBudgetCny: number; unpricedRequests?: number };
};
type DirectorNote = { id: string; category: string; text: string; episode?: string | null; updatedAt?: number };
const noteCategoryLabels: Record<string, string> = {
  style: "画风", character: "人物", camera: "机位", pacing: "节奏", avoid: "避坑", general: "通用",
};
type ModelEvent = { kind: "token"; text: string } | { kind: "tool"; tool: string }
  | { kind: "round"; round: number } | { kind: "artifact"; nodeId: string; runId?: string | null; previousPlan?: boolean; node?: CardNode }
  | { kind: "sources"; sources: DirectorSource[] }
  | { kind: "memory"; action?: string; note?: DirectorNote; noteId?: string }
  | { kind: "result"; value: Reply } | { kind: "answer" | "error"; reply: string; expression?: string }
  | { kind: "done" | "interrupted"; state: string } | { kind: "cost"; costCny: number | null };
type EvidenceEvent = Extract<ModelEvent, { kind: "artifact" | "sources" }>;
type PresentationEvent = { seq: number } & (EvidenceEvent
  | { kind: "reply"; messageId: string; input?: string; value: Reply; readOnlyResult?: Reply });
type MessageContent =
  | { type: "user" | "assistant"; text: string; at?: number; modelInput?: string; modelReferences?: DirectorAttachment[]; attachmentNames?: string[];
      choices?: ReplyChoice[]; sources?: DirectorSource[]; expression?: string; actionLabel?: string; actionPlanHash?: string }
  | { type: "offer"; value: ModelOffer; rejected?: boolean }
  | { type: "proposal"; value: Proposal; state?: "applied" | "discarded" | "failed" | "unverified"; note?: string }
  | { type: "task"; runId: string }
  | { type: "cards"; title: string; cards: CardData[]; note?: string };
type Message = { id: string; serverSeq?: number } & MessageContent;

function messageClock(at: number) {
  try {
    return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(at));
  } catch {
    return "";
  }
}

function mergeRecentMessages(messages: Message[], recent: Session["recent"]): Message[] {
  const merged = [...messages];
  const unseen: Message[] = [];
  for (const entry of [...recent].reverse()) {
    const text = entry.message ?? entry.reply;
    if (!text) continue;
    const type = entry.kind === "user" ? "user" : "assistant";
    const id = entry.messageId ? `${type}:${entry.messageId}` : `event:${entry.seq}`;
    const exact = merged.findIndex(message => message.serverSeq === entry.seq || message.id === id || message.id === String(entry.seq));
    let index = exact;
    if (index < 0) {
      for (let candidate = merged.length - 1; candidate >= 0; candidate--) {
        const message = merged[candidate];
        if (message.serverSeq === undefined && !message.id.includes(":") && message.type === type && message.text === text) {
          index = candidate;
          break;
        }
      }
    }
    const restored = { id, type, text, serverSeq: entry.seq, choices: entry.choices, sources: entry.sources,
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
const taskExpressions: Record<string, CharacterState> = {
  pending: "waiting", running: "working", verified: "celebrate", failed: "alerting", "pause-requested": "waiting",
  paused: "waiting", "stop-requested": "waiting", stopped: "idle", "needs-confirmation": "notifying", unverified: "suspicious",
};

function replyExpression(message: Extract<MessageContent, { text: string }>): CharacterState {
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

function directorPost<T>(endpoint: string, body: unknown, signal?: AbortSignal) {
  return readJson<T>("/v1/director/" + endpoint, directorRequest(body, signal));
}

function SourceList({ sources, onOpen }: { sources: DirectorSource[]; onOpen: (id: string) => void }) {
  return <details className="director-sources" open>
    <summary>引用来源 · {sources.length}</summary>
    <ol>{sources.map(source => <li key={source.id}>
      <strong>【{source.id}】{source.title}</strong>
      <small>{source.location}</small>
      <p>{source.excerpt}</p>
      {source.nodeId && <button type="button" onClick={() => onOpen(source.nodeId!)}>打开节点</button>}
      {source.mediaUrl && <a href={source.mediaUrl} target="_blank" rel="noreferrer">查看资产</a>}
    </li>)}</ol>
  </details>;
}

const roleLabels: Record<string, string> = {
  uploaded_script: "上传剧本", screenwriter: "编剧", storyboard_artist: "分镜师",
  character_designer: "人物设计师", scene_designer: "场景设计师", prop_designer: "道具设计师",
  review_board: "审片", post_production: "后期统筹", cinematographer: "摄影指导",
  compliance_officer: "合规审核",
};
const products = Object.assign({}, ...Object.values(catalog.engines).map(engine => engine.products)) as Record<string, { provider: string }>;
const states: Record<string, string> = { ready: "已就绪", blocked: "等待上游", failed: "失败" };
const verdicts: Record<string, string> = { pass: "通过", revise: "需返工", reject: "退回", unverified: "未验证" };
const commands = ["做一个 60 秒公益广告", "查看状态", "查看审片结论"];
const auditLabels: Record<string, string> = {
  user: "用户指令", answer: "小导回复", context: "上下文快照", proposal: "计划差异", confirmation: "确认",
  dispatch: "运行派发", "task-update": "任务进度", "canvas-receipt": "画布回执", tool: "工具调用", artifact: "产物读取",
  memory: "导演备忘", diagnosis: "失败诊断",
  cost: "费用台账", done: "会话动作结束", blocked: "权限拒绝", error: "异常",
};
const runControls = ["pause", "resume", "cancel"];
const availableWhileBusy = [...runControls, "production"];

function redactThreadText(_key: string, value: unknown) {
  if (typeof value !== "string") return value;
  return value.replace(
    /(\bBearer\s+)[A-Za-z0-9._~+/-]{8,}|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AIza[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})|((?:[A-Z][A-Z0-9_]*_)?(?:API[_-]?KEY|ACCESS[_-]?TOKEN|AUTHORIZATION|SECRET[_-]?KEY|PASSWORD)\s*['"]?\s*[:=]\s*['"]?)[^\s'";,}\]]{4,}|(['"]key['"]\s*:\s*['"])[^\s'"]{8,}/gi,
    (_match, bearer, named, channel) => (bearer || named || channel || "") + "[已隐藏]",
  );
}

function readThread(key: string): { messages?: Message[]; modelId?: string; analysisModelId?: string; effort?: Effort; sessionId?: string;
  directorMode?: DirectorMode; draftInput?: DirectorInputPart[]; attachments?: DirectorAttachment[] } {
  try { return JSON.parse(localStorage.getItem(key) ?? "{}", redactThreadText) ?? {}; }
  catch { return {}; }
}

function valueText(value: unknown) {
  if (value === undefined || value === null || value === "") return "未设置";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function downloadDocument(node: CardNode, result: DirectorResult) {
  const file = new Blob([JSON.stringify({ source: result.evidence ?? products[node.artifact]?.provider,
    product: node.artifact, data: result.value }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = node.title.replace(/[<>:"/\\|?*]/g, "-") + ".json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function ResultCard({ card, onOpen }: { card: CardData; onOpen: (id: string) => void }) {
  const { node, result, active, variant } = card;
  const value = result?.value as {
    verdict?: string; effectiveVerdict?: string; status?: string; risk?: string; visualSampleCount?: number;
    findings?: unknown[]; issues?: unknown[]; unchecked?: string[];
  } | undefined;
  const image = workflowImage(result);
  const clip = workflowClip(result)?.video;
  const audio = workflowAudio(result);
  const view = workflowArtifact(result);
  const media = clip || image || audio;
  const review = node.artifact.startsWith("review.") || node.artifact === "compliance.report";
  const agent = result?.evidence?.provider ?? (node.source !== undefined ? "uploaded_script" : products[node.artifact]?.provider);
  const source = agent ? roleLabels[agent.replace("-", "_")] ?? agent : undefined;
  const decision = (value?.effectiveVerdict || value?.verdict)?.trim().toLowerCase();
  const findings = value?.findings ?? value?.issues;
  const status = active ? "执行中" : result ? states[result.status] ?? result.status : "待执行";
  return <article className="director-result">
    <div className="director-card-title">
      <strong>{variant && <span className="director-variant">{variant} </span>}{node.title}</strong>
      <small>{status}</small>
    </div>
    {source && <small>{review ? "审核来源" : "来源"} · {source}{result?.evidence?.model && " · " + result.evidence.model}</small>}
    {clip ? <video controls preload="metadata" src={clip} poster={image} />
      : image ? <img src={image} loading="lazy" alt={node.title} /> : audio ? <audio controls src={audio} /> : null}
    {!!result?.error && <p className="director-error">{result.error}</p>}
    {review && result?.status === "ready" && <div className="director-review">
      {(decision || value?.risk) && <strong>{decision ? verdicts[decision] ?? decision : "风险 · " + value?.risk}</strong>}
      {value?.visualSampleCount !== undefined && <small>抽检 {value.visualSampleCount} 项</small>}
      {Array.isArray(findings) && findings.slice(0, 4).map((row, index) => <p key={index}>{valueText(row)}</p>)}
      {Array.isArray(value?.unchecked) && !!value.unchecked.length && <small>未验证 · {value.unchecked.join("、")}</small>}
    </div>}
    {!media && view?.note && <p>{view.note}</p>}
    {!media && !!view?.rows.length && <details><summary>产物列表 · {view.rows.length}</summary>
      {view.rows.slice(0, 12).map((row, index) => <p key={index}>
        <strong>{row.title}</strong>{row.detail && " · " + row.detail}
      </p>)}
    </details>}
    {result?.status === "ready" && <small className="director-run-meta">
      {result.seconds !== undefined ? `${result.seconds.toFixed(1)} 秒` : "耗时未记录"} ·
      {result.costCny == null ? "费用未核验" : ` ¥${result.costCny.toFixed(2)}`}
      {result.cacheHit ? " · 缓存命中" : ""}
    </small>}
    {!!result?.evidence?.implementations?.length && <details><summary>执行证据</summary>
      <small>{result.evidence.implementations.join("、")}</small>
    </details>}
    <footer>
      <button type="button" onClick={() => onOpen(node.id)}><ExternalLink size={13} />打开节点</button>
      {media && node.artifact !== "episode.master" && <a href={media} download><Download size={13} />下载</a>}
      {!media && result?.status === "ready" && result.value != null && <button type="button" onClick={() => downloadDocument(node, result)}>
        <Download size={13} />下载文档
      </button>}
    </footer>
  </article>;
}

function readPref(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}
function savePref(key: string, value: string | undefined) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch { /* optional */ }
}

const DIRECTOR_MODEL_KEY = "littlecrew.director.modelId";
const DIRECTOR_ANALYSIS_MODEL_KEY = "littlecrew.director.analysisModelId";
const DIRECTOR_EFFORT_KEY = "littlecrew.director.effort";
const DIRECTOR_MODE_KEY = "littlecrew.director.mode";

export type DirectorCanvasPicker = {
  canvasProjects: { id: string; title: string; episodes: { id: string; title: string; code: string }[] }[];
  surfaceCanvasId: string;
  onChooseCanvas: (projectId: string, episodeId: string) => void;
};

export function DirectorDrawer({ host, open, onClose, view, onToggleView, onExpression, title, code, conversationId, nodes, results, activeNodes, busy, runHistory,
  canvasProjects, surfaceCanvasId, onChooseCanvas,
  context, onApply, onOpenNode, onImportScript, selectedId, picking, onPickNode, mentionRef, onMentionActive,
  autoRun = false, onAutoRunChange, replanNotice, onContinueWorkflow }: {
  host: HTMLDivElement | null; open: boolean; onClose?: () => void; view: DirectorView; onToggleView?: () => void;
  onExpression?: (state?: CharacterState) => void;
  title: string; code: string; conversationId: string; nodes: EngineNode[];
  results: Record<string, DirectorResult>; activeNodes?: Set<string>; busy?: boolean; runHistory?: string[];
  context: () => DirectorContext;
  onApply: (change: DirectorChange, expected: DirectorContext) => void | Promise<void>;
  onOpenNode: (id: string) => void; onImportScript: (script?: string, options?: { seriesMode?: boolean }) => void;
  selectedId?: string | null; picking: boolean; onPickNode: (pick?: (node: EngineNode) => void) => void;
  mentionRef: Ref<DirectorMentionHandle>; onMentionActive: (active: boolean) => void;
  autoRun?: boolean; onAutoRunChange?: (next: boolean) => void;
  replanNotice?: { id: string; planHash: string; text: string; target?: string; nextCount: number };
  onContinueWorkflow?: () => void;
} & DirectorCanvasPicker) {
  const storageKey = directorThreadStorageKey(conversationId);
  const [restored] = useState(() => readThread(storageKey));
  const [messages, setMessages] = useState<Message[]>(restored.messages ?? []);
  const [activeTurn, setActiveTurn] = useState<string>();
  const [turnCard, setTurnCard] = useState<{ left: number; top: number; question: string; answer: string }>();
  const [draftInput, setDraftInput] = useState<DirectorInputPart[]>(restored.draftInput ?? []);
  const [thinking, setThinking] = useState(false);
  const [confirming, setConfirming] = useState<string>();
  const [armedHighRisk, setArmedHighRisk] = useState<string>();
  const [nodeSelection, setNodeSelection] = useState<Record<string, string[]>>({});
  const [copied, setCopied] = useState<string>();
  const [models, setModels] = useState<CanvasModelChoice[]>([]);
  const [modelId, setModelId] = useState(() => readPref(DIRECTOR_MODEL_KEY) || restored.modelId || "");
  const [analysisModelId, setAnalysisModelId] = useState(() => readPref(DIRECTOR_ANALYSIS_MODEL_KEY) || restored.analysisModelId || "");
  const [effort, setEffort] = useState<Effort | undefined>(() => (readPref(DIRECTOR_EFFORT_KEY) as Effort) || restored.effort);
  const [attachments, setAttachments] = useState<DirectorAttachment[]>(restored.attachments ?? []);
  const [uploading, setUploading] = useState(false);
  const [mode, setMode] = useState<DirectorMode>(() => {
    const saved = readPref(DIRECTOR_MODE_KEY) as DirectorMode;
    return saved && saved in directorModeLabels ? saved : (restored.directorMode ?? "auto");
  });
  const [strategy, setStrategy] = useState<DirectorStrategy>(() => {
    try {
      const saved = localStorage.getItem("littlecrew.director.strategy");
      return saved === "fast" || saved === "auto" ? saved : "smart";
    } catch { return "smart"; }
  });
  const session = useRef<Session | undefined>(undefined);
  const sessionId = useRef(restored.sessionId);
  const [review, setReview] = useState<Proposal | ModelOffer>();
  const [reviewTwice, setReviewTwice] = useState(false);
  const [audit, setAudit] = useState<Audit>();
  const [auditError, setAuditError] = useState("");
  const [notesOpen, setNotesOpen] = useState(false);
  const [notes, setNotes] = useState<DirectorNote[]>([]);
  const [notesError, setNotesError] = useState("");
  const [noteDraft, setNoteDraft] = useState("");
  const [noteCategory, setNoteCategory] = useState("general");
  const [noteBusy, setNoteBusy] = useState(false);
  const [stream, setStream] = useState<{ sessionId: string; actionId: string; after: number; input: string }>();
  const cursor = useRef<{ actionId: string; seq: number } | undefined>(undefined);
  const [sessionReady, setSessionReady] = useState(false);
  const [initialError, setInitialError] = useState("");
  const [thinkingStage, setThinkingStage] = useState("正在读取画布…");
  const [draftReply, setDraftReply] = useState("");
  const [modelActivity, setModelActivity] = useState<CharacterState>("thinking");
  const [taskActivity, setTaskActivity] = useState<{ runId: string; state: string }>();
  const query = useRef<AbortController | undefined>(undefined);
  const list = useRef<HTMLDivElement>(null);
  const lastReplanId = useRef("");
  const canvasMenuId = useId();
  const canvasMenu = useRef<HTMLDivElement>(null);
  const latest = useRef({ context, nodes, results, activeNodes, runHistory });
  latest.current = { context, nodes, results, activeNodes, runHistory };

  const last = messages.at(-1);
  let expression: CharacterState = "listening";
  if (uploading) expression = "uploading";
  else if (confirming) expression = "working";
  else if (thinking) expression = draftReply ? "writing" : modelActivity;
  else if (initialError) expression = "alerting";
  else if (draftInput.length) expression = "listening";
  else if (last?.type === "assistant") expression = replyExpression(last);
  else if (last?.type === "offer" || last?.type === "proposal" && !last.state) expression = "notifying";
  else if (last?.type === "proposal" && last.state === "failed") expression = "alerting";
  else if (last?.type === "task") expression = taskActivity?.runId === last.runId ? taskExpressions[taskActivity.state] ?? "idle" : "waiting";
  else if (activeNodes?.size) expression = "working";

  useEffect(() => { onExpression?.(expression); }, [onExpression, expression]);

  useEffect(() => () => query.current?.abort(), []);
  useEffect(() => {
    if (!replanNotice || lastReplanId.current === replanNotice.id) return;
    lastReplanId.current = replanNotice.id;
    push({
      type: "assistant",
      text: autoRun
        ? `${replanNotice.text} 已开启免确认，正在自动继续运行后续节点。`
        : `${replanNotice.text} 可点击下方按钮继续运行后续节点。`,
      ...(!autoRun && replanNotice.nextCount > 0 ? {
        actionLabel: "继续运行后续节点",
        actionPlanHash: replanNotice.planHash,
      } : {}),
    }, `replan:${replanNotice.id}`);
  }, [replanNotice, autoRun]);

  useEffect(() => {
    if (!open) return;
    let controller: AbortController | undefined;
    function refreshModels() {
      controller?.abort();
      const next = new AbortController();
      controller = next;
      void readJson<{ models: CanvasModelChoice[] }>("/v1/director/models", { cache: "no-store", signal: next.signal })
        .then(({ models }) => {
          if (next.signal.aborted) return;
          setModels(models);
          setModelId(previous => models.some(model => model.id === previous) ? previous
            : models.find(model => model.directorDefaults?.includes("orchestration"))?.id
              ?? models.find(model => model.directorDefaults?.includes("chat"))?.id
              ?? models[0]?.id ?? "");
          setAnalysisModelId(previous => models.some(model => model.id === previous) ? previous
            : models.find(model => model.directorDefaults?.includes("analysis"))?.id ?? models[0]?.id ?? "");
        }, () => { /* Keep the last available models if configuration is unavailable. */ });
    }
    function refreshFromTab(event: StorageEvent) {
      if (event.key === modelCatalogRevisionKey) refreshModels();
    }
    refreshModels();
    window.addEventListener(modelCatalogRevisionKey, refreshModels);
    window.addEventListener("storage", refreshFromTab);
    return () => {
      controller?.abort();
      window.removeEventListener(modelCatalogRevisionKey, refreshModels);
      window.removeEventListener("storage", refreshFromTab);
    };
  }, [open]);
  useEffect(() => {
    const recent = messages.filter(message => message.type !== "cards").slice(-40);
    try {
      localStorage.setItem(storageKey, JSON.stringify({ messages: recent, modelId, analysisModelId, effort,
        directorMode: mode, sessionId: sessionId.current, draftInput, attachments }, redactThreadText));
    }
    catch { /* Server-side history still permits resuming the existing session. */ }
  }, [messages, modelId, analysisModelId, effort, mode, sessionReady, storageKey, draftInput, attachments]);

  useEffect(() => {
    if (!replanNotice || lastReplanId.current === replanNotice.id) return;
    lastReplanId.current = replanNotice.id;
    push({
      type: "assistant",
      text: autoRun
        ? `${replanNotice.text} 已开启免确认，正在自动继续运行后续节点。`
        : `${replanNotice.text} 可点击下方按钮继续运行后续节点。`,
      ...(!autoRun && replanNotice.nextCount > 0 ? {
        actionLabel: "继续运行后续节点",
        actionPlanHash: replanNotice.planHash,
      } : {}),
    }, `replan:${replanNotice.id}`);
  }, [replanNotice, autoRun]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    void openSession(controller.signal);
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!replanNotice || lastReplanId.current === replanNotice.id) return;
    lastReplanId.current = replanNotice.id;
    push({
      type: "assistant",
      text: autoRun
        ? `${replanNotice.text} 已开启免确认，正在自动继续运行后续节点。`
        : `${replanNotice.text} 可点击下方按钮继续运行后续节点。`,
      ...(!autoRun && replanNotice.nextCount > 0 ? {
        actionLabel: "继续运行后续节点",
        actionPlanHash: replanNotice.planHash,
      } : {}),
    }, `replan:${replanNotice.id}`);
  }, [replanNotice, autoRun]);

  useEffect(() => {
    if (!open) return;
    list.current?.scrollTo({ top: list.current.scrollHeight, behavior: "instant" });
  }, [open, view, messages, thinking, confirming, thinkingStage, draftReply]);

  function push(message: MessageContent, id: string = crypto.randomUUID(), serverSeq?: number) {
    const timed: MessageContent = (message.type === "user" || message.type === "assistant") && message.at === undefined
      ? { ...message, at: Date.now() } : message;
    setMessages(previous => {
      const existing = previous.findIndex(entry => entry.id === id);
      const entry = { id, ...timed, serverSeq };
      if (existing >= 0 && (serverSeq === undefined || previous[existing].serverSeq !== undefined)) return previous;
      const list = existing < 0 ? [...previous] : previous.filter(item => item.id !== id);
      const next = serverSeq === undefined ? -1 : list.findIndex(item => (item.serverSeq ?? 0) > serverSeq);
      list.splice(next < 0 ? list.length : next, 0, entry);
      return list;
    });
  }

  async function syncSession(snapshot: DirectorContext, signal?: AbortSignal) {
    const projectId = snapshot.seriesKey ?? conversationId;
    const episodeId = snapshot.request.episodeId;
    const current = session.current;
    const matching = current?.projectId === projectId && current.episodeId === episodeId ? current : undefined;
    const refreshed = await directorPost<Session>("session", {
      sessionId: matching?.id, projectId, episodeId, mode: "propose", context: snapshot,
      expectedPlanVersion: matching?.planVersion,
    }, signal);
    session.current = refreshed;
    sessionId.current = refreshed.id;
    return refreshed;
  }

  function restoreCards(current: Session) {
    setMessages(previous => {
      const known = new Set(previous.map(message => message.id));
      const pending = new Map(current.pending.map(card => [card.id, card]));
      const unresolved = new Set(current.unresolved.map(action => action.id));
      const replayed = new Map((current.proposals ?? []).map(({ card, state }) => [card.id, {
        id: card.id, type: "proposal", value: card,
        state: state === "applied" || state === "submitted" ? "applied"
          : state === "apply-failed" || state === "failed" ? "failed"
            : state === "rejected" ? "discarded" : "unverified",
        note: state === "submitted" ? "任务已提交" : undefined,
      } as Message]));
      const prior: Message[] = previous.map(message => {
        const replay = replayed.get(message.id);
        if (replay && message.type === "proposal" && !message.state) return replay;
        if (message.type === "proposal" && !message.state) {
          const card = pending.get(message.id);
          return card?.kind === "proposal" ? { ...message, value: card }
            : unresolved.has(message.id) ? { ...message, state: "unverified", note: "画布回执待核对。" }
              : { ...message, state: "discarded", note: "请在会话审计中查看处理结果。" };
        }
        if (message.type === "offer" && !message.rejected) {
          const card = pending.get(message.id);
          return card?.kind === "offer" ? { ...message, value: card } : { ...message, rejected: true };
        }
        return message;
      });
      return [...mergeRecentMessages(prior, current.recent), ...current.pending.filter(card => !known.has(card.id)).map((card): Message => {
        const isOffer = card.kind === "offer" || !("op" in card);
        return isOffer ? { id: card.id, type: "offer", value: card as ModelOffer }
          : { id: card.id, type: "proposal", value: card as Proposal };
      }),
      ...[...replayed.values()].filter(message => !known.has(message.id)),
      ...current.tasks.filter(task => !prior.some(message => message.type === "task" && message.runId === task.runId))
        .map((task): Message => ({ id: `task-${task.runId}`, type: "task", runId: task.runId }))];
    });
  }

  async function restoreEvidence(current: Session, signal: AbortSignal) {
    await Promise.all((current.presentation ?? []).map(async event => {
      if (event.kind === "reply") {
        await acceptReply(event.readOnlyResult ?? event.value, event.input ?? "", signal, false, [],
          `assistant:${event.messageId}`, event.seq);
      } else {
        await acceptEvidence(event, current.id, event.seq, signal);
      }
    }));
  }

  async function acceptEvidence(event: EvidenceEvent, sessionId: string, seq: number, signal?: AbortSignal) {
    if (signal?.aborted || session.current?.id !== sessionId) return;
    const id = `event:${seq}`;
    if (event.kind === "sources") {
      push({ type: "assistant", text: "这次分析参考了以下资料。", sources: event.sources }, id, seq);
      return;
    }
    const node = event.node ?? latest.current.nodes.find(item => item.id === event.nodeId);
    if (!event.runId || !node) return;
    const runId = event.runId;
    try {
      const record = await readJson<{ result?: { nodes: Record<string, DirectorResult> } }>(
        "/v1/runs/" + encodeURIComponent(runId), { signal });
      const result = record.result?.nodes[node.id];
      if (result && !signal?.aborted && session.current?.id === sessionId) {
        push({ type: "cards", title: node.title, cards: [{ node, result, runId,
          variant: event.previousPlan ? "上一版" : undefined }] }, id, seq);
      }
    } catch { /* The audit keeps the run reference if its result is unavailable. */ }
  }

  async function openSession(signal: AbortSignal) {
    try {
      const snapshot = latest.current.context();
      let saved = session.current;
      if (sessionId.current) {
        const response = await fetch(`/v1/director/${encodeURIComponent(sessionId.current)}/state`, { signal });
        if (response.ok) saved = await response.json() as Session;
        else if (response.status === 404) saved = undefined;
        else throw new Error("暂时无法读取小导会话。");
      }
      session.current = saved;
      const current = await syncSession(snapshot, signal);
      if (signal.aborted) return;
      try { localStorage.setItem(storageKey, JSON.stringify({
        ...readThread(storageKey), sessionId: current.id,
      })); } catch { /* The drawer remains usable for this session. */ }
      setSessionReady(true);
      setInitialError("");
      restoreCards(current);
      void restoreEvidence(current, signal);
      if (current.unresolved.length) setInitialError("有操作等待核对结果，可打开会话审计查看。");
      if (current.running.length) {
        setThinking(true);
        setStream(previous => previous ?? { sessionId: current.id, actionId: current.running[0], after: 0, input: "" });
      }
    } catch (error) {
      if (!signal.aborted) setInitialError(error instanceof Error ? error.message : "小导会话暂时不可用。");
    }
  }

  async function requestMessage(input: string, requestId: string, signal: AbortSignal, controlRunId?: string, useModel = false,
    references: DirectorAttachment[] = []) {
    const snapshot = latest.current.context();
    const current = await syncSession(snapshot, signal);
    const preferModel = Boolean((modelId || analysisModelId) && !useModel && !controlRunId);
    const response = await directorPost<Reply | ModelOffer | ModelStarted>(`${current.id}/message`, {
      message: input, expectedPlanVersion: current.planVersion, idempotencyKey: requestId,
      directorMode: controlRunId ? "orchestration" : mode, directorStrategy: strategy,
      runId: controlRunId, useModel, preferModel, modelId: (useModel || preferModel) && modelId ? modelId : undefined,
      chatModelId: modelId || undefined, analysisModelId: analysisModelId || undefined,
      reasoningEffort: (useModel || preferModel) && modelId && effort ? effort : undefined, attachments: references,
    }, signal);
    if (response.kind === "model-running") {
      if (response.readOnlyResult) await acceptReply(response.readOnlyResult, input, signal, false, references, `assistant:${requestId}`);
      setThinkingStage(`${response.model} 正在回复…`);
      setStream({ sessionId: current.id, actionId: response.actionId, after: current.lastEventId, input });
      return true;
    }
    if (response.kind === "offer") {
      setMessages(previous => [...previous, { id: response.id, type: "offer", value: response }]);
      return false;
    }
    await acceptReply(response, input, signal, !useModel && strategy !== "fast", references, `assistant:${requestId}`);
    return false;
  }

  async function addFiles(files: File[]) {
    if (!files.length || uploading) return;
    const available = 6 - attachments.length - directorInputReferences(draftInput).length;
    if (available <= 0) {
      attachmentLimit();
      return;
    }
    setUploading(true);
    const added: DirectorAttachment[] = [];
    for (const file of files.slice(0, available)) {
      const name = (file.name || "剪贴板素材").slice(0, 128);
      try {
        if (file.type.startsWith("image/")) added.push({ kind: "image", name, url: (await uploadWorkflowFrame(file)).frame });
        else if (file.type.startsWith("video/")) added.push({ kind: "video", name, url: (await uploadWorkflowVideo(file)).video });
        else if (file.type.startsWith("audio/") || /\.wav$/i.test(name)) added.push({ kind: "audio", name, url: (await uploadWorkflowAudio(file)).audio });
        else if (/\.(txt|md)$/i.test(name) && file.size <= 1_200_000) {
          const text = (await file.text()).trim();
          if (!text) throw new Error("文本素材为空。");
          if (text.length > 300_000) throw new Error("单次最多支持 300000 字，请先拆成多批导入。");
          const episodeHeadings = text.match(/(?:^|\n)[ \t]*(?:#{1,6}[ \t]+)?(?:\[(?:第[ \t]*[0-9零〇一二两三四五六七八九十百]+[ \t]*集|E\d{1,3})\]|(?:第[ \t]*[0-9零〇一二两三四五六七八九十百]+[ \t]*集|E\d{1,3})(?=$|[ \t：:、.．—-]))/gim);
          if (text.length > 12_000 || (episodeHeadings && episodeHeadings.length >= 2)) {
            onImportScript(text, { seriesMode: true });
            push({ type: "assistant", text: `${name} 检测到较长或多集剧本（${text.length} 字），已自动打开「系列分集」窗口并预填全文，预览分集后即可批量创建画布。` });
            continue;
          }
          added.push({ kind: "text", name, text });
        } else throw new Error("支持 TXT、Markdown、图片、视频和 WAV 音频。");
      } catch (error) {
        push({ type: "assistant", text: name + " · " + (error instanceof Error ? error.message : "素材添加失败。") });
      }
    }
    setAttachments(previous => [...previous, ...added].slice(0, 6));
    setUploading(false);
  }

  function attachmentLimit() {
    push({ type: "assistant", text: "每条消息最多添加 6 项素材。" });
  }

  async function send(value?: string, controlRunId?: string, forceModel = false,
    references = value === undefined ? [...attachments, ...directorInputReferences(draftInput)] : []) {
    const doc = references.find(attachment => attachment.kind === "text");
    const input = (value === undefined ? directorInputMessage(draftInput) : value.trim())
      || (doc ? "编排" : references.length ? "查看本次添加的素材" : "");
    if (!input || query.current || thinking || uploading || confirming || !sessionReady) return;
    if (input.length > 12100) {
      push({ type: "assistant", text: "消息最多 12100 字，请缩短后再发送。" });
      return;
    }
    setThinkingStage(forceModel ? "正在准备模型请求…" : "正在读取画布…");
    setModelActivity(forceModel ? "thinking" : "reading");
    setThinking(true);
    const controller = new AbortController();
    query.current = controller;
    const requestId = crypto.randomUUID();
    if (!forceModel) push({ type: "user", text: input, attachmentNames: references.filter(item => item.kind !== "node").map(item => item.name) },
      `user:${requestId}`);
    if (value === undefined) { setDraftInput([]); setAttachments([]); }
    let streaming = false;
    try {
      streaming = await requestMessage(input, requestId, controller.signal, controlRunId, forceModel, references);
    } catch (error) {
      if (!controller.signal.aborted) push({ type: "assistant", text: error instanceof Error ? error.message : "小导暂时无法生成计划。" },
        `assistant:${requestId}`);
    } finally {
      if (query.current === controller) query.current = undefined;
      if (!streaming) setThinking(false);
    }
  }

  async function acceptReply(response: Reply, input: string, signal: AbortSignal, canUseModel = true,
    references: DirectorAttachment[] = [], messageId?: string, seq?: number) {
    if (response.kind === "retrieval") {
      push({ type: "assistant", text: response.reply, sources: response.sources }, messageId, seq);
      return;
    }
    if (response.kind === "clarification" || response.kind === "blocked") {
      const modelSuggested = response.kind === "clarification" && canUseModel && response.modelSuggested === true;
      push({ type: "assistant", text: response.reply,
        choices: response.kind === "clarification" ? response.choices : undefined,
        expression: response.kind === "blocked" ? "refusing" : undefined,
        modelInput: modelSuggested ? input : undefined,
        modelReferences: modelSuggested ? references.filter(item => item.kind === "node") : undefined }, messageId, seq);
      return;
    }
    if (response.kind === "proposal") {
      setMessages(previous => previous.some(entry => entry.id === response.id) ? previous
        : [...previous, { id: response.id, type: "proposal", value: response }]);
      // 用户已经明确说“运行/继续运行/跑白模”，或已开启“免确认”且非高风险操作时直接确认应用；
      // 高风险操作仍保留手动确认。
      if (response.autoRun || (autoRun && !response.highRisk)) window.setTimeout(() => {
        void resolveCard(response, true, { automatic: true, selectedNodeIds: selectedNodes(response) });
      }, 0);
      return;
    }
    const current = latest.current;
    const matching = current.nodes.filter(node => !response.target || node.id === response.target);
    if (response.kind === "compare") {
      const node = response.target ? matching[0] : undefined;
      if (!node) {
        push({ type: "assistant", text: "先打开一个节点，再对比该节点已运行的两个版本。" }, messageId, seq);
        return;
      }
      const versions = await Promise.all((response.versionRunIds ?? current.runHistory ?? []).slice(0, 12).map(async runId => {
        try {
          const record = await readJson<{ result?: { nodes: Record<string, DirectorResult> } }>("/v1/runs/" + encodeURIComponent(runId), { signal });
          return record.result?.nodes[node.id];
        } catch { return undefined; }
      }));
      if (signal.aborted) return;
      const completed = versions.filter((result): result is DirectorResult => !!result && result.status === "ready" && !result.cacheHit);
      push({ type: "cards", title: "版本对比", cards: completed.slice(0, 2).reverse()
        .map((result, index) => ({ node, result, variant: index === 0 ? "A" : "B" })),
        note: completed.length < 2 ? "已有的独立运行版本少于两个。修改参数后重跑该节点，即可对比新的版本。" : undefined }, messageId, seq);
      return;
    }
    let rows = matching;
    let emptyNote: string | undefined;
    if (!response.target && /审片|合规|验收|未验证/.test(input)) {
      rows = rows.filter(node => node.artifact.startsWith("review.") || node.artifact === "compliance.report");
      emptyNote = "这集暂时没有对应的审片或合规节点。";
    } else if (!response.target && /失败/.test(input)) {
      rows = rows.filter(node => current.results[node.id]?.status === "failed");
      emptyNote = "当前画布没有失败节点。";
    } else if (!response.target && /未完成|没完成|没做完|还没做|待执行/.test(input)) {
      rows = rows.filter(node => current.results[node.id]?.status !== "ready" || current.activeNodes?.has(node.id));
      emptyNote = "当前画布没有待完成的节点。";
    } else if (!response.target && /完成了哪|哪些(?:节点)?(?:已经|已)完成/.test(input)) {
      rows = rows.filter(node => current.results[node.id]?.status === "ready" && !current.activeNodes?.has(node.id));
      emptyNote = "当前画布还没有已完成的节点。";
    }
    const sorted = [...rows].sort((a, b) => Number(!!current.activeNodes?.has(b.id)) - Number(!!current.activeNodes?.has(a.id))
      || Number(current.results[b.id]?.status === "failed") - Number(current.results[a.id]?.status === "failed"));
    const observation = response.observation;
    const progress = observation && (observation.nodeCount
      ? `这集有 ${observation.nodeCount} 个节点，${observation.readyCount ?? 0} 个已完成。`
      : "这集的画布还没有节点。发来剧本或故事梗概，就可以开始编排。");
    const notes = [
      !response.target && progress,
      Boolean(observation?.retainedCount) && `另有 ${observation?.retainedCount} 个节点保留了上一版产物。`,
      /预算|费用|成本/.test(input) && observation?.budget.enabled && observation.budget.remainingCny != null &&
        `出图预算可用 ¥${observation.budget.remainingCny}`,
      !sorted.length && !!observation?.nodeCount && emptyNote,
      sorted.length > 24 && `共 ${sorted.length} 个匹配节点，显示前 24 个。可按镜号或节点名称查询。`,
    ].filter(Boolean).join(" ");
    const displayed = sorted.slice(0, 24);
    const oldRuns = new Set(displayed.flatMap(node => {
      const record = observation?.nodes?.[node.id];
      return record?.runId ? [record.runId] : [];
    }));
    const previousResults = new Map(await Promise.all([...oldRuns].map(async runId => {
      try {
        const record = await readJson<{ result?: { nodes: Record<string, DirectorResult> } }>(
          "/v1/runs/" + encodeURIComponent(runId), { signal });
        return [runId, record.result?.nodes] as const;
      } catch { return [runId, undefined] as const; }
    })));
    if (signal.aborted) return;
    push({ type: "cards", title: response.target ? sorted[0]?.title ?? "节点详情" : "本集工作进度",
      cards: displayed.map(node => {
        const record = observation?.nodes?.[node.id];
        const runId = record?.runId;
        const result = runId ? previousResults.get(runId)?.[node.id] : undefined;
        return { node, result: result ?? current.results[node.id], active: current.activeNodes?.has(node.id),
          ...(result ? { variant: record?.previousPlan ? "上一版" : undefined, runId } : {}) };
      }),
      note: notes || undefined }, messageId, seq);
  }

  useEffect(() => {
    if (!open || !stream) return;
    const controller = new AbortController();
    const after = cursor.current?.actionId === stream.actionId ? cursor.current.seq : stream.after;
    if (after === stream.after) setDraftReply("");
    const source = new EventSource(`/v1/director/${stream.sessionId}/events?after=${after}`);
    source.onmessage = event => {
      const value = JSON.parse(event.data) as ModelEvent & { actionId?: string };
      if (value.actionId !== stream.actionId) return;
      cursor.current = { actionId: stream.actionId, seq: Number(event.lastEventId) };
      if (value.kind === "token") setDraftReply(text => text + value.text);
      if (value.kind === "round") { setThinkingStage(`正在分析 · 第 ${value.round} 轮`); setModelActivity("thinking"); }
      if (value.kind === "tool") {
        setDraftReply("");
        const reading = value.tool.startsWith("read_") || value.tool.startsWith("search_");
        setModelActivity(reading ? "reading" : "working");
        const labels: Record<string, string> = {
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
        };
        setThinkingStage(labels[value.tool] ?? "正在校验工具参数和计划…");
      }
      if (value.kind === "sources" || value.kind === "artifact") {
        void acceptEvidence(value, stream.sessionId, Number(event.lastEventId));
      }
      if (value.kind === "memory") {
        const text = value.action === "remove"
          ? "已移除一条导演备忘录。"
          : value.note ? `已记入导演备忘录（${noteCategoryLabels[value.note.category] ?? value.note.category}）：${value.note.text}` : "";
        if (text) push({ type: "assistant", text }, `event:${event.lastEventId}`);
        if (notesOpen) void readNotes();
      }
      if (value.kind === "answer" || value.kind === "error") push({ type: "assistant", text: value.reply,
        expression: value.kind === "error" ? "alerting" : value.expression }, `event:${event.lastEventId}`);
      if (value.kind === "result") void acceptReply(value.value, stream.input, controller.signal, false);
      if (value.kind === "done" || value.kind === "interrupted") {
        source.close();
        setDraftReply("");
        setStream(undefined);
        setThinking(false);
      }
    };
    source.onerror = () => setThinkingStage("正在重连分析进度…");
    return () => { source.close(); controller.abort(); };
  }, [open, stream]);

  async function stop() {
    if (!stream) {
      query.current?.abort();
      return;
    }
    try {
      await directorPost(`${stream.sessionId}/message`, { stopActionId: stream.actionId });
      setThinkingStage("正在停止后续分析…");
    } catch (error) {
      push({ type: "assistant", text: error instanceof Error ? error.message : "停止请求失败。" });
    }
  }

  function mark(id: string, state: "applied" | "discarded" | "failed" | "unverified", note?: string) {
    setMessages(previous => previous.map(entry => entry.id === id && entry.type === "proposal" ? { ...entry, state, note } : entry));
  }

  async function applyChange(sessionId: string, proposal: Proposal, change: DirectorChange, snapshot: DirectorContext) {
    let note: string | undefined;
    try {
      await onApply(change, snapshot);
    } catch (error) {
      note = error instanceof Error ? error.message : "工作台应用失败。";
    }
    const decision = note ? "apply-failed" : "applied";
    try {
      const receipt = await directorPost<{ planVersion?: string }>(`${sessionId}/confirm`, {
        decision, actionId: proposal.id, idempotencyKey: proposal.id, note, context: latest.current.context(),
      });
      if (receipt.planVersion && session.current?.id === sessionId) {
        session.current = { ...session.current, planVersion: receipt.planVersion };
      }
    } catch (error) {
      push({ type: "assistant", text: error instanceof Error ? error.message : "审计回执暂时不可用。" });
      mark(proposal.id, note ? "failed" : "unverified", note ?? "画布回执待核对。");
      if (!runControls.includes(change.op)) for (const runId of change.runIds ?? (change.runId ? [change.runId] : [])) {
        push({ type: "task", runId }, `task-${runId}`);
      }
      return;
    }
    mark(proposal.id, note ? "failed" : "applied", note ?? (change.handoff ? "已转到工作台确认" : change.runId && !runControls.includes(change.op)
      ? "任务已提交" : "已应用"));
    if (change.runId && !runControls.includes(change.op)) push({ type: "task", runId: change.runId }, `task-${change.runId}`);
    if (!note && proposal.needsRerun?.length) {
      push({ type: "assistant", text: "已应用。以下节点需要重跑才生效："
        + proposal.needsRerun.map(item => item.title).join("、")
        + "。要我现在提交重跑提案吗？" });
    }
    if (!note && change.queuedRunCount) {
      push({ type: "assistant", text: `还有 ${change.queuedRunCount} 个节点已排队，会在当前任务结束后自动依次运行。` });
    }
  }

  function selectedNodes(proposal: Proposal): string[] {
    const explicit = nodeSelection[proposal.id];
    if (explicit) return explicit;
    const affected = proposal.affected ?? [];
    const byId = new Map(affected.map(item => [item.id, item]));
    const defaults = affected.filter(item => item.defaultSelected).map(item => item.id);
    const seed = defaults.length ? defaults : affected.map(item => item.id);
    const closed = new Set(seed);
    let added = true;
    while (added) {
      added = false;
      for (const id of [...closed]) {
        for (const req of byId.get(id)?.requires ?? []) {
          if (!closed.has(req)) {
            closed.add(req);
            added = true;
          }
        }
      }
    }
    return affected.filter(item => closed.has(item.id)).map(item => item.id);
  }

  function toggleNode(proposal: Proposal, id: string) {
    const current = new Set(selectedNodes(proposal));
    const affected = proposal.affected ?? [];
    const byId = new Map(affected.map(entry => [entry.id, entry]));
    if (current.has(id)) {
      const removed = new Set([id]);
      let propagated = true;
      while (propagated) {
        propagated = false;
        for (const entry of affected) {
          if (!removed.has(entry.id) && (entry.requires ?? []).some(req => removed.has(req))) {
            removed.add(entry.id);
            propagated = true;
          }
        }
      }
      for (const drop of removed) current.delete(drop);
    } else {
      const queue = [id];
      while (queue.length) {
        const nextId = queue.pop()!;
        if (current.has(nextId)) continue;
        current.add(nextId);
        for (const req of byId.get(nextId)?.requires ?? []) {
          if (!current.has(req)) queue.push(req);
        }
      }
    }
    const next = affected.filter(entry => current.has(entry.id)).map(entry => entry.id);
    setNodeSelection(previous => ({ ...previous, [proposal.id]: next }));
  }

  async function resolveCard(card: Proposal | ModelOffer, approve: boolean,
    options?: { automatic?: boolean; selectedNodeIds?: string[] }) {
    const automatic = options?.automatic === true;
    if (confirming || (!automatic && approve && card.kind === "proposal" && busy && !availableWhileBusy.includes(card.op))) return;
    setConfirming(card.id);
    try {
      const snapshot = latest.current.context();
      const current = await syncSession(snapshot);
      if (approve && current.planVersion !== card.expectedPlanVersion) {
        restoreCards(current);
        throw new Error("画布已更新，请在当前版本重新提出。");
      }
      const value = await directorPost<DirectorChange>(`${current.id}/confirm`, {
        actionId: card.id, decision: approve ? "approve" : "reject", idempotencyKey: card.id,
        expectedPlanVersion: card.expectedPlanVersion,
        ...(approve && options?.selectedNodeIds !== undefined ? { selectedNodeIds: options.selectedNodeIds } : {}),
      });
      setReview(undefined);
      if (card.kind === "offer") {
        setMessages(previous => previous.filter(entry => entry.id !== card.id));
        if (approve) {
          setThinkingStage("正在读取项目快照…");
          setThinking(true);
          setStream({ sessionId: current.id, actionId: card.id, after: current.lastEventId, input: card.message });
        }
      } else if (approve) {
        await applyChange(current.id, card, value, card.controlRunId ? { ...snapshot, runId: card.controlRunId } : snapshot);
      } else mark(card.id, "discarded", "已拒绝");
    } catch (error) {
      setReview(undefined);
      push({ type: "assistant", text: error instanceof Error ? error.message : "确认失败，请查看会话状态。" });
    } finally {
      setConfirming(undefined);
    }
  }

  function openReview(card: Proposal | ModelOffer) {
    setReviewTwice(false);
    setReview(card);
  }

  async function readAudit(after = 0) {
    if (!session.current) return;
    setAuditError("");
    try {
      const result = await readJson<Audit>(`/v1/director/${session.current.id}/audit?after=${after}`);
      setAudit(previous => ({ ...result, events: after && previous ? [...previous.events, ...result.events] : result.events }));
    } catch (error) {
      setAuditError(error instanceof Error ? error.message : "审计记录暂时不可用。");
    }
  }

  async function readNotes() {
    if (!session.current) return;
    setNotesError("");
    try {
      const result = await readJson<{ notes: DirectorNote[] }>(`/v1/director/${session.current.id}/notes`);
      setNotes(result.notes ?? []);
    } catch (error) {
      setNotesError(error instanceof Error ? error.message : "备忘录暂时不可用。");
    }
  }

  async function mutateNote(payload: { action: "add"; text: string; category: string } | { action: "remove"; noteId: string }) {
    if (!session.current || noteBusy) return;
    setNoteBusy(true);
    setNotesError("");
    try {
      const result = await directorPost<{ notes: DirectorNote[] }>(`${session.current.id}/notes`, payload);
      setNotes(result.notes ?? []);
      if (payload.action === "add") setNoteDraft("");
    } catch (error) {
      setNotesError(error instanceof Error ? error.message : "备忘录操作失败。");
    } finally {
      setNoteBusy(false);
    }
  }

  function messagePreview(message: Message) {
    if (message.type === "user" || message.type === "assistant") return message.text;
    if (message.type === "proposal") return message.value.reply || "计划差异";
    if (message.type === "offer") return "费用确认";
    if (message.type === "cards") return message.title;
    return "运行任务";
  }

  const userTurns = messages.filter((message): message is Message & { type: "user"; text: string } => message.type === "user");

  function turnPreview(message: Message) {
    let question = "";
    let answer = "";
    const index = messages.indexOf(message);
    let start = index;
    while (start >= 0 && messages[start].type !== "user") start -= 1;
    if (start >= 0) {
      const user = messages[start];
      if (user.type === "user") question = user.text;
      const response = messages.slice(start + 1).find(entry => entry.type !== "user" && messagePreview(entry));
      if (response) answer = messagePreview(response);
    }
    if (!question) question = messagePreview(message);
    return { question: question.slice(0, 80), answer: answer.slice(0, 220) };
  }

  function jumpToMessage(id: string) {
    document.getElementById("director-msg-" + id)?.scrollIntoView({ block: "start", behavior: "smooth" });
    setActiveTurn(id);
  }

  function jumpToNearestTurn(event: ReactMouseEvent<HTMLElement>) {
    const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLElement>("button[data-message-id]"));
    if (!buttons.length) return;
    let best = buttons[0];
    let distance = Infinity;
    for (const button of buttons) {
      const rect = button.getBoundingClientRect();
      const delta = Math.abs(rect.top + rect.height / 2 - event.clientY);
      if (delta < distance) { distance = delta; best = button; }
    }
    const id = best.dataset.messageId;
    if (id) jumpToMessage(id);
  }

  useEffect(() => {
    const node = list.current;
    if (!node) return;
    const update = () => {
      const turns = Array.from(node.querySelectorAll<HTMLElement>("[data-turn-user]"));
      if (!turns.length) { setActiveTurn(undefined); return; }
      const top = node.scrollTop + 32;
      let active = turns[0].dataset.turnUser;
      for (const turn of turns) if (turn.offsetTop <= top) active = turn.dataset.turnUser;
      setActiveTurn(active);
    };
    update();
    node.addEventListener("scroll", update, { passive: true });
    const observer = new MutationObserver(update);
    observer.observe(node, { childList: true, subtree: true });
    return () => { node.removeEventListener("scroll", update); observer.disconnect(); };
  }, [messages.length]);

  const compact = view === "compact";
  const projectLabel = <>
    <button type="button" id="director-canvas-selector" className="director-project" aria-label={`选择对话画布，当前 ${title} ${code}`}
      aria-haspopup="dialog" popoverTarget={canvasMenuId} disabled={!canvasProjects.some(project => project.episodes.length)}
      onClick={event => {
        const bounds = event.currentTarget.getBoundingClientRect();
        const menu = canvasMenu.current;
        if (!menu) return;
        const width = Math.min(308, innerWidth - 24);
        const spaceBelow = innerHeight - bounds.bottom;
        const above = spaceBelow < 240 && bounds.top > spaceBelow;
        menu.style.left = Math.max(12, Math.min(bounds.left, innerWidth - width - 12)) + "px";
        menu.style.top = above ? "auto" : bounds.bottom + 6 + "px";
        menu.style.bottom = above ? innerHeight - bounds.top + 6 + "px" : "auto";
        menu.style.maxHeight = Math.min(360, (above ? bounds.top : spaceBelow) - 18) + "px";
      }}>
      <Clapperboard size={15} aria-hidden="true" /><span title={title}>{title}</span><b>{code}</b><ChevronDown size={13} aria-hidden="true" />
    </button>
    <div className="director-canvas-popover" id={canvasMenuId} popover="auto" ref={canvasMenu}
      role="dialog" aria-label="选择对话画布" onToggle={event => {
        if (event.newState === "open") (event.currentTarget.querySelector<HTMLButtonElement>('[aria-pressed="true"]')
          ?? event.currentTarget.querySelector("button"))?.focus();
      }}>
      {canvasProjects.filter(project => project.episodes.length).map(project => <section key={project.id} aria-label={project.title}>
        <h3>{project.title}</h3>
        {project.episodes.map(episode => <button type="button" key={episode.id} aria-pressed={episode.id === conversationId}
          onClick={event => {
            canvasMenu.current?.hidePopover();
            if (episode.id === conversationId) return;
            onChooseCanvas(project.id, episode.id);
            if (event.detail === 0) requestAnimationFrame(() => document.getElementById("director-canvas-selector")?.focus());
          }}>
          <b>{episode.code}</b><span>{episode.title}</span>
          {episode.id === surfaceCanvasId && <small>当前画布</small>}
          {episode.id === conversationId && <Check size={15} aria-hidden="true" />}
        </button>)}
      </section>)}
    </div>
  </>;
  async function copyText(text: string, key: string) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // 旧内核 / 非安全上下文：退回到 textarea + execCommand。
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); } finally { area.remove(); }
    }
    setCopied(key);
    window.setTimeout(() => setCopied(current => current === key ? undefined : current), 1500);
  }

  function conversationText() {
    const rows: string[] = [];
    for (const message of messages) {
      if (message.type === "user" || message.type === "assistant") {
        rows.push(`${message.type === "user" ? "我" : "小导"}：${message.text}`);
      }
    }
    return rows.join("\n\n");
  }

  function copyConversation() {
    void copyText(conversationText(), "conversation");
  }

  const notesButton = <Button type="button" variant="ghost" className="icon-button" aria-label="导演备忘录" title="导演备忘录" disabled={!sessionReady}
    onClick={() => { setNotesOpen(true); void readNotes(); }}><Bookmark size={16} /></Button>;
  const auditButton = <Button type="button" variant="ghost" className="icon-button" aria-label="审计与回放" title="审计与回放" disabled={!sessionReady}
    onClick={() => { setAudit({ events: [], tasks: [], next: 0 }); void readAudit(); }}><History size={16} /></Button>;
  const toggleLabel = compact ? "展开到右侧" : "切换到底部对话";
  const closeLabel = compact ? "收起小导" : "关闭小导";

  return <>{open && host && createPortal(<aside className="director-drawer" data-view={view} aria-label="小导">
    <header className="director-heading">
      <div className="director-heading-label"><h2>小导</h2>{compact && projectLabel}</div>
      <div className="director-top-actions">
        <Button type="button" variant="ghost" className="icon-button" aria-label="复制全部对话" title="复制全部对话"
          disabled={!messages.some(message => message.type === "user" || message.type === "assistant")} onClick={copyConversation}>
          {copied === "conversation" ? <Check size={16} /> : <Copy size={16} />}
        </Button>
        {compact && notesButton}
        {compact && auditButton}
        <Button type="button" variant="ghost" className="icon-button" aria-label={toggleLabel} title={toggleLabel} onClick={onToggleView}>
          {compact ? <PanelRightOpen size={17} /> : <PanelBottomOpen size={17} />}
        </Button>
        <Button type="button" variant="ghost" className="icon-button" aria-label={closeLabel} title={closeLabel} onClick={onClose}>
          {compact ? <Minus size={17} /> : <X size={18} />}
        </Button>
      </div>
    </header>
    {!compact && <div className="director-top">{projectLabel}<div className="director-top-actions">{notesButton}{auditButton}</div></div>}
    <div className="director-thread-wrap">
      {!compact && userTurns.length > 2 && <nav className="director-turn-nav" aria-label="对话轮次，点击任意位置跳到最近的消息"
        onClick={jumpToNearestTurn} onScroll={() => setTurnCard(undefined)}>
        {userTurns.map((message, index) => {
          const preview = turnPreview(message);
          return <button type="button" key={message.id}
            className={activeTurn === message.id ? "is-active" : ""}
            data-message-id={message.id}
            aria-label={`第 ${index + 1} 轮：${preview.question.slice(0, 40)}`}
            onMouseEnter={event => {
              const rect = event.currentTarget.getBoundingClientRect();
              const wrap = event.currentTarget.closest(".director-thread-wrap")?.getBoundingClientRect();
              setTurnCard({ left: 70, top: rect.top - (wrap?.top ?? 0) + rect.height / 2,
                question: preview.question, answer: preview.answer });
            }}
            onMouseLeave={() => setTurnCard(undefined)}
            onFocus={event => {
              const rect = event.currentTarget.getBoundingClientRect();
              const wrap = event.currentTarget.closest(".director-thread-wrap")?.getBoundingClientRect();
              setTurnCard({ left: 70, top: rect.top - (wrap?.top ?? 0) + rect.height / 2,
                question: preview.question, answer: preview.answer });
            }}
            onBlur={() => setTurnCard(undefined)}
            onClick={event => { event.stopPropagation(); jumpToMessage(message.id); }}>
          </button>;
        })}
      </nav>}
      {turnCard && <div className="director-turn-card" style={{ left: turnCard.left, top: turnCard.top }}>
        <b>{turnCard.question}</b><span>{turnCard.answer || "…"}</span>
      </div>}
    <div className="director-thread" ref={list} role="log" aria-label="小导对话" aria-live="polite"
      hidden={compact && !messages.length && !initialError && !thinking && !draftReply}>
      {initialError && <p className="director-error">{initialError}</p>}
      {!messages.length && <div className="director-intro">
        <span className="director-avatar"><WandSparkles size={23} /></span>
        <h2>今天怎么安排这集？</h2>
        <div>{commands.map(command => <button type="button" key={command} onClick={() => void send(command)}>{command}</button>)}</div>
      </div>}
      {messages.map(message => {
        if (message.type === "user" || message.type === "assistant") {
          return <div key={message.id} id={"director-msg-" + message.id}
            data-turn-user={message.type === "user" ? message.id : undefined}
            className={`director-message director-message--${message.type}`}>
            <div className={`director-bubble director-bubble--${message.type}`}>{message.text}
              {!!message.attachmentNames?.length && <small className="director-sent-attachments">{message.attachmentNames.join(" · ")}</small>}
              {!!message.sources?.length && <SourceList sources={message.sources} onOpen={onOpenNode} />}
              {!!message.choices?.length && message === messages.at(-1) && <div className="director-reply-options">
                {message.choices.map(choice => <button type="button" key={choice.message} disabled={thinking}
                  onClick={() => void send(choice.message)}>{choice.label}</button>)}
              </div>}
              {message.actionLabel && onContinueWorkflow && replanNotice?.planHash === message.actionPlanHash &&
                <div className="director-reply-options">
                  <button type="button" disabled={!!busy} onClick={onContinueWorkflow}>{message.actionLabel}</button>
                </div>}
              {message.modelInput && models.length > 0 && message === messages.at(-1) &&
                <button type="button" className="director-model-option" disabled={thinking}
                  onClick={() => void send(message.modelInput!, undefined, true, message.modelReferences)}>
                  用模型进一步分析
                </button>}
            </div>
            <div className="director-message-meta">
              {message.at !== undefined && <time dateTime={new Date(message.at).toISOString()}>{messageClock(message.at)}</time>}
              {!!message.text && <button type="button" className="director-copy" title="复制这条消息" aria-label="复制这条消息"
                onClick={() => void copyText(message.text, message.id)}>
                {copied === message.id ? <Check size={13} /> : <Copy size={13} />}
              </button>}
            </div>
          </div>;
        }
        if (message.type === "task") return <div key={message.id} id={"director-msg-" + message.id} data-turn={message.id}>
          <DirectorTaskCard runId={message.runId} onOpen={onOpenNode}
            onState={message === last ? setTaskActivity : undefined}
            send={command => void send(command, /^(暂停|继续|停止)$/.test(command) ? message.runId : undefined)} />
        </div>;
        if (message.type === "cards") return <section key={message.id} id={"director-msg-" + message.id} data-turn={message.id} className="director-response">
          <h3>{message.title}</h3>
          {message.note && <p>{message.note}</p>}
          {message.cards.map((card, index) => <ResultCard key={card.node.id + index}
            card={card.variant || card.runId ? card : { ...card, result: results[card.node.id] ?? card.result,
              active: activeNodes?.has(card.node.id) }}
            onOpen={onOpenNode} />)}
          {!message.cards.length && !message.note && <p>没有匹配的记录。</p>}
        </section>;
        if (message.type === "offer") {
          const card = message.value;
          if (message.rejected) return null;
          return <section key={message.id} id={"director-msg-" + message.id} data-turn={message.id} className="director-proposal">
            <h3>{directorModeLabels[card.directorMode ?? "analysis"]}费用确认</h3>
            <p>{card.model}{card.reasoningEffort && card.reasoningEffort !== "none" && " · " + effortLabels[card.reasoningEffort]} · 最多 {card.maxRounds} 次请求</p>
            <p>{card.maxCostCny == null ? "费用按服务商实际用量结算，当前无法报价。" : `预计费用上限 ¥${card.maxCostCny}`}</p>
            {!!card.maxOutputTokens && <p>每轮输出上限 {card.maxOutputTokens.toLocaleString("zh-CN")} tokens</p>}
            {card.stale && <p className="director-risk">画布已更新，请重新获取报价。</p>}
            <footer>
              <button type="button" disabled={!!confirming} onClick={() => void resolveCard(card, false)}>拒绝</button>
              <button type="button" className="director-confirm" disabled={thinking || !!confirming || card.stale}
                onClick={() => openReview(card)}>核对并确认</button>
            </footer>
          </section>;
        }
        if (message.type !== "proposal") return null;
        const proposed = message.value;
        const affected = proposed.affected ?? [];
        const diff = proposed.diff ?? [];
        const observation = proposed.observation;
        const risks = proposed.risks ?? [];
        const knownSeconds = affected.map(node => results[node.id]?.seconds);
        const estimate = knownSeconds.length && knownSeconds.every(value => value !== undefined)
          ? knownSeconds.reduce<number>((sum, value) => sum + (value ?? 0), 0) : undefined;
        return <section key={message.id} id={"director-msg-" + message.id} data-turn={message.id} className="director-proposal">
          <h3><GitCompareArrows size={16} />{proposed.brief ? "制作提案" : proposed.op === "batch" ? "批量计划差异" : "计划差异"}</h3>
          {proposed.reply && <p>{proposed.reply}</p>}
          {observation && observation.planHash && <div className="director-estimate">
            <span>计划 {observation.planHash.slice(0, 8)}</span>
            {observation.budget?.enabled && observation.budget.remainingCny != null &&
              <span>出图预算可用 ¥{observation.budget.remainingCny}</span>}
          </div>}
          <dl>{diff.map((row, index) => <div key={index}>
            <dt>{row.label}</dt><dd>
              {row.before !== undefined && row.before !== null && <del>{valueText(row.before)}</del>}
              {row.after !== undefined && row.after !== null && <span>{valueText(row.after)}</span>}
              {row.nodeId && nodes.some(node => node.id === row.nodeId) &&
                <button type="button" className="director-node-link" onClick={() => onOpenNode(row.nodeId!)} aria-label="打开对应节点"><ExternalLink size={13} /></button>}
            </dd>
          </div>)}</dl>
          {!!affected.length && <details><summary>{["run", "retry", "rework"].includes(proposed.op) ? "执行顺序" : "受影响节点"} · {affected.length}</summary>
            <ul>{affected.map(node => <li key={node.id}>{node.title} · {roleLabels[node.agent] ?? node.agent}
              {nodes.some(item => item.id === node.id) &&
                <button type="button" className="director-node-link" aria-label={`打开${node.title}`} onClick={() => onOpenNode(node.id)}><ExternalLink size={13} /></button>}
            </li>)}</ul>
          </details>}
          <div className="director-estimate">
            <span>{proposed.brief ? "创建计划 ¥0" : `费用 ${proposed.cost?.estimatedCny == null ? "待核验" : "¥" + proposed.cost.estimatedCny}`}</span>
            <span>{proposed.brief ? "制作费用与耗时在运行前评估" : estimate === undefined ? "暂无历史耗时" : `参考耗时 ${Math.round(estimate)} 秒`}</span>
          </div>
          {risks.map(risk => <p key={risk} className="director-risk">{risk}</p>)}
          {!!proposed.needsRerun?.length && <p className="director-risk">
            需重跑才生效：{proposed.needsRerun.map(item => item.title).join("、")}
          </p>}
          {!!affected.length && <div className="director-node-select">
            <p>点选要应用/重跑的节点（选中会自动带上必需前置）</p>
            <div className="director-node-pills" role="group" aria-label="点选要应用的节点">
              {affected.map(item => {
                const isSelected = selectedNodes(proposed).includes(item.id);
                return <button type="button" key={item.id} aria-pressed={isSelected}
                  className={isSelected ? "director-node-pill director-node-pill--selected" : "director-node-pill"}
                  disabled={!!confirming} onClick={() => toggleNode(proposed, item.id)}>
                  <span>{item.title}</span>
                  {!!item.requires?.length && <small> · 前置 {item.requires.length}</small>}
                </button>;
              })}
            </div>
          </div>}
          {message.state ? <p role="status" className={message.state === "failed" ? "director-error" : undefined}>
            {message.note ?? "已取消"}
          </p> : <footer>
            {proposed.stale && <small>画布已更新，请重新提出。</small>}
            {armedHighRisk === proposed.id && <small className="director-risk">高风险操作：再点一次「再次确认执行」立即应用。</small>}
            <button type="button" disabled={!!confirming} onClick={() => void resolveCard(proposed, false)}>拒绝</button>
            <button type="button" className="director-confirm"
              disabled={!!confirming || proposed.stale || (affected.length > 0 && selectedNodes(proposed).length === 0)
                || !!busy && !availableWhileBusy.includes(proposed.op)}
              onClick={() => {
                if (proposed.highRisk && armedHighRisk !== proposed.id) {
                  setArmedHighRisk(proposed.id);
                  return;
                }
                setArmedHighRisk(undefined);
                void resolveCard(proposed, true, { selectedNodeIds: selectedNodes(proposed) });
              }}>{confirming === proposed.id ? "应用中…"
                : proposed.highRisk ? (armedHighRisk === proposed.id ? "再次确认执行" : "继续（高风险）")
                : "核对并确认"}</button>
          </footer>}
        </section>;
      })}
      {thinking && <div className="director-thinking" role="status"><span />{thinkingStage}</div>}
      {!!draftReply && <div className="director-bubble director-bubble--assistant" aria-hidden="true">{draftReply}</div>}
    </div>
    </div>
    <DirectorComposer value={draftInput} mentionRef={mentionRef} onMentionActive={onMentionActive}
      onChange={setDraftInput} onSend={() => void send()} onStop={() => void stop()}
      onUpload={files => void addFiles(files)} onImportScript={script => onImportScript(script)} attachments={attachments} nodes={nodes}
      selectedId={selectedId} picking={picking} onStartPick={onPickNode}
      onCancelPick={() => onPickNode(undefined)} onLocateNode={onOpenNode}
      onAttachmentLimit={attachmentLimit}
      onRemove={index => setAttachments(previous => previous.filter((_, position) => position !== index))}
      mode={mode} onMode={value => { setMode(value); savePref(DIRECTOR_MODE_KEY, value); }} strategy={strategy}
  onStrategy={value => { setStrategy(value); try { localStorage.setItem("littlecrew.director.strategy", value); } catch { /* optional */ } }}
  autoRun={autoRun} onAutoRun={next => onAutoRunChange?.(next)}
  models={models} modelId={mode === "analysis" ? analysisModelId : modelId}
      onModel={value => {
        if (mode === "analysis") {
          setAnalysisModelId(value);
          savePref(DIRECTOR_ANALYSIS_MODEL_KEY, value);
        } else {
          setModelId(value);
          savePref(DIRECTOR_MODEL_KEY, value);
        }
        setEffort(undefined);
        savePref(DIRECTOR_EFFORT_KEY, undefined);
      }}
      effort={effort} onEffort={value => { setEffort(value); savePref(DIRECTOR_EFFORT_KEY, value); }}
      thinking={thinking} uploading={uploading} disabled={!sessionReady || !!confirming} />
  </aside>, host)}
  <Modal open={open && !!review} onOpenChange={next => { if (!next && !confirming) setReview(undefined); }} title="确认小导操作">
      {review && <div className="director-confirm-dialog">
      {review.kind === "offer" ? <p>{review.model} 将读取当前项目上下文。{review.maxCostCny == null
        ? "费用按服务商实际用量结算，当前无法报价。" : `预计费用上限 ¥${review.maxCostCny}。`}</p>
        : <><p>{(review.diff ?? []).map(item => item.label).join("、")} · {(review.affected ?? []).length} 个相关节点</p>
          {(review.risks ?? []).map(risk => <p key={risk}>{risk}</p>)}</>}
      {review.kind === "proposal" && review.highRisk && <p className="director-risk">
        {reviewTwice ? "高风险操作：这是第二次确认，点击后将立即执行。" : "高风险操作：删除/批量运行等不可轻率撤销，需要二次确认。"}
      </p>}
      <p>画布版本 {review.expectedPlanVersion.slice(0, 8)}</p>
      <footer>
        <Button type="button" variant="ghost" disabled={!!confirming} onClick={() => setReview(undefined)}>返回</Button>
        <Button type="button" disabled={!!confirming} onClick={() => {
          if (review.kind === "proposal" && review.highRisk && !reviewTwice) {
            setReviewTwice(true);
            return;
          }
          void resolveCard(review, true);
        }}>
          {review.kind === "offer" ? "确认费用并分析"
            : review.kind === "proposal" && review.manualRun ? "转到工作台确认"
            : review.kind === "proposal" && review.highRisk
              ? (reviewTwice ? "再次确认执行" : "继续（需二次确认）")
            : "确认应用"}
        </Button>
      </footer>
    </div>}
  </Modal>
  <Modal open={open && !!audit} onOpenChange={next => { if (!next) setAudit(undefined); }} title="会话审计与回放">
    {audit && <div className="director-audit">
      {!!auditError && <p role="alert">{auditError}</p>}
      {audit.metrics && <p>{audit.metrics.commands} 条指令 · {audit.metrics.tools} 次工具调用 · 已知调用上界 ¥{audit.metrics.directorBudgetCny}
        {!!audit.metrics.unpricedRequests && ` · ${audit.metrics.unpricedRequests} 次按服务商账单结算`}</p>}
      {!!audit.tasks.length && <p>关联任务 {audit.tasks.length} 个 · 已验证 {audit.tasks.filter(task => task.state === "verified").length} 个</p>}
      <ol>{audit.events.map(event => <li key={event.seq}>
        <details>
          <summary>{new Date(event.timestamp * 1000).toLocaleTimeString([], { hour12: false })} · {auditLabels[event.kind] ?? event.kind}
            {event.costCny != null && event.costCny > 0 && ` · ¥${event.costCny}`}</summary>
          {(event.message || event.reply) && <p>{event.message || event.reply}</p>}
          <pre>{JSON.stringify(event, null, 2)}</pre>
        </details>
      </li>)}</ol>
      <Button type="button" variant="ghost" onClick={() => void readAudit(audit.next)}>继续读取</Button>
    </div>}
  </Modal>
  <Modal open={open && notesOpen} onOpenChange={next => { if (!next) setNotesOpen(false); }} title="导演备忘录">
    <div className="director-notes">
      <p className="director-notes-hint">记录长期有效的画风、人物、机位或避坑偏好；小导会在后续对话与分集中自动遵守。</p>
      {!!notesError && <p role="alert" className="director-error">{notesError}</p>}
      <form className="director-notes-form" onSubmit={event => {
        event.preventDefault();
        const trimmed = noteDraft.trim();
        if (trimmed) void mutateNote({ action: "add", text: trimmed, category: noteCategory });
      }}>
        <select aria-label="备忘分类" value={noteCategory} disabled={noteBusy} onChange={event => setNoteCategory(event.target.value)}>
          {Object.entries(noteCategoryLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <input type="text" value={noteDraft} maxLength={300} disabled={noteBusy}
          placeholder="例如：男主特写保持冷蓝侧光" onChange={event => setNoteDraft(event.target.value)} />
        <Button type="submit" disabled={noteBusy || !noteDraft.trim()}>添加</Button>
      </form>
      {!notes.length ? <p className="director-notes-empty">当前系列还没有导演备忘录。</p> : <ul className="director-notes-list">
        {notes.map(note => <li key={note.id}>
          <span className="director-note-tag">{noteCategoryLabels[note.category] ?? note.category}</span>
          <span className="director-note-text">{note.text}</span>
          <button type="button" className="director-note-del" aria-label="删除备忘" title="删除备忘" disabled={noteBusy}
            onClick={() => void mutateNote({ action: "remove", noteId: note.id })}><Trash2 size={14} /></button>
        </li>)}
      </ul>}
    </div>
  </Modal></>;
}



