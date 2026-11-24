import {
  type FitViewOptions, type OnConnectEnd,
  Background, BackgroundVariant, Handle, MarkerType, MiniMap, Position as Port, ReactFlow, ReactFlowProvider,
  useConnection, useNodesInitialized, useNodesState, useReactFlow, useUpdateNodeInternals, type Node, type NodeProps,
} from "@xyflow/react";
import { ArrowUpRight, Boxes, Clapperboard, Crosshair, FileText, Focus, Map as MapIcon, Maximize2, Minus, Plus, ImageIcon, Upload, Waves } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button } from "../../shared/ui/primitives";
import { RolePicker } from "../crew/RolePicker";
import type { CrewRole } from "../crew/roles";
import { dependencyLabel, type DependencyDirection } from "../crew/dependencies";
import { statusLabel, type Board, type BoardEdge, type BoardItem, type Position } from "../../shared/workspace";
import { candidateRole, canvasLayoutKey, downstreamOptions, planInsertion, readCanvasLayout, roleArtifactTypes } from "./graphDraft";
import { ConnectionPreview, WorkflowCurve, type WorkflowEdge } from "./WorkflowEdges";
import { activeGroupMember, assetProductOptions, type groupWorkflow, type GroupCard } from "./workflowPresentation";
import { acceptsWorkflowInput, hasWorkflowConsumer, storyboardArtist, workflowPorts, workflowShotList } from "./workflowContracts";

type GraphNode = Node<{
  item: BoardItem; issue?: string; shakeId?: number; dependency?: DependencyDirection;
  group?: GroupCard;
  activeMember?: string | null;
  selectMember?: (id: string) => void;
  openOutput?: (id: string, port: HTMLElement) => void;
  openArtifact?: (id: string) => void;
  togglePlan?: (toggle: string) => void;
  downstreamLinked?: boolean;
}, "production">;
type CanvasProps = {
  getFitPadding: () => FitViewOptions["padding"];
  board: Board;
  display: ReturnType<typeof groupWorkflow>;
  selected: string | null;
  onSelect: (id: string | null) => void;
  onOpenArtifact?: (id: string) => void;
  onAddRole: (id: string, position: Position, from?: string) => void;
  roles: CrewRole[];
  highlights?: Record<string, DependencyDirection>;
  onImport: () => void;
  composer?: ReactNode;
  onCreateProduct: (ownerId: string, position: Position, type: string) => string | undefined;
  onUploadProduct: (position: Position) => void;
  onAddFrame?: (position: Position) => void;
  onInsertRole: (edge: BoardEdge, id: string, position: Position) => void;
  onDeleteCards: (ids: string[]) => void;
  connectionError: (from: string, to: string) => string;
  onConnectCards: (from: string, to: string) => void;
  onRemoveLinks: (links: Array<{ from: string; to: string }>) => void;
  readOnly?: boolean;
  onTogglePlan?: (toggle: string) => void;
};

function ProductionNode({ id, data, selected }: NodeProps<GraphNode>) {
  const { group, activeMember, selectMember, issue, shakeId, dependency, openOutput, openArtifact, togglePlan, downstreamLinked } = data;
  const item = activeGroupMember(group, activeMember) ?? data.item;
  const title = group?.title || item.title;
  const portLabel = group?.members.find(member => member.item.id === item.id)?.label ?? title;
  const crewCard = data.item.kind === "crew";
  const Icon = item.kind === "film" || item.media?.video ? Clapperboard : item.kind === "data" ? FileText : ImageIcon;
  const portState = useConnection(connection => connection.fromNode?.id === id ? "origin"
    : connection.toNode?.id === id ? (connection.isValid ? "target" : "invalid") : "");
  const portType = useConnection(connection => connection.fromNode?.id === id ? connection.fromHandle?.type
    : connection.toNode?.id === id ? connection.toHandle?.type : undefined);
  const updateNodeInternals = useUpdateNodeInternals();
  useEffect(() => { updateNodeInternals(id); }, [id, item.id, group?.members.length, shakeId, updateNodeInternals]);
  const portClass = (type: "source" | "target") => portState && portType === type ? "port-" + portState : undefined;
  const action = item.kind === "crew" && !item.artifactType ? "新建产物" : "连接下游";
  const input = <Handle type="target" position={Port.Left} title={portLabel + " · 输入"} className={portClass("target")} />;
  const output = <Handle type="source" position={Port.Right} role="button" tabIndex={0} className={portClass("source")}
    aria-label={action + " · " + portLabel} title={portLabel + " · " + action}
    onClick={event => { event.stopPropagation(); openOutput?.(item.id, event.currentTarget); }}
    onKeyDown={event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      event.stopPropagation();
      openOutput?.(item.id, event.currentTarget);
    }} />;
  const groupPorts = group && <div className="graph-group-ports">{input}{output}</div>;
  const visualKind = group?.members.find(member => member.item.kind === "scene" || member.item.kind === "shot")?.item.kind ?? data.item.kind;
  const mediaCard = item.kind === "crew" && ["shot.video", "episode.master", "shot.image", "scene.image", "cover.image",
    "character.anchor_set", "shot.voice", "shot.music"].includes(item.artifactType || "");
  const audio = item.artifactType === "shot.voice" || item.artifactType === "shot.music";
  const documentCard = !!openArtifact && crewCard && !mediaCard;
  const terminal = !!openArtifact && !hasWorkflowConsumer(item.artifactType) && !downstreamLinked;
  const ports = openArtifact && workflowPorts(item.roleId, item.artifactType);
  const showInput = !openArtifact || !!(ports && ports.required.length + ports.optional.length);
  const summary = item.workflowCard;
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
  return <>
    {!group && showInput && input}
    <article key={shakeId} className={["graph-card", "graph-card--" + visualKind, !crewCard && "graph-product", group && "graph-card--group",
      mediaCard && "graph-card--workflow-camera", documentCard && "graph-card--workflow-document",
      item.artifactType === "episode.master" && !!openArtifact && "graph-card--workflow-master",
      selected && (crewCard ? "graph-card--selected" : "graph-product--selected"), issue && "graph-card--invalid",
      dependency && "graph-dependency-" + dependency, item.skipped && "graph-card--plan-skipped"].filter(Boolean).join(" ")} aria-label={title}>
      {crewCard ? <div className={group ? "graph-group-crew" : "graph-crew-content"}>
        {groupPorts}
        <span className="crew-mark"><Boxes size={16} /></span>
        <div className="crew-copy">
          <div title={title}>{title}</div><small>{data.item.label}{terminal ? " · 交付件" : ""}</small>
          {item.workflowPreview && <small className="workflow-node-preview" title={item.workflowPreview}>{item.workflowPreview}</small>}
        </div>
        {planToggle}
        <span className={"state-dot state-dot--" + data.item.status} title={statusLabel[data.item.status]} />
      </div> : <>
        <div className="graph-card-title" title={title + " · 双击聚焦预览"}>
          <Icon size={14} />
          <span>{title}</span>{planToggle}<span className={"state-dot state-dot--" + item.status} title={statusLabel[item.status]} />
        </div>
        <div className="graph-frame-wrap">
          {groupPorts}
          <div className="graph-product-frame">
            {item.media ? <MediaPreview key={item.media.image || item.media.video} media={item.media} compact={item.kind !== "scene"} />
              : <div className={"graph-placeholder" + (item.kind === "data" && group ? " graph-placeholder--document" : "")}><Icon size={23} />
                <span>{item.upload?.name || item.workflowPreview || item.document?.slice(0, 110) || statusLabel[item.status]}</span></div>}
            {openMedia}
          </div>
          {item.versionBadge && <div className="graph-version">{item.versionBadge}</div>}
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
    {!group && !terminal && output}
    {issue && <div className="connection-issue" role="status">{issue}</div>}
  </>;
}

const nodeTypes = { production: ProductionNode };
const edgeTypes = { workflow: WorkflowCurve };
const edgeId = (edge: BoardEdge) => `${edge.from}>${edge.to}`;
const fitOptions = { padding: { x: "16px", top: "140px", bottom: "82px" } as const, maxZoom: 0.95 };

function Canvas({ board, display, selected, onSelect, onOpenArtifact, onAddRole, roles, highlights, onImport, getFitPadding,
  composer, onCreateProduct, onUploadProduct, onAddFrame, onInsertRole, onDeleteCards, connectionError, onConnectCards, onRemoveLinks,
  readOnly, onTogglePlan }: CanvasProps) {
  const selectedNode = selected ? display.nodeId(selected) : null;
  const [activeMembers, setActiveMembers] = useState<Record<string, string>>({});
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
  const container = useRef<HTMLDivElement>(null);
  const composerSlot = useRef<HTMLDivElement>(null);
  const { fitView, screenToFlowPosition, getViewport, getNode, getNodes, setViewport, zoomIn, zoomOut } = useReactFlow<GraphNode>();
  const nodesInitialized = useNodesInitialized();
  const fitOnOpen = useRef(!!(board.nodeWorkflow || readOnly) && !layout.viewport && board.items.length > 0);
  useEffect(() => {
    if (!fitOnOpen.current || !nodesInitialized) return;
    fitOnOpen.current = false;
    void fitView({ ...fitOptions, padding: getFitPadding() });
  }, [fitView, getFitPadding, nodesInitialized]);
  const [picker, setPicker] = useState<{ point: Position; position: Position; from?: string; edge?: BoardEdge }>();
  const [focusedEdge, setFocusedEdge] = useState<string>();
  const [hoveredEdge, setHoveredEdge] = useState<string>();
  const [newProduct, setNewProduct] = useState<string>();
  const sectionMenu = useRef<HTMLDetailsElement>(null);
  const largeBoard = board.items.length > 40;
  const composerVisible = !!composer && !picker;
  const pickerSource = picker?.from ? board.items.find(item => item.id === picker.from) : undefined;
  const outputsPicker = pickerSource?.kind === "crew" && !board.nodeWorkflow;
  const downstream = pickerSource && !outputsPicker ? downstreamOptions(board, roles, pickerSource.id) : undefined;
  const insertion = picker?.edge;
  const insertionPlans = insertion ? roles.map(role => ({ id: role.id, plan: planInsertion(board, roles, insertion, candidateRole(role)) })) : undefined;
  const roleReasons: Record<string, string> | undefined = insertionPlans ? Object.fromEntries(insertionPlans.map(({ id, plan }) =>
    [id, typeof plan === "string" ? plan : ""])) : downstream ? Object.fromEntries(roles.map(role => [role.id,
    downstream.roles.find(entry => entry.role.id === role.id)?.reason ?? "没有匹配的输入或此连接会产生循环",
  ])) : undefined;
  const insertionLabels = { replace: "替换原线", supplement: "补充输入", review: "增加审核", branch: "添加分支" } as const;
  const insertionDetails = Object.fromEntries((insertionPlans || []).flatMap(({ id, plan }) => typeof plan === "string" ? [] : [
    [id, { label: insertionLabels[plan.kind], output: board.nodeWorkflow ? plan.output.label : plan.output.title }],
  ]));

  const openRolePicker = useCallback((clientX?: number, clientY?: number, from?: string, placement?: Position) => {
    const bounds = container.current?.getBoundingClientRect();
    if (!bounds) return;
    const x = clientX ?? bounds.left + bounds.width / 2;
    const y = clientY ?? bounds.top + bounds.height * .4;
    const position = placement ?? screenToFlowPosition({ x, y });
    const localX = x - bounds.left;
    const pickerWidth = Math.min(294, bounds.width - 16);
    const left = from && localX + pickerWidth > bounds.width - 8 ? localX - pickerWidth - 28 : localX;
    setPicker({ point: { x: left, y: y - bounds.top - (from ? 18 : 0) }, position, from });
  }, [screenToFlowPosition]);

  const freePosition = useCallback((point: Position, width: number, height: number) => {
    const position = { ...point };
    const gap = 22;
    for (const node of [...getNodes()].sort((a, b) => a.position.y - b.position.y)) {
      const { x, y } = node.position;
      const right = x + (node.measured?.width || 180);
      const bottom = y + (node.measured?.height || 72);
      if (position.x < right + gap && position.x + width + gap > x &&
        position.y < bottom + gap && position.y + height + gap > y) position.y = bottom + gap;
    }
    return position;
  }, [getNodes]);

  const toolbarPoint = () => {
    const bounds = container.current?.getBoundingClientRect();
    if (!bounds) return { x: 40, y: 144 };
    return screenToFlowPosition({ x: bounds.left + bounds.width * .38, y: bounds.top + bounds.height * .35 });
  };
  const tools = [
    { label: "添加职业", icon: Boxes, action: () => {
      const bounds = container.current?.getBoundingClientRect();
      if (bounds) openRolePicker(bounds.left + 68, bounds.top + bounds.height * .29, undefined, toolbarPoint());
    } },
    { label: board.nodeWorkflow ? "添加文本来源" : "导入剧本", icon: FileText,
      action: board.nodeWorkflow ? () => onUploadProduct(freePosition(toolbarPoint(), 260, 140)) : onImport },
    onAddFrame ? { label: "添加首帧素材", icon: ImageIcon,
      action: () => onAddFrame(freePosition(toolbarPoint(), 320, 205)) }
      : { label: "上传产物", icon: Upload, action: () => onUploadProduct(freePosition(toolbarPoint(), 320, 205)) },
  ];

  const createAt = useCallback((ownerId: string, position: Position, type: string) => {
    const width = type === "scene.image" ? 337 : 244;
    const id = onCreateProduct(ownerId, freePosition(position, width, 242), type);
    setNewProduct(id);
    setPicker(undefined);
    setFocusedEdge(undefined);
  }, [freePosition, onCreateProduct]);

  const chooseOutput = useCallback((id: string, x: number, y: number, position?: Position) => {
    const source = board.items.find(item => item.id === id);
    if (source?.kind === "crew" && !board.nodeWorkflow) {
      const outputs = assetProductOptions(roleArtifactTypes(roles.find(role => role.id === source.roleId)));
      if (outputs.length === 1) {
        createAt(id, position ?? screenToFlowPosition({ x, y }), outputs[0].type);
        return;
      }
    }
    openRolePicker(x, y, id, position);
  }, [board.items, board.nodeWorkflow, createAt, openRolePicker, roles, screenToFlowPosition]);

  const openOutput = useCallback((id: string, port: HTMLElement) => {
    if (readOnly) return;
    const bounds = port.getBoundingClientRect();
    const node = getNode(display.nodeId(id));
    const position = node ? {
      x: node.position.x + (node.measured?.width || 0) + 72,
      y: node.position.y + Math.max(0, ((node.measured?.height || 0) - 56) / 2),
    } : undefined;
    chooseOutput(id, bounds.right + 10, bounds.top, position);
  }, [chooseOutput, display, getNode, readOnly]);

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
    data: { item, openOutput, openArtifact: onOpenArtifact, togglePlan: onTogglePlan, downstreamLinked: board.edges.some(edge => edge.from === item.id),
      group: display.cards.get(item.id), activeMember: portItemId(item.id), selectMember: onSelect },
    ariaLabel: display.cards.get(item.id)?.title || item.title,
    position: layout.positions[item.id] || item.position, selected: item.id === selectedNode,
  })));

  useEffect(() => {
    if (!newProduct || !container.current) return;
    const node = nodes.find(item => item.id === newProduct);
    if (!node?.measured?.width || !node.measured.height) return;
    setNewProduct(undefined);
    const surface = container.current.getBoundingClientRect();
    const card = container.current.querySelector(`.react-flow__node[data-id=${CSS.escape(newProduct)}]`)?.getBoundingClientRect();
    if (!card) return;
    const header = container.current.closest(".workspace-shell")?.querySelector(".workspace-header")?.getBoundingClientRect();
    const dock = composerSlot.current?.firstElementChild?.getBoundingClientRect();
    const overlapsDock = dock && card.left < dock.right && card.right > dock.left && card.bottom > dock.top;
    if (card.left < surface.left + 16 || card.right > surface.right - 16 ||
      card.top < (header?.bottom ?? surface.top) + 16 || card.bottom > surface.bottom - 70 || overlapsDock) {
      void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: newProduct }], maxZoom: getViewport().zoom, duration: 180 });
    }
  }, [newProduct, nodes, fitView, getFitPadding, getViewport]);

  const save = useCallback(() => {
    try { localStorage.setItem(storeKey, JSON.stringify(saved.current)); } catch { /* storage can be disabled */ }
  }, [storeKey]);

  useEffect(() => {
    setNodes(previous => {
      const byId = new Map(previous.map(node => [node.id, node]));
      return display.items.map(item => {
        const group = display.cards.get(item.id);
        const directions = group?.members.map(member => highlights?.[member.item.id]) ?? [highlights?.[item.id]];
        const upstream = directions.includes("input") || directions.includes("both");
        const downstream = directions.includes("output") || directions.includes("both");
        return {
          ...byId.get(item.id),
          id: item.id, type: "production", ariaLabel: group?.title || item.title,
          data: { item, openOutput, openArtifact: onOpenArtifact, togglePlan: onTogglePlan, downstreamLinked: board.edges.some(edge => edge.from === item.id),
            group, activeMember: portItemId(item.id), selectMember: onSelect,
            dependency: upstream && downstream ? "both" : upstream ? "input" : downstream ? "output" : undefined,
            issue: issue?.id === item.id ? issue.reason : undefined, shakeId: issue?.id === item.id ? issue.nonce : undefined },
          position: byId.get(item.id)?.position || saved.current.positions[item.id] || item.position,
          selected: item.id === selectedNode,
        };
      });
    });
  }, [display, portItemId, selectedNode, setNodes, issue, highlights, onSelect, onOpenArtifact, onTogglePlan, openOutput, board.edges]);

  const openInsertion = useCallback((edge: BoardEdge, x: number, y: number) => {
    const root = container.current?.getBoundingClientRect();
    if (!root) return;
    const at = screenToFlowPosition({ x, y });
    setPicker({ point: { x: x - root.left + 10, y: y - root.top + 8 },
      position: { x: at.x - 195, y: at.y + 105 }, edge });
  }, [screenToFlowPosition]);
  const edges = useMemo<WorkflowEdge[]>(() => {
    const routes = new Map<string, typeof display.edges>();
    const items = new Map(board.items.map(item => [item.id, item]));
    for (const edge of display.edges) {
      const key = `${display.nodeId(edge.from)}>${display.nodeId(edge.to)}`;
      const route = routes.get(key) ?? [];
      route.push(edge);
      routes.set(key, route);
    }
    return [...routes.values()].flatMap(route => route.map((edge, index) => {
      const source = display.nodeId(edge.from), target = display.nodeId(edge.to);
      const produced = edge.producedMembers;
      const id = produced ? `${edge.from}>${target}@production` : edgeId(edge);
      const active = id === focusedEdge || id === hoveredEdge || edge.from === (picker?.from || selected)
        || edge.to === selected || (selected !== null && produced?.includes(selected));
      const input = items.get(edge.from);
      const output = items.get(edge.to);
      const unsuitable = board.nodeWorkflow && !!input?.artifactType && !acceptsWorkflowInput(output?.roleId, output?.artifactType, input.artifactType);
      const color = unsuitable ? "#e28a77"
        : edge.mode ? (active ? "#e9c791" : "#ae936a") : active ? "#85d6cc" : edge.derived ? "#425762" : edge.optional ? "#57707d" : "#657f8c";
      const producedLabels = produced && display.cards.get(target)?.members
        .filter(member => produced.includes(member.item.id)).map(member => member.label).join("、");
      return { id, source, target,
        type: "workflow", deletable: !!edge.editable, selectable: !!edge.editable,
        selected: id === focusedEdge, interactionWidth: route.length > 1 ? 10 : 18,
        markerEnd: active && !produced ? { type: MarkerType.Arrow, color, width: 8, height: 8 } : undefined,
        ariaLabel: producedLabels ? "职业产出 · " + producedLabels
          : board.nodeWorkflow && input?.artifactType && output ? `${dependencyLabel(input.artifactType)} → ${output.title}${unsuitable ? " · 不兼容" : ""}`
            : edge.derived ? "后台处理后的产物交接" : edge.mode ? "审核结果连线" : edge.optional ? "可选输入连线（不连也能跑）" : "产物连线",
        style: { stroke: color, strokeWidth: active ? 2 : 1.4, strokeLinecap: "round", strokeDasharray: edge.mode || edge.derived || edge.optional || unsuitable ? "5 4" : undefined },
        data: { link: edge, spread: (index - (route.length - 1) / 2) * 28,
          insert: edge.editable && !edge.mode && !unsuitable ? (x, y) => openInsertion(edge, x, y) : undefined,
          remove: edge.editable ? () => { setFocusedEdge(undefined); onRemoveLinks([edge]); } : undefined },
      };
    }));
  }, [board.items, board.nodeWorkflow, display, focusedEdge, hoveredEdge, onRemoveLinks, openInsertion, picker?.from, selected]);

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

  const rememberViewport = () => { saved.current.viewport = getViewport(); save(); };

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
      const hitPort = state.toHandle && state.toHandle.type !== state.fromHandle.type;
      const candidate = portItemId(hit);
      const from = fromOutput ? origin : candidate;
      const to = fromOutput ? candidate : origin;
      const reason = !hitPort && display.cards.has(hit) ? "请连接到卡片侧边的端口" : connectionError(from, to);
      if (reason) setIssue({ id: hit, reason, nonce: performance.now() });
      else onConnectCards(from, to);
    } else if (fromOutput && dropTarget?.closest(".react-flow__pane")) {
      const point = screenToFlowPosition({ x: pointer.clientX, y: pointer.clientY });
      const originPort = container.current?.querySelector<HTMLElement>(`.react-flow__node[data-id=${CSS.escape(originNode)}] .react-flow__handle-right`);
      const rect = originPort?.getBoundingClientRect();
      chooseOutput(origin, rect?.right ?? pointer.clientX, rect ? rect.top + rect.height / 2 : pointer.clientY, point);
    }
  };

  return <div className="canvas-surface" ref={container} tabIndex={0} aria-label="工作画布，按 Enter 新建职业" onKeyDown={event => {
    if (readOnly) return;
    if (event.target === event.currentTarget && event.key === "Enter" && !picker) {
      event.preventDefault();
      openRolePicker();
    }
  }} onDoubleClick={event => {
    if (readOnly) return;
    if (event.target instanceof Element && event.target.closest(".react-flow__pane")) openRolePicker(event.clientX, event.clientY);
  }}>
    <ReactFlow<GraphNode, WorkflowEdge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onNodesChange={onNodesChange}
      connectionLineComponent={ConnectionPreview} connectOnClick={false}
      fitView={!layout.viewport && !board.nodeWorkflow} fitViewOptions={fitOptions} defaultViewport={layout.viewport}
      minZoom={largeBoard ? 0.06 : 0.22} maxZoom={2} colorMode="dark" zoomOnDoubleClick={false} edgesReconnectable={false} connectionRadius={24}
      nodesConnectable={!readOnly}
      isValidConnection={link => !readOnly && !!link.source && !!link.target && !connectionError(portItemId(link.source), portItemId(link.target))}
      onConnect={({ source, target }) => { if (!readOnly) onConnectCards(portItemId(source), portItemId(target)); }} onConnectEnd={readOnly ? undefined : finishConnection}
      onEdgesDelete={links => onRemoveLinks(links.flatMap(edge => edge.data ? [edge.data.link] : []))}
      onEdgeClick={(_, edge) => { setFocusedEdge(edge.id); setPicker(undefined); onSelect(null); }}
      onEdgeMouseEnter={(_, edge) => setHoveredEdge(edge.id)}
      onEdgeMouseLeave={() => setHoveredEdge(undefined)}
      onEdgeContextMenu={(event, edge) => {
        if (readOnly) return;
        const link = edge.data?.link;
        if (!link?.editable || link.mode) return;
        event.preventDefault();
        setFocusedEdge(edge.id);
        onSelect(null);
        openInsertion(link, event.clientX, event.clientY);
      }}
      onBeforeDelete={async ({ nodes: deleting }) => {
        if (!deleting.length) return true;
        if (readOnly) return false;
        onDeleteCards(deleting.flatMap(node => node.data.group?.members.map(member => member.item.id) ?? [node.id]));
        return false;
      }}
      deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
      onNodeClick={(_, node) => {
        setFocusedEdge(undefined);
        setPicker(undefined);
        onSelect(portItemId(node.id));
      }}
      onPaneClick={() => { setFocusedEdge(undefined); setPicker(undefined); onSelect(null); }}
      onNodeDoubleClick={(_, node) => {
        void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: node.id }], maxZoom: 1.7, duration: 180 });
      }}
      onMove={(_, viewport) => setZoom(viewport.zoom)}
      onMoveEnd={(event, viewport) => { if (event) { saved.current.viewport = viewport; save(); } }}
      onNodeDragStop={(_, node) => { saved.current.positions[node.id] = node.position; save(); }}>
      <Background variant={BackgroundVariant.Dots} gap={23} size={1.05} color="var(--lc-workspace-grid)" />
      {showMap && <MiniMap pannable zoomable className="canvas-minimap" nodeColor="#536875" maskColor="rgba(10,14,19,.55)" />}
    </ReactFlow>
    {!readOnly && <div className="canvas-tool-rail glass" role="group" aria-label="画布工具">
      {tools.map(({ label, icon: Icon, action }) => <Button key={label} type="button" variant="ghost" className="canvas-tool" aria-label={label}
        onClick={() => { setPicker(undefined); action(); }}>
        <span className="canvas-tool-icon" aria-hidden="true"><Icon size={17} strokeWidth={1.8} /></span>
        <span className="canvas-tool-label" aria-hidden="true">{label}</span>
      </Button>)}
    </div>}
    {picker && <RolePicker key={picker.from || (insertion ? edgeId(insertion) : "roles")}
      roles={outputsPicker ? [] : downstream ? roles.filter(role => board.nodeWorkflow
        ? role.id !== storyboardArtist || !workflowShotList(board.items)
        : ![...downstream.targets, ...downstream.linked].some(item => item.roleId === role.id)) : roles}
      placed={new Set(board.nodeWorkflow ? (workflowShotList(board.items) ? [storyboardArtist] : [])
        : board.items.filter(item => item.kind === "crew").map(item => item.roleId))}
      roleReasons={roleReasons}
      outputs={pickerSource && outputsPicker ? {
        source: pickerSource, items: assetProductOptions(roleArtifactTypes(roles.find(role => role.id === pickerSource.roleId))),
        onCreate: type => createAt(pickerSource.id, picker.position, type),
      } : undefined}
      insertion={insertion ? {
        path: (board.items.find(item => item.id === insertion.from)?.title || "起点") + " → " +
          (board.items.find(item => item.id === insertion.to)?.title || "终点"),
        details: insertionDetails,
      } : undefined}
      onUpload={!insertion && !pickerSource ? () => { onUploadProduct(picker.position); setPicker(undefined); } : undefined}
      onAddFrame={onAddFrame && !insertion && !pickerSource ? () => { onAddFrame(picker.position); setPicker(undefined); } : undefined}
      uploadLabel={board.nodeWorkflow ? "添加文本来源" : undefined}
      downstream={pickerSource && downstream ? {
        source: pickerSource, targets: downstream.targets, choices: Object.fromEntries(downstream.roles.map(row => [row.role.id, row.artifactType])),
        onConnect: id => { onConnectCards(pickerSource.id, id); setPicker(undefined); onSelect(pickerSource.id); },
      } : undefined}
      point={picker.point} onClose={() => {
        setPicker(undefined);
        container.current?.focus({ preventScroll: true });
      }} onChoose={id => {
        const existing = board.nodeWorkflow
          ? id === storyboardArtist && workflowShotList(board.items)
          : board.items.find(item => item.kind === "crew" && item.roleId === id);
        if (insertion) {
          onInsertRole(insertion, id, freePosition(picker.position, 455, 174));
          setFocusedEdge(undefined);
        } else if (existing) {
          onSelect(existing.id);
          void fitView({ ...fitOptions, padding: getFitPadding(), nodes: [{ id: existing.id }], duration: 150 });
        } else {
          onAddRole(id, freePosition(picker.position, board.nodeWorkflow ? 244 : 167, board.nodeWorkflow ? 112 : 56),
            roleReasons?.[id] ? undefined : picker.from);
        }
        setPicker(undefined);
      }} />}
    {composerVisible && <div className="canvas-composer-slot" ref={composerSlot}>{composer}</div>}
    <div className="canvas-controls glass">
      <Button variant="ghost" className="icon-button" aria-label="缩小" onClick={() => void zoomOut({ duration: 120 }).then(rememberViewport)}><Minus size={15} /></Button>
      <span className="zoom-value">{Math.round(zoom * 100)}%</span>
      <Button variant="ghost" className="icon-button" aria-label="放大" onClick={() => void zoomIn({ duration: 120 }).then(rememberViewport)}><Plus size={15} /></Button>
      <span className="control-separator" />
      <Button variant="ghost" className="icon-button" aria-label="适应全部" onClick={() => void fitView({ ...fitOptions, padding: getFitPadding(), duration: 150 }).then(rememberViewport)}><Focus size={16} /></Button>
      <Button variant="ghost" className="icon-button" aria-label="小地图" aria-pressed={showMap} onClick={() => setShowMap(!showMap)}><MapIcon size={15} /></Button>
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
    {board.items.length === 0 && !picker && <p className="canvas-empty">双击画布添加职业</p>}
    <div className="canvas-stats"><Crosshair size={13} />{readOnly ? `${board.items.length} 个节点 · ${board.edges.length} 条连线`
      : board.nodeWorkflow ? `${board.items.length} 个节点` : board.sections?.length
      ? `${board.items.filter(item => item.kind === "crew" && roles.some(role => role.id === item.roleId)).length} 职业`
      : `${display.items.filter(item => item.kind === "scene" || display.cards.get(item.id)?.members.some(member => member.item.kind === "scene")).length} 场 · ${display.items.filter(item => item.kind === "shot").length} 镜`}</div>
  </div>;
}

export function ProductionCanvas(props: CanvasProps) {
  return <ReactFlowProvider key={props.board.id}><Canvas key={props.board.id} {...props} /></ReactFlowProvider>;
}
