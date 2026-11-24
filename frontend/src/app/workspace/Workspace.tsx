import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { FitViewOptions } from "@xyflow/react";
import {
  ChevronDown, FolderClosed, Play, Plus,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { openWorkspaceLocation, replaceWorkspaceLocation, useWorkspaceLocation } from "../AppNavigation";
import { WorkspaceShell } from "./WorkspaceShell";
import { ProductionCanvas } from "../../features/canvas/ProductionCanvas";
import type { Board, BoardEdge, BoardItem, Position } from "../../shared/workspace";
import { episodeCanvasRoles, roleItem, roles, type CrewRole, type TextModel } from "../../features/crew/roles";
import { demoBoards } from "./demo";
import { displayRun, useDelivery, useRunGraph } from "../../features/delivery/live";
import { NodeDetails } from "../../features/inspector/Inspector";
import { dependencyLabel, itemOutputs, roleDependencies } from "../../features/crew/dependencies";
import { runLabels, useRun, useRuns } from "../../features/runs/useRuns";
import { runGraphBoard, reworkTargetFor } from "../../features/runs/runGraphBoard";
import { buildPlan, artifactUrl, generateCanvasImage, getParamsSchema, pauseRun, readJson, resumeRun, reworkRun, runNodeWorkflow, submitEpisode,
  type ImageServiceChoice, type NewEpisode, type NodeWorkflowRequest, type ParamField, type ParamValues, type Plan, type PlanRequest, type ReworkRequest } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import {
  artifactCard, canvasLayoutKey, connectionError, planInsertion, productKind, resolveImageSettings, productVersions, roleArtifactTypes, selectedProductVersion,
  useCanvasDraft, type CardConfig, type PrevisSession, type ProductVersion,
} from "../../features/canvas/graphDraft";
import { ProductComposer, type EditorProps } from "../../features/inspector/ProductEditor";
import { WorkflowNodeEditor } from "../../features/inspector/WorkflowNodeEditor";
import { PrevisPage } from "../../features/inspector/PrevisPage";
import { workflowArtifact } from "../../features/canvas/workflowArtifact";
import { acceptsWorkflowInput, firstFrameDesigner, storyboardArtist, workflowOutputForInput, workflowPorts, workflowShotList } from "../../features/canvas/workflowContracts";
import { nodeWorkflowFingerprint, nodeWorkflowRequest, nodeWorkflowSignatures, placeableWorkflowRoles, previsLayouts, previsMedia, workflowAudio, workflowClip, workflowFrameCard, workflowFrameUrl,
  workflowImage, workflowRoleCard, workflowRoles, workflowStoryCard } from "../../features/canvas/nodeWorkflow";
import { ProjectFolder } from "./ProjectFolder";
import { deleteSavedEpisode, deleteSavedProject, hideDemoEpisodes, nextEpisodeCode, readHiddenDemoEpisodes, readProjects, saveProjects, type ProjectEpisode, type SeriesProject } from "./projects";
import { templateGraph, workflowTemplates, type WorkflowTemplate } from "./workflowTemplates";
import { ArtifactUploadDialog } from "../../features/canvas/ArtifactUploadDialog";
import { artifactUploadLabel, fileFamily, useArtifactFileUrls } from "../../features/canvas/artifactFiles";
import { planToggleState, togglePlanOption } from "../../features/canvas/planBoard";
import { PlanPreview } from "../../features/canvas/PlanPreview";
import { CompareDialog } from "../../features/compare/CompareDialog";
import { ComparePage } from "../../features/compare/ComparePage";
import { assetCompanionType, groupDefinition, groupSlot, groupWorkflow, isEditableWorkflowDocument, isEmptyAssetSetting,
  isInternalWorkflowArtifact, presentWorkflow, reviewedShotList } from "../../features/canvas/workflowPresentation";

type Placement = { roleId: string; position: Position };

function readPlacements(boardId: string): Placement[] {
  try {
    const value = JSON.parse(localStorage.getItem(`lc-crew:v2:${boardId}`) || "[]");
    return Array.isArray(value) ? value : [];
  }
  catch { return []; }
}

const emptyBoard: Board = { id: "workspace-empty", title: "工作台", code: "", items: [], edges: [], nodeWorkflow: true };

function availableDemo(hidden: string[], preferred?: string | null) {
  const boards = demoBoards.filter(board => !hidden.includes(board.id));
  return boards.find(board => board.id === preferred) ?? boards[0] ?? emptyBoard;
}

function projectBoard(project: SeriesProject, episode: ProjectEpisode): Board {
  return { id: episode.id, title: project.title, code: episode.code, ...templateGraph(episode.template) };
}

const demoEpisodes = demoBoards.map((sample, index) => ({ id: sample.id, code: sample.code, title: "第 " + (index + 1) + " 集" }));

// Fallback labels for the run switches (the backend plan can also ship its own
// `toggles` title map).
const planOptionTitles: Record<string, string> = {
  cover: "封面", visionReview: "视觉抽检", voice: "配音", lipsync: "口型", charSheets: "角色设定板", sceneConcepts: "逐场概念图",
};

export function Workspace() {
  const href = useWorkspaceLocation();
  const workspaceUrl = new URL(href, location.origin);
  const isPrevisPage = workspaceUrl.pathname === "/workspace/previs";
  const previsNodeId = isPrevisPage ? workspaceUrl.searchParams.get("node") : null;
  workspaceUrl.pathname = "/workspace";
  workspaceUrl.searchParams.delete("node");
  const canvasHref = workspaceUrl.pathname + workspaceUrl.search;
  const client = useQueryClient();
  const history = useRuns();
  const [projects, setProjects] = useState(readProjects);
  const [hiddenDemos, setHiddenDemos] = useState(readHiddenDemoEpisodes);
  const visibleDemos = demoEpisodes.filter(episode => !hiddenDemos.includes(episode.id));
  const [projectId, setProjectId] = useState(() => new URLSearchParams(location.search).get("project") || "");
  const [folderForm, setFolderForm] = useState<"new" | SeriesProject>();
  const [folderName, setFolderName] = useState("");
  const [folderCode, setFolderCode] = useState("");
  const [folderTemplate, setFolderTemplate] = useState<WorkflowTemplate>("blank-nodes");
  const [folderError, setFolderError] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<{ projectId: string | null; episodeId?: string }>();
  const [deleteError, setDeleteError] = useState("");
  const catalog = useQuery({ queryKey: ["crew-catalog"], queryFn: () => readJson<{
    roles: CrewRole[]; textModels?: TextModel[]; imageServices?: ImageServiceChoice[];
  }>("/v1/crew"), retry: false });
  const catalogRoles = useMemo(() => episodeCanvasRoles(catalog.data?.roles), [catalog.data?.roles]);
  const visibleRoles = catalogRoles;
  // 项目参数（P0，2026-11-24）：schema 来自 /v1/params/schema，前端按它生成表单，
  // 后端按同一份 schema 校验并翻译成单集请求字段。
  const paramsSchema = useQuery({ queryKey: ["param-schema"], queryFn: getParamsSchema, retry: false });
  const [projectParams, setProjectParams] = useState<ParamValues>({});
  useEffect(() => {
    const fields = paramsSchema.data?.groups?.project?.fields;
    if (!fields) return;
    setProjectParams(previous => {
      const next: ParamValues = { ...previous };
      for (const [key, field] of Object.entries(fields)) {
        if (!(key in next)) next[key] = field.default;
      }
      return next;
    });
  }, [paramsSchema.data]);

  const [runId, setRunId] = useState<string | undefined>(() => new URLSearchParams(location.search).get("run") || undefined);
  const [compareId, setCompareId] = useState<string | undefined>(() => new URLSearchParams(location.search).get("compare") || undefined);
  const [base, setBase] = useState<Board>(() => {
    const project = projects.find(entry => entry.id === projectId);
    const episode = project?.episodes.find(entry => entry.id === new URLSearchParams(location.search).get("episode")) || project?.episodes[0];
    return project && episode ? projectBoard(project, episode) : availableDemo(hiddenDemos, new URLSearchParams(location.search).get("sample"));
  });
  const [placements, setPlacements] = useState<Placement[]>(() => readPlacements(runId || base.id));
  const [selected, setSelected] = useState<string | null>(null);
  const [uploadTarget, setUploadTarget] = useState<{ position: Position; item?: BoardItem }>();
  const [removed, setRemoved] = useState<{ boardId: string; ids: string[] }>();
  const shell = useRef<HTMLElement>(null);
  const projectsPopover = useRef<HTMLElement>(null);
  const closeProjects = () => projectsPopover.current?.hidePopover();

  const getFitPadding = (): FitViewOptions["padding"] => {
    const root = shell.current;
    if (!root) return {};
    const bounds = root.getBoundingClientRect();
    const header = root.querySelector(".workspace-header")?.getBoundingClientRect();
    const toolIcon = root.querySelector(".canvas-tool-icon")?.getBoundingClientRect();
    const gap = 16;
    const dock = root.querySelector(".product-composer")?.getBoundingClientRect();
    return {
      left: `${toolIcon ? toolIcon.right - bounds.left + gap : gap}px`,
      right: "16px",
      top: `${header ? header.bottom - bounds.top + gap : gap}px`,
      bottom: dock ? `${bounds.bottom - dock.top + gap}px` : "82px",
    };
  };

  const [showRun, setShowRun] = useState(false);
  const [planPreview, setPlanPreview] = useState<{ plan: Plan; warnings: string[] }>();
  const [planToggles, setPlanToggles] = useState<Record<string, boolean>>({});
  const [reworkTarget, setReworkTarget] = useState<{ title: string; artifacts: string[]; roles: string[]; shotLevel: boolean }>();
  const [reworkNote, setReworkNote] = useState("");
  const [reworkShotIds, setReworkShotIds] = useState<string[]>([]);
  const [reworkHint, setReworkHint] = useState("");
  const [reworkNotice, setReworkNotice] = useState<{ runId: string; text: string }>();
  const [compareOpen, setCompareOpen] = useState(false);
  const [episodeId, setEpisodeId] = useState("");
  const [script, setScript] = useState(() => projects.find(project => project.id === projectId)?.episodes.find(episode => episode.id === base.id)?.script || "");
  const [formError, setFormError] = useState("");
  const run = useRun(runId);
  const delivery = useDelivery(runId, ["succeeded", "failed"].includes(run.data?.state || ""));
  const online = history.isSuccess;
  const pending = run.data?.state === "pending" || run.data?.state === "running";
  const liveGraph = useRunGraph(runId, pending);
  const liveBoard = useMemo<Board | undefined>(() => {
    const graph = liveGraph.data?.graph;
    if (!runId || !graph?.nodes || !Array.isArray(graph.nodes)) return undefined;
    return runGraphBoard(graph, { id: runId, title: run.data ? displayRun(run.data) : "任务工作台",
      code: run.data?.result?.episodeId || graph.episodeId || "" });
  }, [liveGraph.data, run.data, runId]);
  const [pausedOverride, setPausedOverride] = useState<boolean>();
  const [pauseRequestedOverride, setPauseRequestedOverride] = useState<boolean>();
  const paused = pausedOverride ?? liveGraph.data?.paused ?? run.data?.paused ?? false;
  // 暂停的"请求了"和"已经停住了"是两件事：渲染阶段可能还要跑几分钟。
  const pauseRequested = pauseRequestedOverride ?? liveGraph.data?.pauseRequested ?? run.data?.pauseRequested ?? false;
  useEffect(() => { setPausedOverride(undefined); setPauseRequestedOverride(undefined); }, [runId]);
  const pauseMutation = useMutation({
    mutationFn: () => pauseRun(runId!),
    onSuccess: result => {
      setPausedOverride(result.paused);
      setPauseRequestedOverride(result.pauseRequested ?? true);
      setReworkHint("");
      void client.invalidateQueries({ queryKey: ["run", runId] });
      void client.invalidateQueries({ queryKey: ["run-graph", runId] });
    },
  });
  const resumeMutation = useMutation({
    mutationFn: () => resumeRun(runId!),
    onSuccess: result => {
      setPausedOverride(result.paused);
      setPauseRequestedOverride(result.pauseRequested ?? false);
      void client.invalidateQueries({ queryKey: ["run", runId] });
      void client.invalidateQueries({ queryKey: ["run-graph", runId] });
    },
  });

  const fetched = useMemo<Board>(() => {
    if (pending && liveBoard) return liveBoard;
    const items: BoardItem[] = [];
    const edges: Board["edges"] = [];
    if (runId) {
      const graph = delivery.data?.graph;
      graph?.nodes.forEach((node, index) => items.push({
        id: `crew:${node.id}`, kind: "crew", title: node.title, label: node.department,
        status: node.status === "done" ? "ready" : "waiting", roleId: node.id,
        position: { x: 40 + (index % 4) * 210, y: 32 + Math.floor(index / 4) * 76 },
        description: node.evidence?.length ? `关联证据 ${node.evidence.length} 项` : undefined,
      }));
      graph?.edges.forEach(edge => edges.push({ from: `crew:${edge.from}`, to: `crew:${edge.to}`, label: edge.artifact }));
      const y = 150 + Math.ceil((graph?.nodes.length || 0) / 4) * 76;
      const library = delivery.data?.sceneLibrary;
      const settings = new Map((Array.isArray(library?.scenes) ? library.scenes : [])
        .filter(scene => typeof scene?.sceneId === "string" && scene.sceneId).map(scene => [scene.sceneId, scene]));
      const concepts = delivery.data?.concepts?.scenes || {};
      const sceneIds = [...new Set([...Object.keys(concepts), ...settings.keys()])];
      sceneIds.forEach((id, index) => {
        const scene = concepts[id];
        const setting = settings.get(id);
        const ready = scene?.status === "generated" || scene?.status === "reused";
        const title = scene?.heading || id;
        const rowY = y + index * 290;
        if (scene) items.push({ id: `scene:${id}`, kind: "scene", title: title + " · 终稿概念图", label: "终稿概念图",
          artifactType: "scene.image", artifactStage: "final",
          status: ready ? "ready" : scene.status === "failed" ? "failed" : "waiting",
          position: { x: setting ? 435 : 40, y: rowY },
          description: scene?.reason, media: ready ? { image: artifactUrl(runId, `scenes/${id}/concept.png`), alt: title } : undefined });
        if (setting) items.push({
          ...artifactCard(`scene:${id}:settings`, "scene.library", { x: 40, y: rowY }),
          groupTitle: title, title: title + " · 场景设定", status: "ready",
          document: JSON.stringify({ kind: "scene.library", scenes: [setting], throughLine: library?.throughLine ?? "" }, null, 2),
        }, {
          ...artifactCard(`scene:${id}:reference`, "scene.image", { x: 40, y: rowY }),
          title: title + " · 参考图", groupWith: `scene:${id}:settings`,
        });
      });
      if (delivery.data?.film) items.push({
        id: "film:delivery", kind: "film", title: "交付成片", label: "MP4", status: "ready",
        position: { x: 830, y }, media: { video: delivery.data.film, image: delivery.data.cover, alt: "交付成片" },
      });
      // 尾帧导出（P2，2026-11-24）：镜头衔接/剪辑取用；只出图的镜头引用原图。
      (delivery.data?.tails?.frames ?? []).forEach((frame, index) => {
        items.push({
          id: `tail:${frame.shotId}`, kind: "data",
          title: `尾帧 · ${frame.shotId}`,
          label: frame.source === "image" ? "尾帧（原图）" : "尾帧导出",
          status: "ready",
          position: { x: 830, y: y + 220 + index * 200 },
          media: { image: artifactUrl(runId!, frame.file), alt: `尾帧 ${frame.shotId}` },
          description: "镜头最后一帧，供衔接 / 剪辑取用。",
          groupTitle: "尾帧",
        });
      });
    }
    return { id: runId || "loading", title: run.data ? displayRun(run.data) : "任务工作台",
      code: run.data?.result?.episodeId || "", items, edges };
  }, [delivery.data, liveBoard, pending, run.data, runId]);

  const source = runId ? fetched : base;
  const { draft, update: updateDraft, remove: removeDraft, storageError } = useCanvasDraft(source.id);
  const fileUrls = useArtifactFileUrls(draft.uploads);
  const episode = !runId ? projects.find(project => project.id === projectId)?.episodes.find(entry => entry.id === source.id) : undefined;
  // 旧项目（没有 template、靠 `little-crew:canvas:1:<id>` 恢复角色的那一代）
  // 已随 2026-11-23 的清理一起删除：不再回填 storyboard_artist / review_board 的旧节点。
  const [previews, setPreviews] = useState<Record<string, string>>({});
  const [generating, setGenerating] = useState<Record<string, boolean>>({});
  const inFlight = useRef(new Set<string>());
  const [generationErrors, setGenerationErrors] = useState<Record<string, string>>({});
  const removedIds = new Set(draft.removedItems);
  const rawBoard: Board = {
    ...source, edges: [...source.edges.filter(edge => !draft.removedPresetLinks?.some(link => link.from === edge.from && link.to === edge.to)), ...draft.links]
      .filter(edge => !removedIds.has(edge.from) && !removedIds.has(edge.to)),
    items: [...source.items, ...draft.items, ...placements.flatMap(placement => {
      const role = catalogRoles.find(item => item.id === placement.roleId);
      return role && !source.items.some(item => item.roleId === role.id) ? [roleItem(role, placement.position)] : [];
    })].filter(item => !removedIds.has(item.id)).map(original => {
      const document = draft.configs[original.id]?.document ?? original.document;
      const artifactType = source.nodeWorkflow ? draft.configs[original.id]?.workflowOutput ?? original.artifactType : original.artifactType;
      // Keep previously saved overrides from the former combined storyboard node.
      const roleId = original.roleId === firstFrameDesigner && artifactType !== "shot.image" ? storyboardArtist : original.roleId;
      const ports = source.nodeWorkflow ? workflowPorts(roleId, artifactType) : undefined;
      const item = { ...original, roleId, title: original.title,
        artifactType, workflowFrame: draft.configs[original.id]?.workflowFrame ?? original.workflowFrame,
        ...(ports ? { requiredInputs: ports.required, optionalInputs: ports.optional, manyInputs: ports.many } : {}),
        groupWith: draft.groupLinks?.[original.id] ?? original.groupWith,
        document, status: document ? "ready" as const : original.status };
      const upload = draft.uploads?.[item.id];
      const url = upload && fileUrls[upload.id];
      if (!upload || !url) return upload ? { ...item, upload } : item;
      const type = item.kind === "scene" ? "image" : fileFamily(itemOutputs(item, catalogRoles)[0] || "");
      const media = type === "video" ? { video: url, alt: item.title } : type === "image" ? { image: url, alt: item.title } : undefined;
      return { ...item, upload, status: "ready", media: media || item.media };
    }),
  };
  const cardKey = (id: string) => source.id + "/" + id;
  const configFor = (id: string) => draft.configs[id] || {};
  const baseRequest = source.nodeWorkflow ? nodeWorkflowRequest(rawBoard, draft.configs) : undefined;
  const previsBases = baseRequest ? nodeWorkflowSignatures(baseRequest) : {};
  const previsFor = (id: string) => {
    const session = draft.configs[id]?.previs;
    return session?.basis === previsBases[id] ? session : undefined;
  };
  const hasPrevisEdits = baseRequest?.nodes.some(node => node.role === "previs" && Object.keys(previsFor(node.id)?.edits ?? {}).length);
  const workflowRequest = baseRequest && hasPrevisEdits ? { ...baseRequest, nodes: baseRequest.nodes.map(node => {
    const edits = node.role === "previs" ? previsFor(node.id)?.edits : undefined;
    return edits && Object.keys(edits).length ? { ...node, previsEdits: edits } : node;
  }) } : baseRequest;
  const workflowSignature = workflowRequest ? nodeWorkflowFingerprint(workflowRequest) : "";
  const nodeRequests = workflowRequest && hasPrevisEdits ? nodeWorkflowSignatures(workflowRequest) : previsBases;
  const updatePrevis = (id: string, change: (current?: PrevisSession) => PrevisSession | undefined) => {
    const basis = previsBases[id];
    updateDraft(source.id, previous => {
      const card = previous.configs[id] ?? {};
      const previs = change(card.previs?.basis === basis ? card.previs : undefined);
      return previs && !previous.removedItems?.includes(id) ? {
        ...previous, configs: { ...previous.configs, [id]: { ...card, previs } },
      } : previous;
    });
  };
  const savedRun = draft.workflowRun;
  const workflowResults = Object.fromEntries(Object.entries(savedRun?.result.nodes ?? {}).filter(([id]) =>
    id in nodeRequests && (savedRun?.request === workflowSignature || savedRun?.nodeRequests?.[id] === nodeRequests[id])));
  const workflowMutation = useMutation({
    mutationFn: ({ request, target, downstream }: { boardId: string; request: NodeWorkflowRequest; target?: string; downstream?: boolean }) =>
      runNodeWorkflow(request, target, downstream),
    onSuccess: (result, { boardId, request, target }) => {
      const signature = nodeWorkflowFingerprint(request);
      const signatures = nodeWorkflowSignatures(request);
      updateDraft(boardId, previous => {
        const oldRun = target ? previous.workflowRun : undefined;
        const unchanged = oldRun?.request === signature;
        const refreshed = new Set(Object.entries(result.nodes).filter(([id, node]) =>
          id === target || JSON.stringify(node) !== JSON.stringify(oldRun?.result.nodes[id])).map(([id]) => id));
        const affected = new Set(refreshed);
        for (const id of affected) request.edges.filter(edge => edge.from === id).forEach(edge => affected.add(edge.to));
        const nodes = Object.fromEntries(Object.entries(oldRun?.result.nodes ?? {}).filter(([id]) =>
          id in signatures && !affected.has(id) && (unchanged || oldRun?.nodeRequests?.[id] === signatures[id])));
        Object.assign(nodes, result.nodes);
        return {
          ...previous, workflowRun: { request: signature, result: { nodes },
            nodeRequests: Object.fromEntries(Object.keys(nodes).map(id => [id, signatures[id]])) },
        };
      });
    },
  });
  const startWorkflow = (target?: string, downstream?: boolean) => {
    if (workflowRequest?.nodes.length && !workflowMutation.isPending) {
      closeProjects();
      workflowMutation.mutate({ boardId: source.id, request: workflowRequest, target, downstream });
    }
  };
  const openPrevis = (id: string) => {
    const url = new URL(canvasHref, location.origin);
    url.pathname = "/workspace/previs";
    url.searchParams.set("node", id);
    setOpenedArtifact(null);
    setSelected(id);
    openWorkspaceLocation(url.pathname + url.search);
  };
  const workflowPoster = (id: string) => {
    const firstInput = (target: string, type: string) => rawBoard.edges.filter(edge => edge.to === target)
      .map(edge => rawBoard.items.find(node => node.id === edge.from)).find(node => node?.artifactType === type);
    const source = firstInput(id, "shot.image") ?? firstInput(firstInput(id, "shot.video")?.id ?? "", "shot.image");
    return source && (workflowImage(workflowResults[source.id]) || workflowFrameUrl(source.workflowFrame));
  };
  const detailedBoard: Board = { ...rawBoard, items: rawBoard.items.map(item => {
    const config = draft.configs[item.id];
    if (source.nodeWorkflow) {
      const result = workflowResults?.[item.id];
      const clip = workflowClip(result);
      const previs = item.roleId === "previs" ? previsMedia(previsFor(item.id)) : undefined;
      const image = workflowImage(result);
      const frame = workflowFrameUrl(item.workflowFrame);
      const view = workflowArtifact(result);
      const metric = view?.metrics.map(({ value, label }) => `${value} ${label}`).slice(0, 2).join(" · ");
      const detail = view?.rows[0]?.detail || view?.rows[0]?.title || view?.note;
      const error = result?.error;
      const looseFrame = item.artifactType === "shot.image" && !item.roleId;
      return { ...item, label: looseFrame ? "首帧素材" : dependencyLabel(item.artifactType || ""), workflowAudio: workflowAudio(result),
        media: previs ? { video: previs.video, image: previs.image, alt: item.title }
          : clip ? { video: clip.video, image: workflowPoster(item.id), alt: item.title }
          : image || frame ? { image: image || frame, alt: item.title } : undefined,
        workflowCard: { metric, detail, issue: error },
        workflowPreview: item.kind === "data" ? item.document?.trim().slice(0, 100) : undefined,
        status: previs || result?.status === "ready" || (!result && (looseFrame && frame || (item.kind === "data" && item.document?.trim()))) ? "ready"
          : result?.status === "failed" ? "failed" : "waiting" };
    }
    const role = item.kind === "crew" ? catalogRoles.find(role => role.id === item.roleId) : undefined;
    const versions = productVersions(item, config);
    const selectedVersion = selectedProductVersion(item, config);
    const preview = config?.versions?.find(version => version.id === previews[cardKey(item.id)]) ||
      (previews[cardKey(item.id)] === "original" && item.media ? productVersions(item)[0] : selectedVersion);
    const indexOf = (id?: string) => versions.findIndex(version => version.id === id) + 1;
    const versionBadge = versions.length > 1 ? (preview?.id === selectedVersion?.id
      ? "V" + indexOf(selectedVersion?.id) + " · 已选用"
      : "V" + indexOf(preview?.id) + " 预览 · V" + indexOf(selectedVersion?.id) + " 已选用") : undefined;
    return {
      ...item, title: config?.title?.trim() || item.title, label: role?.department ?? item.label,
      versionBadge,
      media: preview?.media || item.media,
      status: generating[cardKey(item.id)] ? "active" : preview ? "ready" : item.status,
    };
  }) };
  const visibleBoard = presentWorkflow(detailedBoard);
  const grouped = groupWorkflow(visibleBoard, draft.groupLinks);
  const { inferredLinks, replacedBy } = grouped;
  useEffect(() => {
    if (!inferredLinks.size) return;
    updateDraft(source.id, previous => ({ ...previous, groupLinks: {
      ...Object.fromEntries(inferredLinks), ...previous.groupLinks,
    } }));
  }, [source.id, inferredLinks, updateDraft]);
  const board = replacedBy.size ? { ...visibleBoard,
    items: visibleBoard.items.filter(item => !replacedBy.has(item.id)),
    edges: visibleBoard.edges.filter(edge => !replacedBy.has(edge.from) && !replacedBy.has(edge.to)),
  } : visibleBoard;
  const selectedMember = selected ? replacedBy.get(selected) ?? selected : null;
  const chosen = board.items.find(item => item.id === selectedMember);
  // 人工打回（2026-11-24）：运行图上的节点 → 该节点负责的产物/职位/镜头范围。
  const reworkNode = chosen && runId
    ? reworkTargetFor(chosen, liveGraph.data?.graph?.nodes || [])
    : undefined;
  // 本集镜头清单（来自交付清单；运行中可能为空）。只在暂停且目标是镜头级时给多选。
  const reworkShots = Array.isArray(liveGraph.data?.shots) ? liveGraph.data.shots : [];
  const [openedArtifact, setOpenedArtifact] = useState<{ id: string; revision: number } | null>(null);
  const original = rawBoard.items.find(item => item.id === selectedMember);
  const owner = original?.ownerId ? rawBoard.items.find(item => item.id === original.ownerId) : undefined;
  const linkedIds = board.edges.flatMap(edge => edge.from === chosen?.id ? [edge.to] : edge.to === chosen?.id ? [edge.from] : []);
  const linked = board.items.filter(item => linkedIds.includes(item.id));
  const inputs = board.edges.filter(edge => edge.to === chosen?.id && !edge.mode && !edge.derived).flatMap(edge => {
    const item = rawBoard.items.find(entry => entry.id === edge.from);
    if (!item || item.kind === "crew") return [];
    const version = selectedProductVersion(item, configFor(item.id));
    const index = productVersions(item, configFor(item.id)).findIndex(entry => entry.id === version?.id);
    return [{ id: item.id, title: board.items.find(entry => entry.id === item.id)!.title,
      version: item.upload && (!version || version.id === "original") ? item.upload.name : index >= 0 ? "V" + (index + 1) : "待生成",
      image: version?.media.image }];
  });
  const budget = delivery.data?.budget;
  const activeEpisodeId = runId ? projects.flatMap(project => project.episodes).find(episode => episode.runId === runId)?.id : board.id;
  const activeProject = !runId ? projects.find(project => project.id === projectId && project.episodes.some(entry => entry.id === board.id)) : undefined;

  const canEdit = (item: BoardItem) => item.kind === "crew" || item.kind === "scene"
    || (item.kind === "shot" && itemOutputs(item, catalogRoles)[0] !== "shot.video");
  const setConfig = (id: string, patch: Partial<CardConfig>) => updateDraft(source.id, previous => ({
    ...previous, configs: { ...previous.configs, [id]: { ...previous.configs[id], ...patch } },
  }));
  const createProduct = (ownerId: string, position?: Position, requestedType?: string) => {
    const role = rawBoard.items.find(item => item.id === ownerId && item.kind === "crew");
    const types = roleArtifactTypes(catalogRoles.find(item => item.id === role?.roleId));
    const type = requestedType || types[0];
    if (!role || !type || !types.includes(type)) return;
    const id = "product:" + crypto.randomUUID();
    const count = rawBoard.items.filter(item => item.ownerId === ownerId && !item.groupWith).length + 1;
    const item = artifactCard(id, type, position || { x: role.position.x + 235, y: role.position.y + 80 + (count - 1) * 235 }, ownerId);
    if (type === "shot.image") item.title = "镜头首帧";
    item.title += " " + String(count).padStart(2, "0");
    // Outputs from the same asset creation share an identity. Separately
    // created media still require an explicit association.
    const companions = groupDefinition(item)?.slots.filter(slot => slot.type !== type && types.includes(slot.type))
      .map(slot => ({ ...artifactCard("product:" + crypto.randomUUID(), slot.type, item.position, ownerId), groupWith: id })) || [];
    const items = [item, ...companions];
    updateDraft(source.id, previous => ({
      ...previous, items: [...previous.items, ...items], links: [...previous.links, ...items.map(product =>
        ({ from: ownerId, to: product.id, label: product.artifactType }))],
    }));
    setSelected(id);
    return id;
  };
  const host = chosen ? board.items.find(item => item.id === grouped.nodeId(chosen.id)) : undefined;
  const group = host ? grouped.cards.get(host.id) : undefined;
  const recordedReview = chosen ? configFor(chosen.id).reviewedDraft : undefined;
  const reviewedDraft = reviewedShotList(rawBoard, chosen, recordedReview?.id);
  const reviewedRevision = reviewedDraft ? {
    id: reviewedDraft.id,
    revision: configFor(reviewedDraft.id).documentRevision ?? draft.uploads?.[reviewedDraft.id]?.id ?? reviewedDraft.upload?.id ?? "original",
  } : undefined;
  const reviewSource = reviewedDraft && reviewedRevision ? {
    id: reviewedDraft.id,
    stale: !!recordedReview && (recordedReview.id !== reviewedRevision.id || recordedReview.revision !== reviewedRevision.revision),
  } : undefined;
  const currentMembers = group?.members.map(member => member.item) ?? (host ? [host] : []);
  const slotOptions = (host ? groupDefinition(host)?.slots : undefined)?.flatMap(slot => {
    if (slot.type === "producer") return [];
    const current = currentMembers.find(item => groupSlot(item) === slot.type);
    if (current && (current.id === host?.id || !isEmptyAssetSetting(current, rawBoard))) return [];
    const candidates = board.items.filter(item => groupSlot(item) === slot.type && !item.groupWith &&
      !grouped.cards.has(item.id) && grouped.nodeId(item.id) === item.id);
    return current && !candidates.length ? [] : [{ ...slot, candidates, canCreate: !current }];
  });
  const addToGroup = (type: string, existing?: string) => {
    if (!host || !slotOptions?.some(slot => slot.type === type &&
      (existing ? slot.candidates.some(item => item.id === existing) : slot.canCreate))) return;
    const id = existing ?? "product:" + crypto.randomUUID();
    const artifactType = type;
    const owner = host.ownerId && rawBoard.items.find(item => item.id === host.ownerId);
    const ownerId = owner &&
      roleArtifactTypes(catalogRoles.find(role => role.id === owner.roleId)).includes(artifactType) ? owner.id : undefined;
    const item = { ...artifactCard(id, artifactType, host.position, ownerId), groupWith: host.id };
    const newLinks: BoardEdge[] = [];
    if (ownerId && !existing) newLinks.push({ from: ownerId, to: id, label: artifactType });
    if (type === "episode.brief" && !rawBoard.edges.some(edge => edge.from === id && edge.to === host.id)) {
      if (!existing || !connectionError(rawBoard, catalogRoles, id, host.id)) {
        newLinks.push({ from: id, to: host.id, label: artifactType, editable: true });
      } else return;
    }
    updateDraft(source.id, previous => ({ ...previous, items: existing ? previous.items : [...previous.items, item],
      links: [...previous.links, ...newLinks],
      groupLinks: existing ? { ...previous.groupLinks, [existing]: host.id } : previous.groupLinks,
    }));
    setSelected(id);
  };
  const validateLink = (from: string, to: string) => connectionError(rawBoard, source.nodeWorkflow ? workflowRoles : catalogRoles, from, to);
  const connectCards = (from: string, to: string) => {
    if (validateLink(from, to)) return;
    updateDraft(source.id, previous => ({
      ...previous, links: [...previous.links, { from, to, editable: true }],
    }));
  };
  const removeLinks = (links: Array<{ from: string; to: string }>) => {
    const removed = (edge: Board["edges"][number]) => edge.editable && links.some(link => link.from === edge.from && link.to === edge.to);
    const baseLinks = source.edges.filter(removed);
    updateDraft(source.id, previous => ({
      ...previous,
      links: previous.links.filter(edge => !removed(edge)),
      removedPresetLinks: [...(previous.removedPresetLinks || []), ...baseLinks.filter(edge =>
        !previous.removedPresetLinks?.some(link => link.from === edge.from && link.to === edge.to))],
    }));
  };
  const deleteCards = (ids: string[]) => {
    const allIds = [...ids, ...[...replacedBy].flatMap(([old, current]) => ids.includes(current) ? [old] : [])];
    updateDraft(source.id, previous => ({ ...previous, removedItems: [...new Set([...(previous.removedItems || []), ...allIds])] }));
    setRemoved({ boardId: source.id, ids: allIds });
    setSelected(null);
  };
  const undoDelete = () => {
    if (!removed || removed.boardId !== source.id) return;
    updateDraft(source.id, previous => ({ ...previous, removedItems: previous.removedItems?.filter(id => !removed.ids.includes(id)) }));
    setRemoved(undefined);
  };
  const insertRole = (requested: BoardEdge, id: string, position: Position) => {
    const rolesForBoard = source.nodeWorkflow ? placeableWorkflowRoles : visibleRoles;
    const role = rolesForBoard.find(item => item.id === id);
    const edge = rawBoard.edges.find(link => link.from === requested.from && link.to === requested.to);
    if (!role || !edge) return;
    const cardId = `crew:${id}:${crypto.randomUUID()}`;
    const card = source.nodeWorkflow ? workflowRoleCard(id, cardId, position) : { ...roleItem(role, position), id: cardId };
    const plan = planInsertion(rawBoard, source.nodeWorkflow ? workflowRoles : catalogRoles, edge, card);
    if (typeof plan === "string") return;
    const isOriginal = (link: BoardEdge) => link.from === edge.from && link.to === edge.to;
    const replace = plan.kind === "replace";
    updateDraft(source.id, previous => ({ ...previous, items: [...previous.items, ...(source.nodeWorkflow ? [plan.output] : [card, plan.output])],
      links: [...previous.links.filter(link => !replace || !isOriginal(link)), ...plan.links],
      removedPresetLinks: replace && source.edges.some(isOriginal)
        ? [...(previous.removedPresetLinks || []), edge] : previous.removedPresetLinks,
    }));
    setSelected(card.id);
  };
  const config = original ? configFor(original.id) : {};
  const versions = original ? productVersions(original, config) : [];
  const selectedVersion = original ? selectedProductVersion(original, config) : undefined;
  const requestedPreview = original ? previews[cardKey(original.id)] : undefined;
  const previewId = versions.find(version => version.id === requestedPreview)?.id || selectedVersion?.id;
  const promptFor = (item: BoardItem) => {
    const config = configFor(item.id);
    return [item.ownerId && !config.independent ? configFor(item.ownerId).prompt?.trim() : "", config.prompt?.trim()].filter(Boolean).join("\n\n");
  };
  const finalPrompt = original ? promptFor(original) : "";

  const generateProduct = async (item: BoardItem) => {
    const key = cardKey(item.id);
    const prompt = promptFor(item);
    if (!prompt) return;
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    setGenerating(previous => ({ ...previous, [key]: true }));
    setGenerationErrors(previous => ({ ...previous, [key]: "" }));
    try {
      const id = crypto.randomUUID();
      const { model, format, seed: fixedSeed, ...settings } = resolveImageSettings(
        configFor(item.id), item.ownerId ? configFor(item.ownerId) : {});
      const seed = fixedSeed ?? crypto.getRandomValues(new Uint32Array(1))[0] % 2147483647;
      for (const dimension of [settings.width, settings.height]) {
        if (!Number.isInteger(dimension) || dimension < 256 || dimension > 1536 || dimension % 8) {
          throw new Error("图片宽高须在 256–1536 像素内，并为 8 的倍数。");
        }
      }
      if (!Number.isInteger(settings.steps) || settings.steps < 1 || settings.steps > 50) throw new Error("采样步数须为 1–50 的整数。");
      if (!Number.isInteger(seed) || seed < 0 || seed > 2147483647) throw new Error("种子须为 0–2147483647 的整数。");
      const params = { ...settings, seed };
      const image = await generateCanvasImage(id, prompt, model, params);
      const version: ProductVersion = { id, prompt, media: { image, alt: item.title }, createdAt: new Date().toISOString(), model, seed, format, settings: params };
      updateDraft(source.id, previous => {
        const latest = previous.configs[item.id] || {};
        return { ...previous, configs: { ...previous.configs, [item.id]: {
          ...latest, versions: [...(latest.versions || []), version],
          selectedVersion: selectedProductVersion(item, latest)?.id || id,
        } } };
      });
      setPreviews(previous => ({ ...previous, [key]: id }));
    } catch (error) {
      setGenerationErrors(previous => ({ ...previous, [key]: error instanceof Error ? error.message : String(error) }));
    } finally {
      inFlight.current.delete(key);
      setGenerating(previous => ({ ...previous, [key]: false }));
    }
  };
  const selectedRole = original?.kind === "crew" ? catalogRoles.find(role => role.id === original.roleId) : undefined;
  const uploadType = uploadTarget?.item ? itemOutputs(uploadTarget.item, catalogRoles)[0] : undefined;
  const uploadTypes = [...new Set(catalogRoles.flatMap(role => [...(role.requires || []), ...(role.optionalInputs || []), ...roleArtifactTypes(role)]))]
    .filter(type => !isInternalWorkflowArtifact(type)).sort();
  const editor: EditorProps | undefined = original && chosen && canEdit(original) ? {
    item: chosen, config, owner: board.items.find(item => item.id === owner?.id), ownerConfig: owner ? configFor(owner.id) : undefined,
    finalPrompt, versions, previewId, selectedId: selectedVersion?.id,
    textModels: selectedRole?.llmConfigurable ? catalog.data?.textModels || [] : undefined,
    imageServices: catalog.data?.imageServices,
    onChange: patch => setConfig(original.id, patch),
    imageDefaults: !!productKind(original.roleId),
    onPreview: id => setPreviews(previous => ({ ...previous, [cardKey(original.id)]: id })),
    onUse: id => setConfig(original.id, { selectedVersion: id }),
    onGenerate: () => void generateProduct(original),
    generating: generating[cardKey(original.id)], error: generationErrors[cardKey(original.id)],
  } : undefined;

  const dependencies = roleDependencies(detailedBoard, source.nodeWorkflow ? workflowRoles : catalogRoles, chosen);
  const roleSummary = selectedRole?.summary || (chosen?.kind === "crew" ? chosen.description : undefined);
  const inbound = chosen ? rawBoard.edges.filter(edge => edge.to === chosen.id) : [];
  const outbound = chosen ? rawBoard.edges.filter(edge => edge.from === chosen.id) : [];
  const shotInput = inbound.find(edge => rawBoard.items.some(item => item.id === edge.from && item.artifactType === "shot.list"));
  const shotOptions = shotInput ? (workflowResults[shotInput.from]?.value as { shots?: { shotId?: string; description?: string }[] } | undefined)?.shots : undefined;
  const outputConflicts = (output: string) => {
    if (!chosen || output === chosen.artifactType) return [];
    return [...inbound.filter(edge => !acceptsWorkflowInput(chosen.roleId, output,
      rawBoard.items.find(node => node.id === edge.from)?.artifactType ?? "")),
    ...outbound.filter(edge => {
      const target = rawBoard.items.find(node => node.id === edge.to);
      return !acceptsWorkflowInput(target?.roleId, target?.artifactType, output) ||
        connectionError({ ...rawBoard, items: rawBoard.items.map(node => node.id === chosen.id ? { ...node, artifactType: output } : node),
          edges: rawBoard.edges.filter(link => link !== edge) }, workflowRoles, edge.from, edge.to) !== "";
    })];
  };
  const setOutput = (output: string) => {
    if (!chosen) return;
    const changedLinks = outputConflicts(output);
    updateDraft(source.id, previous => ({
      ...previous, configs: { ...previous.configs, [chosen.id]: { ...previous.configs[chosen.id], workflowOutput: output } },
      links: previous.links.filter(link => !changedLinks.includes(link)),
      removedPresetLinks: [...(previous.removedPresetLinks ?? []), ...changedLinks.filter(link => source.edges.includes(link))],
    }));
  };
  const artifactOpened = openedArtifact && openedArtifact.id === chosen?.id ? openedArtifact : null;
  const composer = chosen ? source.nodeWorkflow ? <WorkflowNodeEditor key={chosen.id + (artifactOpened ? ":" + artifactOpened.revision : "")} item={chosen} config={config}
    result={workflowResults?.[chosen.id]} hasLinks={outbound.length > 0} initialArtifact={!!artifactOpened}
    outputConflicts={output => outputConflicts(output).length} onOutput={setOutput}
    running={workflowMutation.isPending} onRun={downstream => startWorkflow(chosen.id, downstream)}
    dependencies={dependencies?.inputs} textModels={catalog.data?.textModels ?? []}
    imageServices={catalog.data?.imageServices ?? []} shotOptions={shotOptions}
    onOpenPrevis={chosen.roleId === "previs" ? () => openPrevis(chosen.id) : undefined}
    onChange={patch => setConfig(chosen.id, patch)} onDelete={() => deleteCards([chosen.id])} onClose={() => setSelected(null)} />
    : <ProductComposer key={chosen.id} item={chosen} editor={editor} onClose={() => setSelected(null)}
    group={group} onSelect={setSelected} slots={slotOptions} onAddSlot={addToGroup} reviewSource={reviewSource} roleSummary={roleSummary}
    onSaveDocument={isEditableWorkflowDocument(chosen) ? document => setConfig(chosen.id, {
      document, documentRevision: crypto.randomUUID(), reviewedDraft: reviewedRevision,
    }) : undefined}
    details={handoffs => <NodeDetails item={chosen} linked={linked} inputs={inputs} onSelect={setSelected}
      showDescription={chosen.description !== roleSummary}>{handoffs}</NodeDetails>}
    dependencies={dependencies?.inputs.filter(input => !isInternalWorkflowArtifact(input.type) || board.items.some(item => item.artifactType === input.type))}
    outputs={dependencies?.outputs}
    uploadUrl={chosen.upload ? fileUrls[chosen.upload.id] : undefined}
    uploadLabel={artifactUploadLabel(itemOutputs(chosen, catalogRoles)[0], chosen.kind === "scene")}
    onUpload={chosen.kind !== "crew" ? () => setUploadTarget({ position: chosen.position, item: chosen }) : undefined}
    onDelete={() => deleteCards([chosen.id])} /> : null;

  const openProjectEpisode = (project: SeriesProject, episode: ProjectEpisode) => {
    setProjectId(project.id);
    setRunId(undefined);
    setBase(projectBoard(project, episode));
    setPlacements(readPlacements(episode.id));
    setSelected(null);
    setEpisodeId(episode.code);
    setScript(episode.script || "");
    replaceWorkspaceLocation("/workspace?project=" + project.id + "&episode=" + episode.id);
  };

  const openFolderForm = (project?: SeriesProject) => {
    closeProjects();
    setFolderForm(project || "new");
    setFolderName("");
    setFolderCode(nextEpisodeCode(project?.episodes));
    setFolderTemplate("blank-nodes");
    setFolderError("");
  };

  const submitFolder = (event: FormEvent) => {
    event.preventDefault();
    const title = folderName.trim();
    const code = folderCode.trim();
    if (!title || !/^[A-Za-z0-9_-]{1,32}$/.test(code)) {
      setFolderError("请填写名称和有效集号。");
      return;
    }
    if (!folderForm) return;
    if (folderForm !== "new" && folderForm.episodes.some(entry => entry.code.toLowerCase() === code.toLowerCase())) {
      setFolderError("此系列已使用该集号。");
      return;
    }
    const episodeId = crypto.randomUUID();
    const episode: ProjectEpisode = { id: episodeId, code, title: folderForm === "new" ? "第 1 集" : title,
      template: folderTemplate, outputKey: `${code}-${episodeId}` };
    const project: SeriesProject = folderForm === "new" ? { id: crypto.randomUUID(), title, episodes: [episode] }
      : { ...folderForm, episodes: [...folderForm.episodes, episode] };
    const next = folderForm === "new" ? [...projects, project] : projects.map(entry => entry.id === project.id ? project : entry);
    try { saveProjects(next); }
    catch { setFolderError("当前浏览器无法保存项目。"); return; }
    setProjects(next);
    setFolderForm(undefined);
    openProjectEpisode(project, episode);
  };

  const chooseRun = (id: string) => {
    setRunId(id); setProjectId(""); setPlacements(readPlacements(id)); setSelected(null); closeProjects();
    setReworkHint("");
    replaceWorkspaceLocation(`/workspace?run=${encodeURIComponent(id)}`);
  };
  // A/B 对比（2026-11-24）：对比页用 `?compare=<groupId>`，与 `?run=` 同一套 URL 习惯。
  const enterCompare = (groupId: string) => {
    setCompareOpen(false); setShowRun(false); setPlanPreview(undefined);
    setCompareId(groupId); setRunId(undefined); setProjectId(""); setSelected(null);
    replaceWorkspaceLocation(`/workspace?compare=${encodeURIComponent(groupId)}`);
  };
  const leaveCompare = () => { setCompareId(undefined); replaceWorkspaceLocation("/workspace"); };
  const openCompareRun = (id: string) => { setCompareId(undefined); chooseRun(id); };
  const openCompareForm = () => {
    const id = episodeId.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id) || !script.trim()) {
      setFormError("请填写由字母、数字、下划线或连字符组成的集号和剧本。"); return;
    }
    if (!online) { setFormError("连接后端后才能做 A/B 对比。"); return; }
    setFormError("");
    setCompareOpen(true);
  };
  const chooseDemo = (sample: Board) => {
    setRunId(undefined); setProjectId(""); setBase(sample); setPlacements(readPlacements(sample.id));
    setSelected(null);
    replaceWorkspaceLocation(sample.example ? `/workspace?sample=${encodeURIComponent(sample.id)}` : "/workspace");
  };
  const askToDelete = (projectId: string | null, episodeId?: string) => {
    setDeleteError("");
    setDeleteTarget({ projectId, episodeId });
  };
  const clearLocalDrafts = (ids: string[]) => {
    removeDraft(ids);
    try {
      for (const id of ids) {
        localStorage.removeItem(canvasLayoutKey(id));
        localStorage.removeItem(`lc-crew:v2:${id}`);
      }
    } catch { /* The episode index was already saved. */ }
  };
  const showAfterDelete = (remainingProjects: SeriesProject[], hidden: string[]) => {
    setOpenedArtifact(null);
    const next = remainingProjects.find(project => project.episodes.length);
    if (next) openProjectEpisode(next, next.episodes[0]);
    else {
      setScript("");
      chooseDemo(availableDemo(hidden));
    }
  };
  const confirmDelete = () => {
    if (!deleteTarget) return;
    const { projectId: targetProject, episodeId: id } = deleteTarget;
    try {
      if (targetProject === null) {
        const ids = id ? [id] : demoEpisodes.map(episode => episode.id);
        const hidden = hideDemoEpisodes(ids);
        setHiddenDemos(hidden);
        if (!runId && ids.includes(base.id)) {
          if (id) showAfterDelete([], hidden);
          else showAfterDelete(projects, hidden);
        }
      } else if (id) {
        const result = deleteSavedEpisode(targetProject, id);
        if (!result) { setDeleteError("找不到此单集，请刷新后重试。"); return; }
        setProjects(result.projects);
        clearLocalDrafts([id]);
        if (!runId && base.id === id) {
          setOpenedArtifact(null);
          if (result.adjacent) openProjectEpisode(result.project, result.adjacent);
          else showAfterDelete([], hiddenDemos);
        }
      } else {
        const result = deleteSavedProject(targetProject);
        if (!result) { setDeleteError("找不到此项目，请刷新后重试。"); return; }
        setProjects(result.projects);
        clearLocalDrafts(result.project.episodes.map(episode => episode.id));
        if (!runId && projectId === targetProject) showAfterDelete(result.projects, hiddenDemos);
      }
      setDeleteTarget(undefined);
    } catch { setDeleteError("当前浏览器无法保存删除操作。"); }
  };
  const placeRole = (id: string, position: Position, from?: string) => {
    if (source.nodeWorkflow) {
      const trialRole = placeableWorkflowRoles.find(role => role.id === id);
      if (!trialRole) return;
      const existing = id === storyboardArtist ? workflowShotList(rawBoard.items) : undefined;
      if (existing) { setSelected(existing.id); return; }
      const input = rawBoard.items.find(item => item.id === from)?.artifactType;
      const card = workflowRoleCard(id, `crew:${id}:${crypto.randomUUID()}`, position, undefined, workflowOutputForInput(id, input));
      if (id === firstFrameDesigner) {
        const usedShots = new Set(rawBoard.items.filter(item => item.artifactType === "shot.image" && item.roleId)
          .map(item => draft.configs[item.id]?.workflowParams?.shotNumber ?? item.workflowShotNumber ?? 1));
        let shotNumber = 1;
        while (usedShots.has(shotNumber)) shotNumber++;
        const list = workflowShotList(rawBoard.items);
        const shotCount = list ? (workflowResults[list.id]?.value as { shots?: unknown[] } | undefined)?.shots?.length : undefined;
        card.workflowShotNumber = shotCount && shotNumber > shotCount ? 1 : shotNumber;
        card.title += " " + String(rawBoard.items.filter(item => item.roleId === id).length + 1).padStart(2, "0");
      } else if (id !== storyboardArtist) {
        const count = rawBoard.items.filter(item => item.roleId === id).length + 1;
        card.title += " " + String(count).padStart(2, "0");
      }
      if (from && connectionError({ ...rawBoard, items: [...rawBoard.items, card] }, workflowRoles, from, card.id)) return;
      updateDraft(source.id, previous => ({
        ...previous, items: [...previous.items, card],
        links: from ? [...previous.links, { from, to: card.id, editable: true }] : previous.links,
      }));
      setSelected(card.id);
      return;
    }
    const role = visibleRoles.find(role => role.id === id);
    if (!role) return;
    const card = roleItem(role, position);
    if (from && connectionError({ ...rawBoard, items: [...rawBoard.items, card] }, catalogRoles, from, card.id)) return;
    if (!removedIds.has(card.id) && !rawBoard.items.some(item => item.roleId === id)) {
      const next = [...placements, { roleId: id, position }];
      setPlacements(next);
      try { localStorage.setItem("lc-crew:v2:" + board.id, JSON.stringify(next)); } catch { /* storage may be unavailable */ }
    }
    if (from || removedIds.has(card.id)) updateDraft(source.id, previous => {
      const linkExists = previous.links.some(edge => edge.from === from && edge.to === card.id) ||
        source.edges.some(edge => edge.from === from && edge.to === card.id && !previous.removedPresetLinks?.some(removed => removed.from === from && removed.to === card.id));
      return { ...previous, links: from && !linkExists ? [...previous.links, { from, to: card.id, editable: true }] : previous.links,
        removedItems: previous.removedItems?.filter(removedId => removedId !== card.id) };
    });
    setSelected(card.id);
  };

  const mutation = useMutation({
    mutationFn: ({ request }: { request: NewEpisode; projectEpisodeId?: string }) => submitEpisode(request),
    onSuccess: (response, { request, projectEpisodeId }) => {
      setShowRun(false);
      setPlanPreview(undefined);
      setPlanToggles({});
      if (request.seriesKey) {
        const stored = readProjects().map(project => project.id === request.seriesKey ? {
          ...project, episodes: project.episodes.map(episode => episode.id === projectEpisodeId ?
            { ...episode, runId: response.runId, script: request.script } : episode),
        } : project);
        try { saveProjects(stored); setProjects(stored); } catch { chooseRun(response.runId); }
      } else { setScript(""); chooseRun(response.runId); }
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });
  const planMutation = useMutation({
    mutationFn: (request: PlanRequest) => buildPlan(request),
    onSuccess: response => { setPlanPreview(response); setPlanToggles(planToggleState(response.plan)); },
  });
  // 人工打回：后端会停下当前暂停中的运行，并在同一工作目录按原始请求重开一个
  // 新 run；前端只负责把视图切到新 runId。
  const reworkMutation = useMutation({
    mutationFn: (request: ReworkRequest) => reworkRun(runId!, request),
    onSuccess: result => {
      setReworkTarget(undefined);
      setReworkNote("");
      setReworkShotIds([]);
      setReworkHint("");
      const reused = (result.reusedStages || []).join("、");
      const scope = result.resumed
        ? `（只重跑受影响段${reused ? `，已复用 ${reused}` : ""}）`
        : "（没有可复用检查点，完整重跑）";
      const shots = result.shots?.length ? `，只重算 ${result.shots.length} 镜` : "";
      setReworkNotice({ runId: result.runId, text: `已打回：从〈${result.from || "当前阶段"} 阶段〉重做${scope}${shots}，新运行已开始` });
      chooseRun(result.runId);
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });
  const requestReworkNode = () => {
    if (!reworkNode) return;
    if (!paused) { setReworkHint("请先暂停任务，再在运行图上打回节点。"); return; }
    if (!reworkNode.artifacts.length && !reworkNode.roles.length) {
      setReworkHint("这个节点没有可打回的产物或职位。"); return;
    }
    setReworkHint("");
    reworkMutation.reset();
    setReworkNote("");
    setReworkShotIds([]);
    setReworkTarget(reworkNode);
  };
  // 镜头多选只在「已暂停 + 有镜头清单 + 打回目标是镜头级」时出现。
  const showReworkShots = !!reworkTarget?.shotLevel && paused && reworkShots.length > 0;
  const toggleReworkShot = (id: string) => setReworkShotIds(previous =>
    previous.includes(id) ? previous.filter(entry => entry !== id) : [...previous, id]);
  const openForm = () => {
    closeProjects(); setEpisodeId(board.code); setFormError(""); mutation.reset(); planMutation.reset();
    setPlanPreview(undefined); setPlanToggles({}); setShowRun(true);
  };
  const planRequestBody = (): PlanRequest | undefined => {
    const id = episodeId.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id) || !script.trim()) {
      setFormError("请填写由字母、数字、下划线或连字符组成的集号和剧本。"); return;
    }
    if (!online) { setFormError("连接后端后才能预览计划。"); return; }
    setFormError("");
    const episodeRoles = new Set(catalogRoles.map(role => role.id));
    const crewAdd = placements.map(item => item.roleId).filter(role => episodeRoles.has(role));
    return { script, episodeId: id, ...planToggles, ...(crewAdd.length ? { crewAdd } : {}),
      ...(Object.keys(projectParams).length ? { params: projectParams } : {}) };
  };
  const previewPlan = () => {
    const request = planRequestBody();
    if (request) planMutation.mutate(request);
  };
  // Switching a planned node patches the preview in place; re-previewing sends
  // these switches back to /v1/plan so the backend re-plans against them.
  const togglePlanSwitch = (toggle: string) => {
    if (!planPreview) return;
    const enabled = !planPreview.plan.nodes.some(node => node.toggle === toggle && node.status !== "skipped");
    setPlanPreview({ ...planPreview, plan: togglePlanOption(planPreview.plan, toggle, enabled) });
    setPlanToggles(previous => ({ ...previous, [toggle]: enabled }));
  };
  const submitRun = (plan?: Plan) => {
    const id = episodeId.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id) || !script.trim()) {
      setFormError("请填写由字母、数字、下划线或连字符组成的集号和剧本。"); return;
    }
    setFormError("");
    if (activeProject && id !== board.code) { setFormError("此单集的集号为 " + board.code); return; }
    if (online) {
      const episodeRoles = new Set(catalogRoles.map(role => role.id));
      const crewLlm = Object.fromEntries(rawBoard.items.flatMap(item => {
        const llm = draft.configs[item.id]?.llm;
        if (item.kind !== "crew" || !item.roleId || !episodeRoles.has(item.roleId) || !llm?.enabled) return [];
        const { enabled, ...parameters } = llm;
        return [[item.roleId, parameters]];
      }));
      mutation.mutate({ projectEpisodeId: episode?.id, request: { episodeId: id,
        out: activeProject ? `outputs/frontend/${activeProject.id}/${episode?.outputKey ?? id}` : `outputs/frontend/${id}`,
        script, video: true, seriesKey: activeProject?.id,
        crewAdd: placements.map(item => item.roleId).filter(role => episodeRoles.has(role)), crewLlm, ...(plan ? { plan } : {}),
        ...(Object.keys(projectParams).length ? { params: projectParams } : {}) } });
    } else if (activeProject) {
      const next = projects.map(project => project.id === activeProject.id ? {
        ...project, episodes: project.episodes.map(episode => episode.id === board.id ? { ...episode, script } : episode),
      } : project);
      try { saveProjects(next); setProjects(next); setShowRun(false); }
      catch { setFormError("当前浏览器无法保存剧本。"); }
    } else {
      const draft: Board = { id: `draft:${id}`, title: "剧本草稿", code: id, items: [
        { ...roleItem(roles.find(role => role.id === "screenwriter")!, { x: 70, y: 105 }), title: "已导入剧本", description: script },
      ], edges: [] };
      chooseDemo(draft); setSelected("crew:screenwriter"); setShowRun(false);
    }
  };
  const runForm = (event: FormEvent) => {
    event.preventDefault();
    submitRun(planPreview?.plan);
  };

  const confirmation = deleteTarget && {
    episodeId: deleteTarget.episodeId,
    text: deleteTarget.projectId === null
      ? (deleteTarget.episodeId ? "从项目列表移除此示例？" : "从项目列表移除整个示例项目？")
      : (deleteTarget.episodeId ? "删除本集及其本地画布草稿？" : "删除整个项目及其所有单集和本地画布草稿？"),
    error: deleteError, onCancel: () => setDeleteTarget(undefined), onConfirm: confirmDelete,
  };
  const projectMenu = <section id="workspace-projects" className="workspace-projects glass" aria-label="系列项目" popover="auto" ref={projectsPopover}
    onToggle={event => { if (event.target === event.currentTarget && event.newState === "closed") setDeleteTarget(undefined); }}>
    <div className="project-menu-heading"><strong>系列项目</strong>
      <Button type="button" variant="ghost" className="icon-button" aria-label="新建系列项目" onClick={() => openFolderForm()}><Plus size={16} /></Button>
    </div>
    {visibleDemos.length > 0 && <ProjectFolder title="最后一班" episodes={visibleDemos} activeId={board.id}
      onOpen={episode => { closeProjects(); chooseDemo(availableDemo(hiddenDemos, episode.id)); }}
      onDeleteProject={() => askToDelete(null)} onDelete={episode => askToDelete(null, episode.id)}
      confirmation={deleteTarget?.projectId === null ? confirmation : undefined} />}
    {projects.map(project => <ProjectFolder key={project.id} title={project.title} episodes={project.episodes} activeId={activeEpisodeId}
      onOpen={episode => { closeProjects(); openProjectEpisode(project, episode); }} onAdd={() => openFolderForm(project)} onOpenRun={chooseRun}
      onDeleteProject={() => askToDelete(project.id)} onDelete={episode => askToDelete(project.id, episode.id)}
      confirmation={deleteTarget?.projectId === project.id ? confirmation : undefined} />)}
    <div className="project-menu-heading project-run-heading"><strong>后端任务</strong>
      <Button type="button" variant="ghost" className="icon-button" aria-label="新建任务" onClick={openForm}><Plus size={16} /></Button>
    </div>
    {history.data?.length ? history.data.map(item => <button type="button" key={item.runId}
      className={"episode-row" + (runId === item.runId ? " is-current" : "")} onClick={() => chooseRun(item.runId)}>
      <span className={"state-dot state-dot--" + (item.state === "succeeded" ? "ready" : item.state === "failed" ? "failed" : "waiting")} />
      <span>{displayRun(item)}</span><small>{runLabels[item.state]}</small>
    </button>) : <p className="project-menu-note">{online ? "尚无运行记录" : "当前可浏览本地演示"}</p>}
  </section>;
  const header = <header className="workspace-header">
    <div className="workspace-title">
      <Button type="button" variant="ghost" className="workspace-project-toggle glass glass-capsule" popoverTarget="workspace-projects" aria-label="项目" title={board.title}>
        <FolderClosed size={15} /><span>{board.title}</span>{board.code && <small className="current-episode">{board.code}</small>}<ChevronDown size={13} />
      </Button>
      {runId && <span className="view-badge">职位视角</span>}
    </div>
    <div className="workspace-actions">
      {runId && pending && <>
        <Button type="button" variant="secondary" className="run-button" onClick={() => pauseMutation.mutate()}
          disabled={paused || pauseRequested || pauseMutation.isPending}>暂停</Button>
        <Button type="button" variant="secondary" className="run-button" onClick={() => resumeMutation.mutate()}
          disabled={!paused || resumeMutation.isPending}>继续</Button>
        {chosen && <Button type="button" variant="secondary" className="run-button" onClick={requestReworkNode}
          disabled={reworkMutation.isPending} aria-disabled={!paused}
          title={!paused ? "请先暂停任务" : reworkNode ? "打回该节点：" + reworkNode.title : "打回该节点"}>
          打回该节点
        </Button>}
      </>}
      {budget?.enabled && <div className="budget-indicator">
        {budget.remainingCny != null ? `余额 ¥${budget.remainingCny.toFixed(2)}` : `已用 ¥${(budget.spentCny || 0).toFixed(2)}`}
        {budget.tier3SeriesMax != null && ` · Tier3 ${budget.tier3Used || 0}/${budget.tier3SeriesMax}`}
      </div>}
      {source.nodeWorkflow
        ? rawBoard.items.length > 0 && <Button variant="primary" className="run-button" onClick={() => startWorkflow()} disabled={workflowMutation.isPending}>
          <Play fill="currentColor" size={14} />{workflowMutation.isPending ? "运行中…" : "运行画布"}
        </Button>
        : <Button variant="primary" className="run-button" onClick={openForm}><Play fill="currentColor" size={14} />{online ? "运行本集" : "导入剧本"}</Button>}
    </div>
  </header>;

  if (compareId) {
    return <ComparePage key={compareId} groupId={compareId} onBack={leaveCompare} onOpenRun={openCompareRun} />;
  }

  if (isPrevisPage) {
    const node = rawBoard.items.find(item => item.id === previsNodeId && item.roleId === "previs");
    const shotSource = node && rawBoard.edges.find(edge => edge.to === node.id &&
      rawBoard.items.some(item => item.id === edge.from && item.artifactType === "shot.list"));
    const shotList = shotSource ? (workflowResults[shotSource.from]?.value as { shots?: { shotId?: string; description?: string }[] } | undefined)?.shots : undefined;
    const result = node && workflowResults[node.id];
    return <PrevisPage key={node?.id} title={board.title} code={board.code} node={node?.title} backHref={canvasHref}
      onBack={() => {
        if (node) setSelected(node.id);
        if (window.history.state?.workspaceFrom === canvasHref) window.history.back();
        else replaceWorkspaceLocation(canvasHref);
      }}
      basis={node ? previsBases[node.id] : ""} layouts={previsLayouts(result)} session={node && previsFor(node.id)}
      shotOptions={shotList} running={workflowMutation.isPending} hasShotInput={!!shotSource}
      error={result?.error || workflowMutation.error?.message || storageError}
      onGenerate={() => { if (node) startWorkflow(node.id); }}
      updateSession={change => { if (node) updatePrevis(node.id, change); }} />;
  }

  return <>
    <WorkspaceShell header={header} shellRef={shell}>
      {projectMenu}
      <ProductionCanvas board={board} display={grouped} selected={selectedMember} onSelect={id => {
        setOpenedArtifact(null); setSelected(id); setReworkHint("");
      }}
        onOpenArtifact={source.nodeWorkflow ? id => {
          setOpenedArtifact(previous => ({ id, revision: (previous?.revision ?? 0) + 1 }));
          setSelected(id);
        } : undefined}
        onAddRole={placeRole} roles={source.nodeWorkflow ? placeableWorkflowRoles : visibleRoles} onImport={openForm} getFitPadding={getFitPadding} highlights={dependencies?.highlights}
        composer={composer} onCreateProduct={createProduct} onInsertRole={insertRole} onDeleteCards={deleteCards}
        onUploadProduct={position => {
          if (!source.nodeWorkflow) { setUploadTarget({ position }); return; }
          const item = workflowStoryCard(`script:${crypto.randomUUID()}`, position);
          updateDraft(source.id, previous => ({ ...previous, items: [...previous.items, item] }));
          setSelected(item.id);
        }}
        onAddFrame={source.nodeWorkflow ? position => {
          const item = workflowFrameCard(`frame:${crypto.randomUUID()}`, position);
          updateDraft(source.id, previous => ({ ...previous, items: [...previous.items, item] }));
          setSelected(item.id);
        } : undefined}
        connectionError={validateLink} onConnectCards={connectCards} onRemoveLinks={removeLinks} />
      <div className="workspace-notices">
        {source.nodeWorkflow && workflowMutation.isError && workflowMutation.variables?.boardId === source.id &&
          <p className="board-notice" role="alert">{workflowMutation.error.message}</p>}
        {storageError && <p className="board-notice" role="alert">{storageError}</p>}
        {paused && pending && <p className="board-notice" role="status">已暂停</p>}
        {pauseRequested && !paused && pending &&
          <p className="board-notice" role="status">暂停请求已提交，等待当前阶段跑到边界…</p>}
        {reworkHint && <p className="board-notice" role="alert">{reworkHint}</p>}
        {reworkNotice && reworkNotice.runId === runId && <p className="board-notice" role="status">{reworkNotice.text}</p>}
        {pending && liveGraph.data?.graph?.summary && <p className="board-notice plan-summary" role="status">
          职位 {liveGraph.data.graph.summary.positions} · 已完成 {liveGraph.data.graph.summary.done} · 待执行 {liveGraph.data.graph.summary.pending} · 已跳过 {liveGraph.data.graph.summary.skipped}
        </p>}
        {(pending || run.isError || run.data?.state === "failed") && <p className="board-notice" role="status">
          {run.isError ? run.error.message : pending ? run.stage || "等待任务开始" : run.data?.error || run.data?.result?.reason || "任务失败"}
        </p>}
        {(pauseMutation.isError || resumeMutation.isError) && <p className="board-notice" role="alert">
          {(pauseMutation.error || resumeMutation.error)?.message}
        </p>}
      </div>
      {removed?.boardId === source.id && <div className="canvas-undo" role="status">
        已删除 <Button type="button" variant="ghost" onClick={undoDelete}>撤销</Button>
      </div>}
    </WorkspaceShell>
    {uploadTarget && <ArtifactUploadDialog fixedType={uploadType} isScene={uploadTarget.item?.kind === "scene"}
      types={uploadTypes} onClose={() => setUploadTarget(undefined)} onSave={(type, upload) => {
        const existing = uploadTarget.item;
        const item = existing || artifactCard(`product:${crypto.randomUUID()}`, type, uploadTarget.position);
        const counterpart = existing ? undefined : assetCompanionType(type);
        const added = counterpart ? [item, {
          ...artifactCard(`product:${crypto.randomUUID()}`, counterpart, item.position), groupWith: item.id,
        }] : [item];
        updateDraft(source.id, previous => ({ ...previous,
          items: existing ? previous.items : [...previous.items, ...added], uploads: { ...previous.uploads, [item.id]: upload },
          configs: existing ? { ...previous.configs, [item.id]: { ...previous.configs[item.id], document: undefined,
            documentRevision: undefined, reviewedDraft: chosen?.id === existing.id ? reviewedRevision : undefined } } : previous.configs,
        }));
        if (item.kind === "scene" || fileFamily(type) === "image") {
          setPreviews(previous => ({ ...previous, [cardKey(item.id)]: "original" }));
        }
        setSelected(item.id);
        setUploadTarget(undefined);
      }} />}
    <Modal open={!!folderForm} onOpenChange={open => { if (!open) setFolderForm(undefined); }}
      title={folderForm === "new" ? "新建系列项目" : "新建单集"}>
      <form className="run-form" onSubmit={submitFolder}>
        <label>{folderForm === "new" ? "系列名称" : "单集名称"}<input value={folderName} onChange={event => setFolderName(event.target.value)} maxLength={80} required /></label>
        <label>{folderForm === "new" ? "首集集号" : "集号"}<input value={folderCode} onChange={event => setFolderCode(event.target.value)} maxLength={32} required /></label>
        <fieldset className="episode-templates">
          <legend>{folderForm === "new" ? "首集画布模板" : "画布模板"}</legend>
          {workflowTemplates.map(template => <label key={template.id} className="episode-template">
            <input type="radio" name="episode-template" value={template.id} checked={folderTemplate === template.id}
              onChange={() => setFolderTemplate(template.id)} />
            <span><strong>{template.title}</strong><small>{template.description}</small></span>
          </label>)}
        </fieldset>
        {folderError && <p className="form-error" role="alert">{folderError}</p>}
        <div className="form-actions"><Button type="submit" variant="primary">创建</Button></div>
      </form>
    </Modal>
    <Modal open={showRun} onOpenChange={open => { setShowRun(open); if (!open) setPlanPreview(undefined); }}
      className={planPreview ? "dialog-content--wide" : ""} title={online ? "运行本集" : "导入剧本"}
      description={online ? "按后端单集流程运行剧本，画布产物可在各自的卡片上单独生成。" : "将剧本载入画布草稿。连接后端后可提交运行。"}>
      <form className="run-form" onSubmit={runForm}>
        <label>集号<input value={episodeId} onChange={event => setEpisodeId(event.target.value)} placeholder="例如 E03" readOnly={!!activeProject} required /></label>
        <label>剧本文本<textarea value={script} onChange={event => setScript(event.target.value)} rows={8} placeholder="粘贴剧本，或选择本地文件…" required /></label>
        <label className="file-field">选择本地剧本<input type="file" accept=".txt,.md,text/plain,text/markdown" onChange={event => {
          const file = event.target.files?.[0];
          if (file) void file.text().then(setScript).catch(() => setFormError("读取剧本失败。"));
        }} /></label>
        {paramsSchema.data && (() => {
          const fields = Object.entries(paramsSchema.data.groups.project?.fields ?? {});
          const control = (key: string, field: ParamField) => {
            const value = projectParams[key];
            if (field.control === "switch") return (
              <input type="checkbox" checked={Boolean(value)}
                onChange={event => setProjectParams(previous => ({ ...previous, [key]: event.target.checked }))} />
            );
            if (field.control === "number") return (
              <input type="number" min={field.min} max={field.max} step={field.step}
                value={value === undefined || value === null ? "" : String(value)}
                onChange={event => setProjectParams(previous => ({ ...previous, [key]: event.target.value === "" ? field.default : event.target.valueAsNumber }))} />
            );
            return <input type="text" value={value === undefined || value === null ? "" : String(value)}
              placeholder={field.help || ""}
              onChange={event => setProjectParams(previous => ({ ...previous, [key]: event.target.value }))} />;
          };
          const cell = ([key, field]: [string, ParamField]) => (
            <label key={key} title={field.help || ""}>{field.label}{control(key, field)}
              {field.help && <span className="param-help">{field.help}</span>}
            </label>
          );
          const simple = fields.filter(([, field]) => !field.advanced);
          const advanced = fields.filter(([, field]) => field.advanced);
          return (
            <section className="param-section" aria-label="项目参数">
              <div className="param-section-head"><strong>项目参数</strong><span>一次运行内共享，留空用默认</span></div>
              {!!paramsSchema.data.presets && Object.keys(paramsSchema.data.presets).length > 0 && (
                <div className="param-presets" aria-label="参数预设">
                  <span>预设：</span>
                  {Object.entries(paramsSchema.data.presets).map(([key, preset]) => (
                    <Button key={key} type="button" variant="ghost"
                      onClick={() => setProjectParams(previous => ({ ...previous, ...preset.params }))}>
                      {preset.title}
                    </Button>
                  ))}
                  <Button type="button" variant="ghost"
                    onClick={() => setProjectParams(Object.fromEntries(fields.map(([key, field]) => [key, field.default])))}>
                    重置默认
                  </Button>
                </div>
              )}
              <div className="param-grid">{simple.map(cell)}</div>
              {advanced.length > 0 && <details className="param-advanced"><summary>高级参数</summary>
                <div className="param-grid">{advanced.map(cell)}</div>
              </details>}
            </section>
          );
        })()}
        {(formError || mutation.error || planMutation.error) && <p className="form-error" role="alert">
          {formError || mutation.error?.message || planMutation.error?.message}
        </p>}
        <div className="form-actions">
          <Button type="button" onClick={openCompareForm} disabled={!online || mutation.isPending || planMutation.isPending}>
            A/B 对比
          </Button>
          <Button type="button" onClick={previewPlan} disabled={!online || planMutation.isPending}>
            {planMutation.isPending ? "预览中…" : planPreview ? "重新预览" : "预览计划"}
          </Button>
          <Button type="button" onClick={() => setShowRun(false)}>取消</Button>
          <Button variant="primary" type="submit" disabled={mutation.isPending}>{mutation.isPending ? "正在提交…" : online ? "提交运行" : "载入画布"}</Button>
        </div>
      </form>
      {planPreview && <section className="plan-preview" aria-label="计划预览">
        <div className="plan-preview-toolbar"><strong>计划预览</strong>
          <span className="view-badge">产物视角</span>
          <span>{planPreview.plan.nodes.length} 个节点 · {planPreview.plan.edges.length} 条连线</span>
          {!!planPreview.plan.params && <span>参数 {Object.keys(planPreview.plan.params).length} 项</span>}
          {planPreview.plan.ok === false && <span className="form-error">计划不可执行</span>}
        </div>
        <PlanPreview plan={planPreview.plan} onToggle={togglePlanSwitch} />
        <div className="plan-preview-notes">
          {!!planPreview.plan.errors?.length && <ul className="plan-warnings">
            {planPreview.plan.errors.map(error => <li key={error} className="form-error">{error}</li>)}
          </ul>}
          {planPreview.warnings.length > 0 && <ul className="plan-warnings">
            {planPreview.warnings.map(warning => <li key={warning} className="plan-warning">{warning}</li>)}
          </ul>}
          <p className="plan-skips">
            跳过阶段：{planPreview.plan.skips.stages.map(name => planPreview.plan.toggles?.[name] || planOptionTitles[name] || name).join("、") || "无"}
            {" · "}跳过职位：{planPreview.plan.skips.roles.map(id => catalogRoles.find(role => role.id === id)?.title || id).join("、") || "无"}
          </p>
        </div>
        <div className="form-actions">
          <Button type="button" onClick={() => setPlanPreview(undefined)}>关闭预览</Button>
          <Button variant="primary" type="button" onClick={() => submitRun(planPreview.plan)}
            disabled={mutation.isPending || planPreview.plan.ok === false}>
            {mutation.isPending ? "正在提交…" : "按计划运行"}
          </Button>
        </div>
      </section>}
    </Modal>
    <Modal open={!!reworkTarget} onOpenChange={open => { if (!open) setReworkTarget(undefined); }}
      title="打回该节点"
      description={reworkTarget ? `打回「${reworkTarget.title}」：${[...reworkTarget.artifacts, ...reworkTarget.roles].join("、") || "未指定产物"}。后端会停下当前运行，并在同一工作目录按原始请求重开一个新运行。` : undefined}>
      <form className="run-form" onSubmit={event => {
        event.preventDefault();
        if (!reworkTarget || reworkMutation.isPending) return;
        reworkMutation.mutate({ artifacts: reworkTarget.artifacts, roles: reworkTarget.roles,
          ...(showReworkShots && reworkShotIds.length ? { shots: reworkShotIds } : {}),
          note: reworkNote.trim() || undefined });
      }}>
        {showReworkShots && <fieldset className="rework-shots">
          <legend>镜头（不选 = 全部镜头）</legend>
          <div className="rework-shots-head">
            <Button type="button" variant="ghost" className="rework-shots-action"
              onClick={() => setReworkShotIds(reworkShots.map(shot => shot.id))}>全选</Button>
            <Button type="button" variant="ghost" className="rework-shots-action"
              onClick={() => setReworkShotIds([])}>清空</Button>
            <small>已选 {reworkShotIds.length} / {reworkShots.length}</small>
          </div>
          <div className="rework-shots-list">
            {reworkShots.map(shot => <label key={shot.id} className="rework-shot">
              <input type="checkbox" checked={reworkShotIds.includes(shot.id)} onChange={() => toggleReworkShot(shot.id)} />
              <span>{shot.title || shot.id}</span>
            </label>)}
          </div>
        </fieldset>}
        <label>备注（可选）<textarea value={reworkNote} onChange={event => setReworkNote(event.target.value)}
          rows={3} maxLength={500} placeholder="例如：首帧人物不像，重画这一镜。" /></label>
        {reworkMutation.isError && <p className="form-error" role="alert">{reworkMutation.error.message}</p>}
        <div className="form-actions">
          <Button type="button" onClick={() => setReworkTarget(undefined)}>取消</Button>
          <Button variant="primary" type="submit" disabled={reworkMutation.isPending}>
            {reworkMutation.isPending ? "正在打回…" : "确认打回"}
          </Button>
        </div>
      </form>
    </Modal>
    <CompareDialog open={compareOpen} onClose={() => setCompareOpen(false)}
      script={script} episodeId={episodeId.trim()} schema={paramsSchema.data} baseParams={projectParams}
      roles={catalogRoles} onStarted={enterCompare} />
  </>;
}
