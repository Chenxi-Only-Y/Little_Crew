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
import { currentRoleTitle, episodeCanvasRoles, roleItem, roles, type CrewRole, type TextModel } from "../../features/crew/roles";
import { demoBoards } from "./demo";
import { displayRun, useDelivery } from "../../features/delivery/live";
import { NodeDetails } from "../../features/inspector/Inspector";
import { dependencyLabel, itemOutputs, roleDependencies } from "../../features/crew/dependencies";
import { runLabels, useRun, useRuns } from "../../features/runs/useRuns";
import { artifactUrl, generateCanvasImage, readJson, runNodeWorkflow, submitEpisode, type ImageServiceChoice, type NewEpisode, type NodeWorkflowRequest } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import {
  artifactCard, canvasLayoutKey, connectionError, planInsertion, productKind, readCanvasLayout, resolveImageSettings, productVersions, roleArtifactTypes, selectedProductVersion,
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
import { assetCompanionType, groupDefinition, groupSlot, groupWorkflow, isEditableWorkflowDocument, isEmptyAssetSetting,
  isInternalWorkflowArtifact, presentWorkflow, reviewedShotList } from "../../features/canvas/workflowPresentation";

type Placement = { roleId: string; position: Position };

function readPlacements(boardId: string): Placement[] {
  try {
    const value = JSON.parse(localStorage.getItem(`lc-crew:${boardId}`) || "[]");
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
  const visibleRoles = useMemo(() => catalogRoles.filter(role => !role.executionChannel), [catalogRoles]);

  const [runId, setRunId] = useState<string | undefined>(() => new URLSearchParams(location.search).get("run") || undefined);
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
  const [episodeId, setEpisodeId] = useState("");
  const [script, setScript] = useState(() => projects.find(project => project.id === projectId)?.episodes.find(episode => episode.id === base.id)?.script || "");
  const [formError, setFormError] = useState("");
  const run = useRun(runId);
  const delivery = useDelivery(runId, ["succeeded", "failed"].includes(run.data?.state || ""));
  const online = history.isSuccess;
  const pending = run.data?.state === "pending" || run.data?.state === "running";

  const fetched = useMemo<Board>(() => {
    const items: BoardItem[] = [];
    const edges: Board["edges"] = [];
    if (runId) {
      const graph = delivery.data?.graph;
      graph?.nodes.forEach((node, index) => items.push({
        id: `crew:${node.id}`, kind: "crew", title: node.title, label: node.department,
        executionChannel: node.type === "channel",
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
    }
    return { id: runId || "loading", title: run.data ? displayRun(run.data) : "任务工作台",
      code: run.data?.result?.episodeId || "", items, edges };
  }, [delivery.data, run.data, runId]);

  const source = runId ? fetched : base;
  const { draft, update: updateDraft, remove: removeDraft, storageError } = useCanvasDraft(source.id);
  const fileUrls = useArtifactFileUrls(draft.uploads);
  const episode = !runId ? projects.find(project => project.id === projectId)?.episodes.find(entry => entry.id === source.id) : undefined;
  const legacyPositions = useMemo(() => episode && !episode.template ? readCanvasLayout(episode.id).positions : undefined, [episode]);
  const legacyRoles = legacyPositions ? catalogRoles.flatMap(role => {
    if (role.id !== "storyboard_artist" && role.id !== "review_board") return [];
    const id = `crew:${role.id}`;
    const used = legacyPositions[id] || draft.configs[id] || draft.items.some(item => item.ownerId === id)
      || draft.links.some(edge => edge.from === id || edge.to === id);
    return used && !placements.some(item => item.roleId === role.id)
      ? [roleItem(role, { x: role.id === "storyboard_artist" ? 90 : 700, y: 155 })] : [];
  }) : [];
  const [previews, setPreviews] = useState<Record<string, string>>({});
  const [generating, setGenerating] = useState<Record<string, boolean>>({});
  const inFlight = useRef(new Set<string>());
  const [generationErrors, setGenerationErrors] = useState<Record<string, string>>({});
  const removedIds = new Set(draft.removedItems);
  const rawBoard: Board = {
    ...source, edges: [...source.edges.filter(edge => !draft.removedPresetLinks?.some(link => link.from === edge.from && link.to === edge.to)), ...draft.links]
      .filter(edge => !removedIds.has(edge.from) && !removedIds.has(edge.to)),
    items: [...source.items, ...legacyRoles, ...draft.items, ...placements.flatMap(placement => {
      const role = catalogRoles.find(item => item.id === placement.roleId);
      return role && !source.items.some(item => item.roleId === role.id) ? [roleItem(role, placement.position)] : [];
    })].filter(item => !removedIds.has(item.id)).map(original => {
      const document = draft.configs[original.id]?.document ?? original.document;
      const artifactType = source.nodeWorkflow ? draft.configs[original.id]?.workflowOutput ?? original.artifactType : original.artifactType;
      // Keep previously saved overrides from the former combined storyboard node.
      const roleId = original.roleId === firstFrameDesigner && artifactType !== "shot.image" ? storyboardArtist : original.roleId;
      const ports = source.nodeWorkflow ? workflowPorts(roleId, artifactType) : undefined;
      const item = { ...original, roleId, title: currentRoleTitle(roleId, original.title),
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
      executionChannel: role?.executionChannel ?? item.executionChannel, versionBadge,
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
    if (slot.type === "director") return [];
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
    replaceWorkspaceLocation(`/workspace?run=${encodeURIComponent(id)}`);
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
        localStorage.removeItem(`lc-crew:${id}`);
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
      try { localStorage.setItem("lc-crew:" + board.id, JSON.stringify(next)); } catch { /* storage may be unavailable */ }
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
  const openForm = () => { closeProjects(); setEpisodeId(board.code); setFormError(""); mutation.reset(); setShowRun(true); };
  const runForm = (event: FormEvent) => {
    event.preventDefault();
    const id = episodeId.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id) || !script.trim()) {
      setFormError("请填写由字母、数字、下划线或连字符组成的集号和剧本。"); return;
    }
    setFormError("");
    if (activeProject && id !== board.code) { setFormError("此单集的集号为 " + board.code); return; }
    if (online) {
      const episodeRoles = new Set(catalogRoles.filter(role => !role.executionChannel).map(role => role.id));
      const crewLlm = Object.fromEntries(rawBoard.items.flatMap(item => {
        const llm = draft.configs[item.id]?.llm;
        if (item.kind !== "crew" || !item.roleId || !episodeRoles.has(item.roleId) || !llm?.enabled) return [];
        const { enabled, ...parameters } = llm;
        return [[item.roleId, parameters]];
      }));
      mutation.mutate({ projectEpisodeId: episode?.id, request: { episodeId: id,
        out: activeProject ? `outputs/frontend/${activeProject.id}/${episode?.outputKey ?? id}` : `outputs/frontend/${id}`,
        script, video: true, seriesKey: activeProject?.id,
        crewAdd: placements.map(item => item.roleId).filter(role => episodeRoles.has(role)), crewLlm } });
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
    </div>
    <div className="workspace-actions">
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
      <ProductionCanvas board={board} display={grouped} selected={selectedMember} onSelect={id => { setOpenedArtifact(null); setSelected(id); }}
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
        {(pending || run.isError || run.data?.state === "failed") && <p className="board-notice" role="status">
          {run.isError ? run.error.message : pending ? run.stage || "等待任务开始" : run.data?.error || run.data?.result?.reason || "任务失败"}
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
    <Modal open={showRun} onOpenChange={setShowRun} title={online ? "运行本集" : "导入剧本"}
      description={online ? "按后端单集流程运行剧本，画布产物可在各自的卡片上单独生成。" : "将剧本载入画布草稿。连接后端后可提交运行。"}>
      <form className="run-form" onSubmit={runForm}>
        <label>集号<input value={episodeId} onChange={event => setEpisodeId(event.target.value)} placeholder="例如 E03" readOnly={!!activeProject} required /></label>
        <label>剧本文本<textarea value={script} onChange={event => setScript(event.target.value)} rows={8} placeholder="粘贴剧本，或选择本地文件…" required /></label>
        <label className="file-field">选择本地剧本<input type="file" accept=".txt,.md,text/plain,text/markdown" onChange={event => {
          const file = event.target.files?.[0];
          if (file) void file.text().then(setScript).catch(() => setFormError("读取剧本失败。"));
        }} /></label>
        {(formError || mutation.error) && <p className="form-error" role="alert">{formError || mutation.error?.message}</p>}
        <div className="form-actions"><Button type="button" onClick={() => setShowRun(false)}>取消</Button>
          <Button variant="primary" type="submit" disabled={mutation.isPending}>{mutation.isPending ? "正在提交…" : online ? "提交运行" : "载入画布"}</Button></div>
      </form>
    </Modal>
  </>;
}
