import { consumeAsset, isAssetDrag, type DragMedia } from "./assetDrag";
import {
  type FitViewOptions, type OnConnectEnd,
  Background, BackgroundVariant, Handle, MarkerType, MiniMap, Position as Port, ReactFlow, ReactFlowProvider, SelectionMode, ViewportPortal,
  useConnection, useNodesInitialized, useNodesState, useReactFlow, useUpdateNodeInternals, type Node, type NodeProps,
} from "@xyflow/react";
import { ArrowUpRight, Boxes, Clapperboard, CircleAlert, Eye, EyeOff, FileText, Focus, LoaderCircle, Map as MapIcon, Maximize2, Minus, Pencil, Play, Plus, ImageIcon, Music, Redo2, Undo2, Waves, Video, ShieldCheck, X } from "lucide-react";
import { ClipboardList } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, memo, type PointerEvent, type ReactNode } from "react";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button, Modal } from "../../shared/ui/primitives";
import { openPrevisFromCanvas } from "../../app/AppNavigation";
import { dependencyLabel, type DependencyDirection } from "../crew/dependencies";
import { statusLabel, type Board, type BoardEdge, type BoardItem, type Position } from "../../shared/workspace";
import { canvasLayoutKey, readCanvasLayout } from "./graphDraft";
import { ConnectionPreview, WorkflowCurve, type WorkflowEdge } from "./WorkflowEdges";
import { activeGroupMember, type groupWorkflow, type GroupCard } from "./workflowPresentation";
import { acceptsWorkflowInput, hasWorkflowConsumer, workflowPorts } from "./workflowContracts";
import { useCanvasHistory, type CanvasChange, type CanvasHistory } from "./canvasHistory";

type EngineActions = {
  onViewDocument?: () => void;
  onDelete?: () => void;
  onRun?: () => void;
  previsHref?: string;
  onOpenBlender?: () => void;
  onOpenTimeline?: () => void;
};

type GraphNode = Node<{
  item: BoardItem; issue?: string; shakeId?: number; dependency?: DependencyDirection;
  group?: GroupCard;
  activeMember?: string | null;
  selectMember?: (id: string) => void;
  openOutput?: (id: string, port: HTMLElement) => void;
  openArtifact?: (id: string) => void;
  openRename?: (item: BoardItem) => void;
  detail?: ReactNode;
  engineActions?: EngineActions;
  running?: boolean;
  togglePlan?: (toggle: string) => void;
  downstreamLinked?: boolean;
}, "production">;
type CanvasProps = {
  getFitPadding: () => FitViewOptions["padding"];
  board: Board;
  crewLines?: readonly import("./CrewPanel").CrewLine[];
  previewNodes?: ReadonlyArray<Pick<BoardItem, "id" | "title" | "position">>;
  display?: ReturnType<typeof groupWorkflow>;
  selected: string | null;
  onSelect: (id: string | null) => void;
  onOpenArtifact?: (id: string) => void;
  onRenameArtifact?: (id: string, type: string | undefined, name: string) => void;
  selectedDetail?: ReactNode;
  runningNodeId?: string | null;
  runningNodeIds?: ReadonlySet<string>;
  history?: CanvasHistory;
  historyDisabled?: boolean;
  engineActions?: (id: string) => EngineActions;
  composer?: ReactNode;
  highlights?: Record<string, DependencyDirection>;
  connectionError: (from: string, to: string) => string;
  onConnectCards: (from: string, to: string) => void;
  onRemoveLinks: (links: Array<{ from: string; to: string }>) => void;
  readOnly?: boolean;
  allowConnections?: boolean;
  allowLinkRemoval?: boolean;
  onAssetDrop?: (media: DragMedia, position: Position, node?: string) => void;
  onCreateAt?: (position: Position, anchor: Position) => void;
  onMoveNode?: (id: string, position: Position) => void;
  createdNodeId?: string;
  fitRevision?: string;
  focusRequest?: { id: string };
  onLocateIssue?: () => void;
  onContinuity?: () => void;
  continuityOpen?: boolean;
  pickingReference?: boolean;
  onAddDownstream?: (id: string, position: Position, anchor: Position) => void;
  emptyHint?: string;
  onTogglePlan?: (toggle: string) => void;
};

const engineIcons = { text: FileText, image: ImageIcon, video: Video, voice: Waves, music: Music,
  previs: Boxes, compose: Clapperboard, review: ShieldCheck };
const previsMediaSelector = ".media-preview :is(img, video)";

function ProductionNodeView({ id, data, selected }: NodeProps<GraphNode>) {
  const { group, activeMember, selectMember, issue, shakeId, dependency, openOutput, openArtifact, openRename, togglePlan, downstreamLinked, detail, engineActions, running } = data;
  const item = activeGroupMember(group, activeMember) ?? data.item;
  const engineRunning = item.engineTitle && running;
  const title = item.artifactName || group?.title || item.title;
  const renameable = item.artifactType || (item.kind !== "crew" && (item.media || item.upload || item.document));
  const rename = openRename && renameable && <button type="button" className="graph-artifact-rename nodrag nopan nokey"
    aria-label={`重命名产物：${item.title}`} title="重命名产物"
    onClick={event => { event.stopPropagation(); openRename(item); }}
    onDoubleClick={event => event.stopPropagation()}><Pencil size={12} aria-hidden="true" /></button>;
  const portLabel = group?.members.find(member => member.item.id === item.id)?.label ?? title;
  const crewCard = data.item.kind === "crew";
  const Icon = engineIcons[item.engineId as keyof typeof engineIcons]
    ?? (item.kind === "film" || item.media?.video ? Clapperboard : item.kind === "data" ? FileText : ImageIcon);
  const portState = useConnection(connection => connection.fromNode?.id === id ? "origin"
    : connection.toNode?.id === id ? (connection.isValid ? "target" : "invalid") : "");
  const portType = useConnection(connection => connection.fromNode?.id === id ? connection.fromHandle?.type
    : connection.toNode?.id === id ? connection.toHandle?.type : undefined);
  const updateNodeInternals = useUpdateNodeInternals();
  const portClass = (type: "source" | "target") => portState && portType === type ? "port-" + portState : undefined;
  const action = item.kind === "crew" && !item.artifactType ? "新建产物" : "连接下游";
  const input = <Handle type="target" position={Port.Left} title={portLabel + " · 输入"} className={portClass("target")} />;
  const output = <Handle type="source" position={Port.Right}
    role="button" tabIndex={0} className={portClass("source")}
    aria-label={action + " · " + portLabel} title={portLabel + " · " + action}
    onClick={event => { event.stopPropagation(); openOutput?.(item.id, event.currentTarget); }}
    onKeyDown={event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      event.stopPropagation();
      openOutput?.(item.id, event.currentTarget);
    }}>{item.engineTitle && <Plus size={13} aria-hidden="true" />}</Handle>;
  const groupPorts = group && <div className="graph-group-ports">{input}{output}</div>;
  const visualKind = group?.members.find(member => member.item.kind === "scene" || member.item.kind === "shot")?.item.kind ?? data.item.kind;
  const mediaCard = item.kind === "crew" && ["shot.video", "episode.master", "shot.image", "scene.image", "cover.image",
    "character.anchor_set", "shot.voice", "shot.music"].includes(item.artifactType || "");
  const audio = item.artifactType === "shot.voice" || item.artifactType === "shot.music";
  const documentCard = !!openArtifact && crewCard && !mediaCard;
  const terminal = !!(item.engineTitle || openArtifact) && !hasWorkflowConsumer(item.artifactType) && !downstreamLinked;
  const ports = openArtifact && workflowPorts(item.roleId, item.artifactType);
  const showInput = item.engineTitle ? !!(item.requiredInputs?.length || item.optionalInputs?.length)
    : !openArtifact || !!(ports && ports.required.length + ports.optional.length);
  const expanded = !!detail;
  useEffect(() => { updateNodeInternals(id); }, [id, item.id, group?.members.length, shakeId, showInput, terminal, expanded, updateNodeInternals]);
  const summary = item.workflowCard;
  const engineState = engineRunning ? "运行中" : item.status === "failed" ? "需处理"
    : summary?.issue ? "上次失败" : item.workflowPreview
      ?? (item.versionBadge === "待更新" ? item.versionBadge : undefined);
  const engineIssue = !engineRunning && (item.status === "failed" || !!summary?.issue);
  const planToggle = item.toggle && <button type="button" role="switch" aria-checked={!item.skipped}
    className={"plan-toggle nodrag nopan" + (item.skipped ? " plan-toggle--off" : "")}
    title={item.toggle + (item.skipped ? " · 已跳过，点击启用" : " · 运行开关，点击关闭")}
    aria-label={(item.skipped ? "启用" : "关闭") + item.toggle}
    onClick={event => { event.stopPropagation(); if (item.toggle) togglePlan?.(item.toggle); }}>
    {item.skipped ? "已跳过" : "开"}
  </button>;
  const openMedia = openArtifact && (item.media || item.workflowAudio) && <button type="button"
    className="workflow-media-open nodrag nopan" aria-label={`完整查看${title}`} title="完整查看产物"
    onClick={event => { event.stopPropagation(); openArtifact(item.id); }}><Maximize2 size={13} /></button>;
  const previsHref = engineActions?.previsHref;
  const textPreview = (item.engineId === "text" || item.engineId === "review")
    && (item.status === "ready" || !!item.document?.trim());
  const preview = item.media ? <MediaPreview key={item.media.video || item.media.image} media={item.media}
    compact={item.kind !== "scene"} inlineControls={!!(previsHref || engineActions?.onOpenTimeline)} fitContent={!!item.engineTitle} />
    : item.workflowAudio ? <audio className="nodrag nopan" src={item.workflowAudio} controls preload="none" aria-label={title} />
    : textPreview ? <button type="button" className="engine-text-preview nodrag nopan" aria-label={`查看${title}完整产物`}
      onClick={event => { event.stopPropagation(); engineActions?.onViewDocument?.(); }}>
      {summary?.metric && <strong>{summary.metric}</strong>}
      <span>{summary?.detail || item.document || "查看产物"}</span>
    </button>
    : item.engineTitle ? <div className="graph-placeholder engine-blank" aria-hidden="true">
      <Icon size={22} />
      {!engineState && <span>{item.artifactType ? statusLabel[item.status] : "选择产物"}</span>}
    </div>
    : <div className={"graph-placeholder" + (item.kind === "data" && group ? " graph-placeholder--document" : "")}><Icon size={23} />
      <span>{item.upload?.name || item.workflowPreview || item.document?.slice(0, 110)
        || (item.engineTitle && !item.artifactType ? "待选产物" : statusLabel[item.status])}</span></div>;
  const caption = item.engineTitle ? item.label + " · " + title : title + " · 双击聚焦预览";
  const downloadUrl = item.media?.video || item.media?.image || item.workflowAudio;
  const emptyEngine = item.engineTitle && item.status !== "ready" && !downloadUrl;
  const widescreen = item.engineId === "video" || item.engineId === "previs" || item.engineId === "compose";
  return <>
    {!group && !item.engineTitle && showInput && input}
    <article key={shakeId} className={["graph-card", "graph-card--" + visualKind, !crewCard && "graph-product", group && "graph-card--group",
      mediaCard && "graph-card--workflow-camera", documentCard && "graph-card--workflow-document",
      item.artifactType === "episode.master" && !!openArtifact && "graph-card--workflow-master",
      item.engineTitle && "graph-card--engine", emptyEngine && "graph-card--engine-empty",
      engineRunning && "graph-card--running",
      selected && "graph-card--selected", issue && "graph-card--invalid",
      dependency && "graph-dependency-" + dependency, item.skipped && "graph-card--plan-skipped"].filter(Boolean).join(" ")} aria-label={title}>
      {crewCard ? <div className={group ? "graph-group-crew" : "graph-crew-content"}>
        {groupPorts}
        <span className="crew-mark"><Boxes size={16} /></span>
        <div className="crew-copy">
          <div title={title}>{title}</div><small>{data.item.label}{terminal ? " · 交付件" : ""}</small>
          {item.workflowPreview && <small className="workflow-node-preview" title={item.workflowPreview}>{item.workflowPreview}</small>}
        </div>
        {rename}{planToggle}
        <span className={"state-dot state-dot--" + data.item.status} title={statusLabel[data.item.status]} />
      </div> : <>
        <div className="graph-card-title">
          <Icon size={14} aria-hidden="true" />
          <span className="graph-card-name" title={caption}>{item.engineTitle && !item.artifactType ? item.engineTitle : title}</span>
          {item.engineTitle && engineState && <span className="engine-node-state"
            data-running={engineRunning || undefined} title={engineIssue ? summary?.issue || engineState : engineState}>
            {engineRunning ? <LoaderCircle size={12} aria-hidden="true" /> : engineIssue ? <CircleAlert size={12} aria-hidden="true" /> : null}
            {engineState}
          </span>}
          {rename}
          {item.media && item.engineTitle && engineActions?.onViewDocument && <button type="button" className="engine-media-expand nodrag nopan"
            aria-label={`放大查看${title}`} title="放大查看产物"
            onClick={event => { event.stopPropagation(); engineActions.onViewDocument?.(); }}><Maximize2 size={13} /></button>}
          {previsHref && <a className="engine-previs-open nodrag nopan"
            href={previsHref} aria-label="在预演台查看白模" title="在预演台查看白模"
            onClick={event => {
              event.stopPropagation();
              if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
              event.preventDefault();
              const media = item.media?.video ? event.currentTarget.closest("article")?.querySelector<HTMLElement>(previsMediaSelector) : undefined;
              if (engineActions?.onOpenBlender) engineActions.onOpenBlender();
              else openPrevisFromCanvas(previsHref, media);
            }}><ArrowUpRight size={13} /></a>}
          {!item.engineTitle && <>{planToggle}<span className={"state-dot state-dot--" + item.status} title={statusLabel[item.status]} /></>}
        </div>
        <div className="graph-frame-wrap">
          {engineRunning && !issue && <span className="engine-run-glow" aria-hidden="true" />}
          {groupPorts}
          {item.engineTitle && showInput && input}
          {item.engineTitle && !terminal && output}
          <div className="graph-product-frame" data-engine-preview={item.engineTitle ? (widescreen ? "widescreen" : "standard") : undefined}>
            {preview}
            {!item.engineTitle && openMedia}
          </div>
          {!item.engineTitle && item.versionBadge && <div className="graph-version">{item.versionBadge}</div>}
          {item.engineTitle && engineActions && <div className="engine-node-actions nodrag nopan" role="group" aria-label="节点工具">
            <span className="engine-node-action engine-node-action--delete">
              <button type="button" aria-label="删除节点" disabled={!engineActions.onDelete}
                onClick={event => { event.stopPropagation(); engineActions.onDelete?.(); }}>
                <span className="engine-action-label" aria-hidden="true">删除节点</span>
                <span className="engine-action-icon" aria-hidden="true"><X size={13} /></span>
              </button>
            </span>
            <span className="engine-node-action engine-node-action--run">
              <button type="button" className="engine-node-run" aria-label="运行节点" disabled={!engineActions.onRun}
                onClick={event => { event.stopPropagation(); engineActions.onRun?.(); }}>
                <span className="engine-action-label" aria-hidden="true">运行节点</span>
                <span className="engine-action-icon" aria-hidden="true"><Play size={12} /></span>
              </button>
            </span>
          </div>}
        </div>
      </>}
      {documentCard && <button type="button" className="workflow-card-summary nodrag nopan"
        aria-label={`查看${title}产物`} onClick={event => { event.stopPropagation(); openArtifact?.(item.id); }}>
        <span className="workflow-card-summary-top">
          <strong>{summary?.metric || (item.status === "ready" ? item.label : statusLabel[item.status])}</strong>
          <ArrowUpRight size={14} />
        </span>
        {(summary?.detail || summary?.issue) && <span className="workflow-card-excerpt" title={summary.issue || summary.detail}>
          {summary.issue || summary.detail}
        </span>}
      </button>}
      {mediaCard && <div className={`graph-product-frame workflow-camera-frame${audio ? " workflow-audio-frame" : ""}`}>
        {item.workflowAudio ? <audio className="nodrag nopan" src={item.workflowAudio} preload="none" controls aria-label={item.title} />
          : item.media ? <MediaPreview key={item.media.video || item.media.image} media={item.media} /> : <div className="graph-placeholder">
          {audio ? <Waves size={20} /> : <Icon size={21} />}
          <span title={summary?.issue}>{summary?.issue || statusLabel[item.status]}</span>
        </div>}
        {openMedia}
      </div>}
      {group && <div className="graph-group-tabs" role="group" aria-label={title + "内容"}>
        {group.members.map(({ item: member, label }) =>
          <button key={member.id} type="button" className="nodrag nopan nokey" title={statusLabel[member.status]} aria-pressed={member.id === item.id} onClick={event => {
            event.stopPropagation();
            selectMember?.(member.id);
          }}>
            {label}
          </button>)}
      </div>}
    </article>
    {item.engineTitle && detail}
    {!group && !item.engineTitle && !terminal && output}
    {issue && <div className="connection-issue" role="status">{issue}</div>}
  </>;
}

const ProductionNode = memo(ProductionNodeView);
const nodeTypes = { production: ProductionNode };
const edgeTypes = { workflow: WorkflowCurve };
const edgeId = (edge: BoardEdge) => `${edge.from}>${edge.to}`;
const fitOptions = { padding: { x: "16px", top: "140px", bottom: "82px" } as const, maxZoom: 0.95 };
const paneClickDistance = 6;
const canvasPanButtons = [1, 2];
const doubleTapDistance = 12;
const doubleTapInterval = 500;

function isCanvasBackground(target: EventTarget | null) {
  return target instanceof Element && !!target.closest(".react-flow__pane") &&
    !target.closest(".react-flow__node, .react-flow__edge, .react-flow__panel");
}

function CanvasStats({ board, running }: { board: Board; running: ReadonlySet<string> }) {
  const ready = useMemo(() => board.items.filter(node =>
    node.status === "ready" && node.versionBadge !== "待更新" && !node.workflowCard?.issue && !running.has(node.id) && !node.skipped
  ).length, [board.items, running]);
  const total = board.items.length;
  if (!total) return null;
  return <div className="canvas-stats">
    <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
      <circle cx="16" cy="16" r="13" fill="none" stroke="currentColor" opacity=".32" strokeDasharray="1 2.4" strokeWidth="3" />
      <circle cx="16" cy="16" r="13" fill="none" stroke="currentColor" strokeWidth="2.5" pathLength="100"
        strokeDasharray={String(100 * ready / total) + " 100"} transform="rotate(-90 16 16)" />
    </svg>
    <span><strong>{ready}</strong> / {total} 节点就绪</span>
    <span className="canvas-link-count">{board.edges.length} 连线</span>
  </div>;
}

function Canvas({ board, previewNodes, crewLines, display: providedDisplay, selected, onSelect, onOpenArtifact, onRenameArtifact, selectedDetail, runningNodeId, runningNodeIds, engineActions, highlights, getFitPadding,
  composer, history: boardHistory, historyDisabled, connectionError, onConnectCards, onRemoveLinks,
  readOnly, allowConnections, allowLinkRemoval, onTogglePlan, onCreateAt, onAssetDrop, onMoveNode, createdNodeId, fitRevision, focusRequest, onLocateIssue, onContinuity, continuityOpen, pickingReference, onAddDownstream, emptyHint }: CanvasProps) {
  const display = useMemo<ReturnType<typeof groupWorkflow>>(() => providedDisplay ?? {
    cards: new Map(), nodeId: (id: string) => id, sections: board.sections, edges: board.edges,
    replacedBy: new Map(), inferredLinks: new Map(), items: board.items,
  }, [providedDisplay, board]);
  const layoutHistory = useCanvasHistory(board.id);
  const history = boardHistory ?? layoutHistory;
  const canConnect = !readOnly || !!allowConnections;
  const runningIds = useMemo(() => runningNodeIds ?? new Set(runningNodeId ? [runningNodeId] : []), [runningNodeId, runningNodeIds]);
  const selectedNode = selected ? display.nodeId(selected) : null;
  const spotlight = useRef<HTMLSpanElement>(null);
  const expandedNode = selectedDetail ? selectedNode : null;
  const [activeMembers, setActiveMembers] = useState<Record<string, string>>({});
  const [renameDraft, setRenameDraft] = useState<{ id: string; type?: string; name: string }>();
  const openRename = useCallback((item: BoardItem) => {
    setRenameDraft({ id: item.id, type: item.artifactType, name: item.title });
  }, []);
  const renameArtifact = onRenameArtifact && openRename;
  const renameItem = renameDraft && board.items.find(item => item.id === renameDraft.id && item.artifactType === renameDraft.type);
  useEffect(() => {
    if (!selected || !selectedNode || !display.cards.has(selectedNode)) return;
    setActiveMembers(previous => previous[selectedNode] === selected ? previous : { ...previous, [selectedNode]: selected });
  }, [display.cards, selected, selectedNode]);
  const portItemId = useCallback((id: string) =>
    activeGroupMember(display.cards.get(id), id === selectedNode ? selected : activeMembers[id])?.id ?? id,
  [activeMembers, display.cards, selected, selectedNode]);
  const storeKey = canvasLayoutKey(board.id);
  const [layout] = useState(() => readCanvasLayout(board.id));
  const saved = useRef(layout);
  const [linksHidden, setLinksHidden] = useState(!!layout.linksHidden);
  const marqueeSelection = useRef(false);
  const dragStart = useRef<Record<string, Position>>(undefined);
  const container = useRef<HTMLDivElement>(null);
  const composerSlot = useRef<HTMLDivElement>(null);
  const focusedStudioNode = useRef<string>(undefined);
  const pointerStart = useRef<(Position & { id: number }) | undefined>(undefined);
  const previousTap = useRef<(Position & { time: number; type: string }) | undefined>(undefined);
  const createdByPointer = useRef<(Position & { time: number }) | undefined>(undefined);
  const { fitView, screenToFlowPosition, getViewport, getNode, getNodes, setViewport, zoomIn, zoomOut } = useReactFlow<GraphNode>();
  const nodesInitialized = useNodesInitialized();
  const lastFocusRequest = useRef<typeof focusRequest>(undefined);
  useEffect(() => {
    if (!focusRequest || lastFocusRequest.current === focusRequest || !nodesInitialized || !getNode(display.nodeId(focusRequest.id))) return;
    lastFocusRequest.current = focusRequest;
    void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: display.nodeId(focusRequest.id) }], duration: 180 });
  }, [focusRequest, nodesInitialized, getNode, display, fitView, getFitPadding]);
  const fitOnOpen = useRef(!!(board.nodeWorkflow || readOnly) && !layout.viewport && board.items.length > 0);
  useEffect(() => {
    if (!fitOnOpen.current || !nodesInitialized) return;
    fitOnOpen.current = false;
    void fitView({ ...fitOptions, padding: getFitPadding() });
  }, [fitView, getFitPadding, nodesInitialized]);
  const [focusedEdge, setFocusedEdge] = useState<string>();
  const [hoveredEdge, setHoveredEdge] = useState<string>();
  const [linksToRemove, setLinksToRemove] = useState<BoardEdge[]>([]);
  const canRemoveLink = useCallback((link: BoardEdge) => readOnly ? !!allowLinkRemoval : !!link.editable,
    [allowLinkRemoval, readOnly]);
  const [newProduct, setNewProduct] = useState<string>();
  useEffect(() => {
    if (createdNodeId) setNewProduct(createdNodeId);
  }, [createdNodeId]);
  const sectionMenu = useRef<HTMLDetailsElement>(null);
  const largeBoard = board.items.length > 40;
  const composerVisible = !!composer;
  const freePosition = useCallback((point: Position, width: number, height: number) => {
    const position = { ...point };
    const gap = 22;
    for (const node of [...getNodes()].sort((a, b) => a.position.y - b.position.y)) {
      const { x, y } = node.position;
      const right = x + (node.measured?.width || 244);
      const bottom = y + (node.measured?.height || 213);
      if (position.x < right + gap && position.x + width + gap > x &&
        position.y < bottom + gap && position.y + height + gap > y) position.y = bottom + gap;
    }
    return position;
  }, [getNodes]);

  const openEngineFromTool = () => {
    const bounds = container.current?.getBoundingClientRect();
    if (!bounds || !onCreateAt) return;
    const anchor = { x: bounds.left + bounds.width * .38, y: bounds.top + bounds.height * .35 };
    onCreateAt(freePosition(screenToFlowPosition(anchor), 337, 262), anchor);
  };
  const openOutput = useCallback((id: string, port: HTMLElement) => {
    const bounds = port.getBoundingClientRect();
    const node = getNode(display.nodeId(id));
    const position = node ? {
      // A second click may arrive before React Flow has measured the preceding card.
      x: node.position.x + (node.measured?.width || 244) + 72,
      y: node.position.y,
    } : undefined;
    if (onAddDownstream) {
      const anchor = { x: bounds.right + 12, y: bounds.top };
      const at = position ?? screenToFlowPosition(anchor);
      const next = freePosition(at, 244, 213);
      onAddDownstream(id, next, anchor);
    }
  }, [display, getNode, freePosition, onAddDownstream, screenToFlowPosition]);

  const [showMap, setShowMap] = useState(largeBoard);
  const [issue, setIssue] = useState<{ id: string; reason: string; nonce: number }>();
  useEffect(() => {
    if (!issue) return;
    const timer = window.setTimeout(() => setIssue(undefined), 2800);
    return () => window.clearTimeout(timer);
  }, [issue]);
  const [zoom, setZoom] = useState(layout.viewport?.zoom || 1);
  const [nodes, setNodes, onNodesChange] = useNodesState<GraphNode>(display.items.map(item => ({
    id: item.id, type: "production",
    data: { item, openOutput, openArtifact: onOpenArtifact, openRename: renameArtifact, togglePlan: onTogglePlan, downstreamLinked: board.edges.some(edge => edge.from === item.id),
      running: runningIds.has(item.id),
      detail: item.id === expandedNode ? selectedDetail : undefined, engineActions: item.engineTitle ? engineActions?.(item.id) : undefined,
      group: display.cards.get(item.id), activeMember: portItemId(item.id), selectMember: onSelect },
    ariaLabel: display.cards.get(item.id)?.title || item.title,
    position: layout.positions[item.id] || item.position, selected: item.id === selectedNode,
  })));

  const fittedRevision = useRef<string>(undefined);
  useEffect(() => {
    if (!fitRevision || fittedRevision.current === fitRevision || !nodesInitialized ||
      nodes.length !== display.items.length || nodes.some((node, index) => node.id !== display.items[index].id)) return;
    fittedRevision.current = fitRevision;
    void fitView({ ...fitOptions, padding: getFitPadding(), duration: 180 });
  }, [fitRevision, nodesInitialized, nodes, display.items, fitView, getFitPadding]);

  useEffect(() => {
    if (!newProduct || !container.current) return;
    const node = nodes.find(item => item.id === newProduct);
    if (!node?.measured?.width || !node.measured.height) return;
    setNewProduct(undefined);
    const surface = container.current.getBoundingClientRect();
    const card = container.current.querySelector(`.react-flow__node[data-id=${CSS.escape(newProduct)}]`)?.getBoundingClientRect();
    if (!card) return;
    const shell = container.current.closest(".workspace-shell");
    const header = shell?.querySelector(".workspace-header")?.getBoundingClientRect();
    const dock = composerSlot.current?.firstElementChild?.getBoundingClientRect();
    const overlapsDock = dock && card.left < dock.right && card.right > dock.left && card.bottom > dock.top;
    if (card.left < surface.left + 16 || card.right > surface.right - 16 ||
      card.top < (header?.bottom ?? surface.top) + 16 || card.bottom > surface.bottom - 70 || overlapsDock) {
      void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: newProduct }], maxZoom: getViewport().zoom, duration: 180 });
    }
  }, [newProduct, nodes, fitView, getFitPadding, getViewport]);

  useEffect(() => {
    if (!expandedNode || !container.current) return;
    const surface = container.current;
    const selector = `.react-flow__node[data-id=${CSS.escape(expandedNode)}] .engine-inspector`;
    let observer: ResizeObserver | undefined;
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        const editor = surface.querySelector<HTMLElement>(selector);
        if (!editor) return;
        const reveal = (opening: boolean) => {
          const panel = editor.getBoundingClientRect();
          const card = editor.parentElement?.querySelector("article")?.getBoundingClientRect() ?? panel;
          const bounds = surface.getBoundingClientRect();
          const headerBottom = surface.closest(".workspace-shell")?.querySelector(".workspace-header")?.getBoundingClientRect().bottom ?? bounds.top;
          const top = Math.max(bounds.top + 24, headerBottom + 12);
          const bottom = bounds.bottom - 64;
          const viewport = getViewport();
          const full = {
            left: Math.min(panel.left, card.left), right: Math.max(panel.right, card.right),
            top: Math.min(panel.top, card.top), bottom: Math.max(panel.bottom, card.bottom),
          };
          const fitScale = Math.min((bounds.width - 32) / (full.right - full.left),
            (bottom - top) / (full.bottom - full.top));
          const zoom = Math.max(.25, Math.min(opening ? Math.max(viewport.zoom, .85) : viewport.zoom, viewport.zoom * fitScale));
          const scale = zoom / viewport.zoom;
          const y = Math.max(top - full.top, Math.min(0, bottom - full.top - (full.bottom - full.top) * scale));
          const x = Math.max(bounds.left + 16 - full.left, Math.min(0, bounds.right - 16 - full.left - (full.right - full.left) * scale));
          if (scale === 1 && Math.abs(x) < 1 && Math.abs(y) < 1) return;
          void setViewport({
            x: viewport.x + (full.left - bounds.left - viewport.x) * (1 - scale) + x,
            y: viewport.y + (full.top - bounds.top - viewport.y) * (1 - scale) + y,
            zoom,
          }, { duration: 180 });
        };
        reveal(true);
        let height = editor.offsetHeight;
        observer = new ResizeObserver(() => {
          if (height === editor.offsetHeight) return;
          height = editor.offsetHeight;
          reveal(false);
        });
        observer.observe(editor);
      });
    });
    return () => { cancelAnimationFrame(frame); observer?.disconnect(); };
  }, [expandedNode, getViewport, setViewport]);

  const save = useCallback(() => {
    try { localStorage.setItem(storeKey, JSON.stringify(saved.current)); } catch { /* storage can be disabled */ }
  }, [storeKey]);

  useEffect(() => {
    function applyPositions(event: Event) {
      const update = (event as CustomEvent<{ key: string; positions: Record<string, Position> }>).detail;
      if (update.key !== storeKey) return;
      Object.assign(saved.current.positions, update.positions);
      save();
      setNodes(previous => previous.map(node => update.positions[node.id] ? { ...node, position: update.positions[node.id] } : node));
    }
    window.addEventListener("lc-canvas-positions", applyPositions);
    return () => window.removeEventListener("lc-canvas-positions", applyPositions);
  }, [save, setNodes, storeKey]);

  function replayPositions(positions: Record<string, Position>, inverse: Record<string, Position>): CanvasChange {
    window.dispatchEvent(new CustomEvent("lc-canvas-positions", { detail: { key: storeKey, positions } }));
    for (const [id, point] of Object.entries(positions)) onMoveNode?.(id, point);
    return () => replayPositions(inverse, positions);
  }

  function toggleLinks() {
    saved.current.linksHidden = !linksHidden;
    setLinksHidden(!linksHidden);
    setFocusedEdge(undefined);
    setHoveredEdge(undefined);
    save();
  }

  useEffect(() => {
    if (selectedNode) marqueeSelection.current = false;
    setNodes(previous => {
      const byId = new Map(previous.map(node => [node.id, node]));
      return display.items.map(item => {
        const prior = byId.get(item.id);
        const group = display.cards.get(item.id);
        const directions = group?.members.map(member => highlights?.[member.item.id]) ?? [highlights?.[item.id]];
        const upstream = directions.includes("input") || directions.includes("both");
        const downstream = directions.includes("output") || directions.includes("both");
        return {
          ...prior,
          id: item.id, type: "production", ariaLabel: group?.title || item.title,
          data: { item, openOutput, openArtifact: onOpenArtifact, openRename: renameArtifact, togglePlan: onTogglePlan, downstreamLinked: board.edges.some(edge => edge.from === item.id),
            running: runningIds.has(item.id),
            detail: item.id === expandedNode ? selectedDetail : undefined, engineActions: item.engineTitle ? engineActions?.(item.id) : undefined,
            group, activeMember: portItemId(item.id), selectMember: onSelect,
            dependency: upstream && downstream ? "both" : upstream ? "input" : downstream ? "output" : undefined,
            issue: issue?.id === item.id ? issue.reason : undefined, shakeId: issue?.id === item.id ? issue.nonce : undefined },
          position: prior?.position || saved.current.positions[item.id] || item.position,
          selected: marqueeSelection.current ? !!prior?.selected : item.id === selectedNode,
        };
      });
    });
  }, [display, portItemId, selectedNode, expandedNode, selectedDetail, runningIds, engineActions, setNodes, issue, highlights, onSelect, onOpenArtifact, renameArtifact, onTogglePlan, openOutput, board.edges]);

  const edges = useMemo<WorkflowEdge[]>(() => {
    const routes = new Map<string, typeof display.edges>();
    const items = new Map(board.items.map(item => [item.id, item]));
    const incoming = new Map<string, BoardEdge[]>();
    const flowing = new Set<BoardEdge>();
    for (const edge of display.edges) {
      const key = `${display.nodeId(edge.from)}>${display.nodeId(edge.to)}`;
      const route = routes.get(key) ?? [];
      route.push(edge);
      routes.set(key, route);
      if (runningIds.size && !edge.inactive) {
        const inputs = incoming.get(edge.to) ?? [];
        inputs.push(edge);
        incoming.set(edge.to, inputs);
      }
    }
    if (runningIds.size) {
      const upstream = new Set(runningIds);
      for (const id of upstream) {
        for (const edge of incoming.get(id) ?? []) {
          flowing.add(edge);
          upstream.add(edge.from);
        }
      }
    }
    return [...routes.values()].flatMap(route => route.map((edge, index) => {
      const source = display.nodeId(edge.from), target = display.nodeId(edge.to);
      const produced = edge.producedMembers;
      const id = produced ? `${edge.from}>${target}@production` : edgeId(edge);
      const active = id === focusedEdge || id === hoveredEdge || edge.from === selected
        || edge.to === selected || (selected !== null && produced?.includes(selected));
      const input = items.get(edge.from);
      const output = items.get(edge.to);
      const unsuitable = board.nodeWorkflow && !!input?.artifactType && !acceptsWorkflowInput(output?.roleId, output?.artifactType, input.artifactType);
      const engineEdge = !!input?.engineTitle && !!output?.engineTitle;
      const color = edge.inactive ? "#777e86" : unsuitable ? "#e28a77"
        : engineEdge ? (active ? "#e2e6f0" : edge.optional ? "#838799" : "#a6adbc")
        : edge.mode ? (active ? "#e9c791" : "#ae936a") : active ? "#85d6cc" : edge.derived ? "#425762" : edge.optional ? "#57707d" : "#657f8c";
      const producedLabels = produced && display.cards.get(target)?.members
        .filter(member => produced.includes(member.item.id)).map(member => member.label).join("、");
      return { id, source, target,
        type: "workflow", deletable: !!edge.editable, selectable: !!edge.editable,
        selected: id === focusedEdge, interactionWidth: route.length > 1 ? 10 : 18,
        markerEnd: (active || engineEdge) && !produced ? { type: MarkerType.ArrowClosed, color, width: 11, height: 11 } : undefined,
        ariaLabel: producedLabels ? "职业产出 · " + producedLabels
          : engineEdge && input && output ? `${input.title} → ${output.title}${edge.inactive ? " · 当前未使用" : ""}`
          : board.nodeWorkflow && input?.artifactType && output ? `${dependencyLabel(input.artifactType)} → ${output.title}${unsuitable ? " · 不兼容" : ""}`
            : edge.derived ? "后台处理后的产物交接" : edge.mode ? "审核结果连线" : edge.optional ? "可选输入连线（不连也能跑）" : "产物连线",
        style: { stroke: color, strokeWidth: active ? 1.9 : engineEdge ? 1.25 : 1.4, strokeLinecap: "round" },
        data: { link: edge, spread: (index - (route.length - 1) / 2) * 28,
          flowing: flowing.has(edge),
          remove: edge.editable && canRemoveLink(edge) ? () => setLinksToRemove([edge]) : undefined },
      };
    }));
  }, [board.items, board.nodeWorkflow, canRemoveLink, display, focusedEdge, hoveredEdge, runningIds, selected]);

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    let prior = { width: element.clientWidth, height: element.clientHeight };
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const width = element.clientWidth;
        const height = element.clientHeight;
        const old = prior;
        prior = { width, height };
        if (!old.width || !width || (width === old.width && height === old.height)) return;
        const viewport = getViewport();
        const node = selectedNode ? getNode(selectedNode) : undefined;
        if (node && !node.hidden) {
          const x = viewport.x + (node.position.x + (node.measured?.width || 0) / 2) * viewport.zoom;
          const y = viewport.y + (node.position.y + (node.measured?.height || 0) / 2) * viewport.zoom;
          const clamp = (value: number, size: number) => Math.max(52, Math.min(size - 52, value));
          void setViewport({ ...viewport, x: viewport.x + clamp(x, width) - x, y: viewport.y + clamp(y, height) - y });
        } else {
          void setViewport({ ...viewport, x: viewport.x + (width - old.width) / 2, y: viewport.y + (height - old.height) / 2 });
        }
      });
    });
    observer.observe(element);
    return () => { observer.disconnect(); cancelAnimationFrame(frame); };
  }, [getNode, getViewport, selectedNode, setViewport]);

  useEffect(() => {
    const slot = composerSlot.current;
    const surface = container.current;
    if (!composerVisible || !selectedNode || !slot || !surface) return;

    const selector = ".react-flow__node[data-id=" + CSS.escape(selectedNode) + "]";
    const node = surface.querySelector(selector);
    // Move the current product out from under the dock without changing zoom.
    const keepPreviewVisible = () => {
      const preview = (node ?? surface.querySelector(selector))?.getBoundingClientRect();
      const dock = slot.firstElementChild?.getBoundingClientRect();
      if (!preview || !dock || preview.right <= dock.left || preview.left >= dock.right || preview.top >= dock.bottom) return;
      const top = surface.closest(".workspace-shell")?.querySelector(".workspace-header")?.getBoundingClientRect().bottom ?? 0;
      const dy = Math.min(Math.max(0, preview.bottom - dock.top + 14), Math.max(0, preview.top - top - 12));
      if (dy > 0) {
        const viewport = getViewport();
        void setViewport({ ...viewport, y: viewport.y - dy });
      }
    };
    const observer = new ResizeObserver(keepPreviewVisible);
    observer.observe(slot);
    if (node) observer.observe(node);
    return () => observer.disconnect();
  }, [composerVisible, selectedNode, getViewport, setViewport]);

  const rememberViewport = () => {
    focusedStudioNode.current = undefined;
    saved.current.viewport = getViewport();
    save();
  };

  const finishConnection: OnConnectEnd = (event, state) => {
    if (state.isValid || !state.fromNode || !state.fromHandle) return;
    const pointer = "changedTouches" in event ? event.changedTouches[0] : event;
    if (!pointer) return;
    const dropTarget = document.elementFromPoint(pointer.clientX, pointer.clientY);
    const hit = state.toNode?.id || dropTarget?.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    const originNode = state.fromNode.id;
    const origin = portItemId(originNode);
    const fromOutput = state.fromHandle.type === "source";
    if (hit) {
      if (allowConnections && hit === originNode) return;
      const hitPort = state.toHandle && state.toHandle.type !== state.fromHandle.type;
      const candidate = portItemId(hit);
      const from = fromOutput ? origin : candidate;
      const to = fromOutput ? candidate : origin;
      const wrongPort = (allowConnections && state.toHandle && !hitPort) || (!hitPort && display.cards.has(hit));
      const reason = wrongPort ? "请将输出端口与输入端口相连" : connectionError(from, to);
      if (reason) setIssue({ id: hit, reason, nonce: performance.now() });
      else onConnectCards(from, to);
    } else if (fromOutput && dropTarget?.closest(".react-flow__pane")) {
      const anchor = { x: pointer.clientX, y: pointer.clientY };
      const point = screenToFlowPosition(anchor);
      onAddDownstream?.(origin, freePosition(point, 244, 213), anchor);
    }
  };

  function clearPaneTap() {
    pointerStart.current = undefined;
    previousTap.current = undefined;
  }

  function startPaneTap(event: PointerEvent<HTMLDivElement>) {
    if (!onCreateAt || !event.isPrimary || event.button !== 0 || !isCanvasBackground(event.target)) {
      clearPaneTap();
      return;
    }
    pointerStart.current = { id: event.pointerId, x: event.clientX, y: event.clientY };
  }

  function endPaneTap(event: PointerEvent<HTMLDivElement>) {
    const start = pointerStart.current;
    pointerStart.current = undefined;
    if (!onCreateAt || !start || start.id !== event.pointerId) return;
    const anchor = { x: event.clientX, y: event.clientY };
    if (!isCanvasBackground(event.target) || Math.hypot(anchor.x - start.x, anchor.y - start.y) > paneClickDistance) {
      clearPaneTap();
      return;
    }
    const first = previousTap.current;
    const time = performance.now();
    if (first && first.type === event.pointerType && time - first.time <= doubleTapInterval &&
        Math.hypot(anchor.x - first.x, anchor.y - first.y) <= doubleTapDistance) {
      previousTap.current = undefined;
      createdByPointer.current = { ...anchor, time };
      onCreateAt(screenToFlowPosition(anchor), anchor);
      return;
    }
    previousTap.current = { ...anchor, type: event.pointerType, time };
  }

  function movePaneTap(event: PointerEvent<HTMLDivElement>) {
    if (spotlight.current && event.pointerType !== "touch") {
      const { left, top } = event.currentTarget.getBoundingClientRect();
      spotlight.current.style.transform = `translate3d(${event.clientX - left}px, ${event.clientY - top}px, 0)`;
      spotlight.current.dataset.visible = "true";
    }
    const start = pointerStart.current;
    if (start && start.id === event.pointerId && Math.hypot(event.clientX - start.x, event.clientY - start.y) > paneClickDistance) {
      clearPaneTap();
    }
  }

  function hideSpotlight() {
    spotlight.current?.removeAttribute("data-visible");
  }

  function clearCanvasSelection() {
    focusedStudioNode.current = undefined;
    setFocusedEdge(undefined);
    onSelect(null);
  }

  return <div className={onCreateAt ? "canvas-surface canvas-surface--engine" : "canvas-surface"} ref={container} tabIndex={0}
    onDragOver={event => {
      if (!onAssetDrop || !isAssetDrag(event.dataTransfer)) return;
      event.preventDefault(); event.dataTransfer.dropEffect = "copy";
    }}
    onDrop={event => {
      if (!onAssetDrop || !isAssetDrag(event.dataTransfer)) return;
      event.preventDefault(); event.stopPropagation();
      const asset = consumeAsset(event.dataTransfer);
      const target = event.target instanceof Element ? event.target.closest<HTMLElement>(".react-flow__node") : null;
      if (asset) onAssetDrop(asset, screenToFlowPosition({ x: event.clientX, y: event.clientY }), target?.dataset.id);
    }}
    data-picking-reference={pickingReference || undefined}
    aria-label={onCreateAt ? "工作画布，左键选择，右键拖动，按 Enter 添加节点" : "工作画布，左键选择，右键拖动"}
    onContextMenu={event => {
      if (event.target instanceof Element && event.target.closest(".react-flow__renderer") &&
          !event.target.closest("input, textarea, [contenteditable='true']")) event.preventDefault();
    }} onKeyDown={event => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.target instanceof Element
      && event.currentTarget.contains(event.target) && !event.target.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])")) {
      const key = event.key.toLowerCase();
      if (key === "z" || key === "y") {
        event.preventDefault();
        if (!historyDisabled && !dragStart.current) {
          if (key === "y" || event.shiftKey) history.redo();
          else history.undo();
        }
        return;
      }
    }
    if (readOnly && !onCreateAt) return;
    if (event.target === event.currentTarget && event.key === "Enter" && onCreateAt) {
      event.preventDefault();
      openEngineFromTool();
    }
  }} onClickCapture={pickingReference ? event => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const id = target.closest(".graph-card--engine")?.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    if (!id) return;
    event.preventDefault();
    event.stopPropagation();
    setFocusedEdge(undefined);
    onSelect(portItemId(id));
  } : undefined} onPointerDownCapture={onCreateAt ? startPaneTap : undefined}
    onPointerUpCapture={onCreateAt ? endPaneTap : undefined}
    onPointerEnter={onCreateAt && movePaneTap} onPointerMoveCapture={onCreateAt && movePaneTap}
    onPointerLeave={onCreateAt && hideSpotlight} onPointerCancelCapture={onCreateAt && (() => { hideSpotlight(); clearPaneTap(); })} onDoubleClickCapture={event => {
      if (!isCanvasBackground(event.target)) return;
      const handled = createdByPointer.current;
      const anchor = { x: event.clientX, y: event.clientY };
      if (handled && performance.now() - handled.time <= 150 &&
          Math.hypot(anchor.x - handled.x, anchor.y - handled.y) <= doubleTapDistance) return;
      clearPaneTap();
      if (onCreateAt) onCreateAt(screenToFlowPosition(anchor), anchor);
  }}>
    {onCreateAt && <div className="engine-canvas-light" aria-hidden="true"><span ref={spotlight} /></div>}
    <ReactFlow<GraphNode, WorkflowEdge> nodes={nodes} edges={linksHidden ? [] : edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onNodesChange={onNodesChange}
      connectionLineComponent={ConnectionPreview} connectOnClick={false}
      fitView={!layout.viewport && !board.nodeWorkflow} fitViewOptions={fitOptions} defaultViewport={layout.viewport}
      onlyRenderVisibleElements
      minZoom={largeBoard ? 0.06 : 0.22} maxZoom={2} colorMode="dark" zoomOnDoubleClick={false} edgesReconnectable={false} connectionRadius={24}
      paneClickDistance={paneClickDistance}
      panOnDrag={canvasPanButtons} panActivationKeyCode={null}
      selectionOnDrag={!pickingReference} selectionMode={SelectionMode.Partial}
      nodesConnectable={canConnect}
      onSelectionStart={() => {
        marqueeSelection.current = true;
        clearPaneTap();
        clearCanvasSelection();
      }}
      isValidConnection={link => canConnect && !!link.source && !!link.target && !connectionError(portItemId(link.source), portItemId(link.target))}
      onConnect={({ source, target }) => { if (canConnect) onConnectCards(portItemId(source), portItemId(target)); }}
      onConnectEnd={canConnect ? finishConnection : undefined}
      onEdgeClick={(_, edge) => {
        focusedStudioNode.current = undefined;
        setFocusedEdge(edge.id);
        onSelect(null);
      }}
      onEdgeMouseEnter={(_, edge) => setHoveredEdge(edge.id)}
      onEdgeMouseLeave={() => setHoveredEdge(undefined)}
      onEdgeDoubleClick={(event, edge) => {
        const link = edge.data?.link;
        if (event.button !== 0 || !link || !canRemoveLink(link)) return;
        event.preventDefault();
        event.stopPropagation();
        focusedStudioNode.current = undefined;
        setFocusedEdge(edge.id);
        onSelect(null);
        setLinksToRemove([link]);
      }}
      onBeforeDelete={async ({ nodes: deleting, edges: deletingEdges }) => {
        if (!deleting.length) {
          const links = deletingEdges.flatMap(edge => edge.data && canRemoveLink(edge.data.link) ? [edge.data.link] : []);
          if (links.length) setLinksToRemove(links);
          return false;
        }
        return false;
      }}
      deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
      onNodeClick={(_, node) => {
        if (focusedStudioNode.current !== node.id) focusedStudioNode.current = undefined;
        setFocusedEdge(undefined);
        onSelect(portItemId(node.id));
      }}
      onPaneClick={clearCanvasSelection}
      onNodeDoubleClick={(event, node) => {
        const { previsHref, onOpenTimeline } = node.data.engineActions ?? {};
        if (previsHref || onOpenTimeline) {
          if (!(event.target instanceof Element) || event.target.closest("button, a, input, select, textarea, .react-flow__handle")) return;
          const preview = event.target.closest(".graph-product-frame");
          if (focusedStudioNode.current === node.id && preview) {
            event.preventDefault();
            event.stopPropagation();
            focusedStudioNode.current = undefined;
            if (previsHref) {
              const media = node.data.item.media?.video ? preview.querySelector<HTMLElement>(previsMediaSelector) : undefined;
              if (node.data.engineActions?.onOpenBlender) node.data.engineActions.onOpenBlender();
              else openPrevisFromCanvas(previsHref, media);
            } else {
              rememberViewport();
              onOpenTimeline?.();
            }
            return;
          }
          focusedStudioNode.current = node.id;
        } else {
          focusedStudioNode.current = undefined;
        }
        void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: node.id }], maxZoom: 1.7, duration: 180 });
      }}
      onMove={(_, viewport) => setZoom(viewport.zoom)}
      onMoveEnd={(event, viewport) => {
        if (!event) return;
        focusedStudioNode.current = undefined;
        saved.current.viewport = viewport;
        save();
      }}
      onNodeDragStart={(_, node, dragged) => {
        dragStart.current = Object.fromEntries((dragged.length ? dragged : [node]).map(item => [item.id,
          saved.current.positions[item.id] ?? display.items.find(card => card.id === item.id)?.position ?? item.position]));
      }}
      onNodeDragStop={(_, node, dragged) => {
        const before = dragStart.current;
        dragStart.current = undefined;
        const after: Record<string, Position> = {};
        for (const item of dragged.length ? dragged : [node]) {
          after[item.id] = item.position;
          onMoveNode?.(item.id, item.position);
        }
        Object.assign(saved.current.positions, after);
        save();
        if (before && Object.keys(after).every(id => before[id])
          && Object.entries(after).some(([id, position]) => position.x !== before[id].x || position.y !== before[id].y)) {
          history.record(() => replayPositions(before, after));
        }
      }}>
      <Background variant={BackgroundVariant.Dots} gap={23} size={1.05} color="var(--lc-workspace-grid)" />
      {!!crewLines?.length && <ViewportPortal>
        <svg className="crew-lines" aria-hidden="true" width="1" height="1">
          {crewLines.map((line, i) => {
            const a = nodes.find(n => n.id === display.nodeId(line.fromNode));
            const b = nodes.find(n => n.id === display.nodeId(line.toNode));
            if (!a || !b || a === b) return null;
            const x = a.position.x + (a.measured?.width ?? 220) / 2, y = a.position.y;
            const u = b.position.x + (b.measured?.width ?? 220) / 2, v = b.position.y;
            const top = Math.min(y, v) - 66 - i * 22;
            return <g key={line.id} data-active={line.status === "discussing"}>
              <path d={["M", x, y, "C", x, top, u, top, u, v].join(" ")} />
              <text x={x} y={y - 12 - i * 18}>{line.status === "discussing" ? "讨论中" :
                line.status === "rework" ? "建议返工" : line.status === "escalated" ? "待协调" :
                line.status === "agreed" ? "意见一致" : line.status === "paused" ? "已暂停" : "待讨论"}</text>
            </g>;
          })}
        </svg>
      </ViewportPortal>}
      {!!previewNodes?.length && <ViewportPortal>
        {previewNodes.map(node => <div key={node.id} className="director-canvas-preview"
          style={{ left: node.position.x, top: node.position.y }} aria-hidden="true">
          <FileText size={15} /><span>{node.title}</span>
        </div>)}
      </ViewportPortal>}
      {showMap && <MiniMap pannable zoomable className="canvas-minimap" nodeColor="#536875" maskColor="rgba(10,14,19,.55)" />}
    </ReactFlow>
    {renameDraft && renameItem && renameArtifact && <Modal open title="重命名产物" className="graph-rename-dialog"
      onOpenChange={open => { if (!open) setRenameDraft(undefined); }}>
      <form className="run-form" onSubmit={event => {
        event.preventDefault();
        const name = renameDraft.name.trim();
        if (!name || name === renameItem.title) return;
        onRenameArtifact?.(renameDraft.id, renameDraft.type, name);
        setRenameDraft(undefined);
      }}>
        <label>产物名称<input autoFocus maxLength={80} value={renameDraft.name}
          onFocus={event => event.currentTarget.select()}
          onChange={event => setRenameDraft({ ...renameDraft, name: event.currentTarget.value })} /></label>
        <div className="form-actions">
          <Button type="button" variant="ghost" onClick={() => setRenameDraft(undefined)}>取消</Button>
          <Button type="submit" variant="primary" disabled={!renameDraft.name.trim() || renameDraft.name.trim() === renameItem.title}>保存</Button>
        </div>
      </form>
    </Modal>}
    {!!linksToRemove.length && <Modal open onOpenChange={open => { if (!open) setLinksToRemove([]); }}
      title="删除连线？" description={linksToRemove.length === 1
        ? (board.items.find(item => item.id === linksToRemove[0].from)?.title ?? "起点") + " → " +
          (board.items.find(item => item.id === linksToRemove[0].to)?.title ?? "终点")
        : `将删除选中的 ${linksToRemove.length} 条连线。`}>
      <div className="run-form"><div className="form-actions">
        <Button type="button" variant="ghost" onClick={() => setLinksToRemove([])}>取消</Button>
        <Button type="button" variant="primary" onClick={() => {
          const links = linksToRemove.filter(canRemoveLink);
          if (links.length) onRemoveLinks(links);
          setLinksToRemove([]);
          setFocusedEdge(undefined);
        }}>删除连线</Button>
      </div></div>
    </Modal>}
    {composerVisible && <div className="canvas-composer-slot" ref={composerSlot}>{composer}</div>}
    <div className={`canvas-controls ${onCreateAt ? "studio-glass" : "glass"}`} role="group" aria-label="画布工具">
      <Button type="button" variant="ghost" className="icon-button" aria-label="撤销" title="撤销 (Ctrl+Z)"
        disabled={historyDisabled || !history.canUndo} onClick={history.undo}><Undo2 size={16} /></Button>
      <Button type="button" variant="ghost" className="icon-button" aria-label="重做" title="重做 (Ctrl+Shift+Z)"
        disabled={historyDisabled || !history.canRedo} onClick={history.redo}><Redo2 size={16} /></Button>
      <Button type="button" variant="ghost" className="icon-button" aria-label="隐藏连线"
        title={linksHidden ? "显示连线" : "隐藏连线"} aria-pressed={linksHidden} onClick={toggleLinks}>
        {linksHidden ? <EyeOff size={16} /> : <Eye size={16} />}
      </Button>
      <span className="control-separator" />
      <Button variant="ghost" className="icon-button" aria-label="缩小" onClick={() => void zoomOut({ duration: 120 }).then(rememberViewport)}><Minus size={15} /></Button>
      <span className="zoom-value">{Math.round(zoom * 100)}%</span>
      <Button variant="ghost" className="icon-button" aria-label="放大" onClick={() => void zoomIn({ duration: 120 }).then(rememberViewport)}><Plus size={15} /></Button>
      <span className="control-separator" />
      <Button variant="ghost" className="icon-button" aria-label="适应全部" onClick={() => void fitView({ ...fitOptions, padding: getFitPadding(), duration: 150 }).then(rememberViewport)}><Focus size={16} /></Button>
      <Button variant="ghost" className="icon-button" aria-label="小地图" aria-pressed={showMap} onClick={() => setShowMap(!showMap)}><MapIcon size={15} /></Button>
      {onContinuity && <Button type="button" variant="ghost" className="icon-button" aria-label="整集场记"
        aria-pressed={!!continuityOpen} title="整集场记" onClick={onContinuity}><ClipboardList size={16} /></Button>}
      {onLocateIssue && <>
        <span className="control-separator" />
        <Button type="button" variant="ghost" className="icon-button canvas-locate-issue" aria-label="定位待处理节点"
          title="定位待处理节点" onClick={onLocateIssue}><CircleAlert size={16} /></Button>
      </>}
      {!!display.sections?.length && <details className="canvas-sections" ref={sectionMenu} onKeyDown={event => {
        if (event.key === "Escape" && sectionMenu.current) sectionMenu.current.open = false;
      }}>
        <summary>定位工序</summary>
        <div className="glass">{display.sections.map(section => {
          const nodes = section.itemIds.map(id => ({ id }));
          return <Button key={section.title} type="button" variant="ghost" disabled={!nodes.length} onClick={() => {
            if (sectionMenu.current) sectionMenu.current.open = false;
            void fitView({ ...fitOptions, padding: getFitPadding(), nodes, maxZoom: 1.2, duration: 180 }).then(rememberViewport);
          }}>{section.title}</Button>;
        })}</div>
      </details>}
    </div>
    {board.items.length === 0 && emptyHint && <p className="canvas-empty">{emptyHint}</p>}
    <CanvasStats board={board} running={runningIds} />
  </div>;
}

export function ProductionCanvas(props: CanvasProps) {
  return <ReactFlowProvider key={props.board.id}><Canvas key={props.board.id} {...props} /></ReactFlowProvider>;
}
