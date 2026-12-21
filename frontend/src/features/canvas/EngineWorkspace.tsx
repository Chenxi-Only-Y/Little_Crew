import { readDocument, documentNotice } from "../../shared/api/documents";
import { episodeScriptLimit } from "../../shared/productionLimits";
import { closeEditor, launchEditor, useEditorRequest, useExternalPreference, useProjectEditor } from "../../shared/api/externalEditors";
import { Dock, JianyingDock, OpenFilmDock, DirectBlender } from "./ExternalEditors";
import { EditingBackendSelect } from "./EditingBackendSelect";
import { useBlenderPlugin } from "../../shared/api/blender";
import { onTaskIntent } from "../runs/taskIntent";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type ReactNode } from "react";
import type { CharacterState } from "@aora-bot/react";
import { useMutation, useMutationState, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { nodeRunLocks, type NodeScope } from "./nodeRunLocks";
import { ChevronUp, CircleAlert, Download, FolderOpen, Globe, Pause, Play, SlidersHorizontal, TextCursorInput, UsersRound, X } from "lucide-react";
import catalog from "../../../../contracts/engines.json" with { type: "json" };
import { listSeriesAssets, listSeriesCharacters, readJson, renderPrevisPreview, saveSeriesCharacter, seriesAssetsKey, seriesCharactersKey, updateSeriesAssets, uploadTimelineMedia, uploadWorkflowAudio, uploadWorkflowFrame, uploadWorkflowVideo, collectWorkspace, type CanvasImageChoice, type CanvasMediaModels, type CanvasModelChoice, type CanvasVisionModels, type CharacterReference, type PrevisEdit, type ReferencePromptDetails } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import { MotionClip, MotionSummary } from "./MotionClip";
import type { Board, Position } from "../../shared/workspace";
import { queueRetake } from "./filmRetake";
import { openWorkspaceLocation, replaceWorkspaceLocation, withOpenDirector, workspaceDirectorHref, workspaceEditingHref, workspacePrevisHref, type DirectorView } from "../../app/AppNavigation";
import { ComfySettings, FramingSettings, GenerationDetails, GenerationPreview, GenerationSettings } from "./GenerationDetails";
import { ProductionCanvas } from "./ProductionCanvas";
import { UpstreamReferences } from "./UpstreamReferences";
import { activeConnections, cutReference, isPureSeriesReuse, imageReferenceCount, comfyMode, redrawCycle, uploadedImages, videoImages, videoSupportsInputs } from "./engineLinks";
import { freeChoices, freeTypes } from "./engineTasks";
import { EnginePicker, ProductMenu, type EngineOption } from "./EnginePicker";
import { ModelMenu, ModelSampling, textPreset, type Effort, type Tuning } from "./ModelTuning";
import { enginePlanStorageKey, initialEnginePlanRequest, plannedProducts, previewEnginePlan, type EngineNode, type EnginePlan as Plan, type EpisodeScript, type EnginePlanRequest as PlanRequest } from "./enginePlan";
import { webUrl } from "../../shared/webUrl";
import { ShowrunnerDialog } from "./ShowrunnerDialog";
import { episodeFolder } from "../../app/workspace/seasons";
import { DirectorDrawer, type DirectorCanvasPicker, type DirectorChange, type DirectorContext, type DirectorPreviewNode } from "./DirectorDrawer";
import { NavigationAction } from "../../app/NavigationAction";
import type { DirectorMentionHandle } from "./DirectorComposer";
import { useCanvasHistory, type CanvasChange } from "./canvasHistory";
import { dropMedia, type DragMedia } from "./assetDrag";
import { SeriesBindings } from "./SeriesBindings";
import { SeriesAssetLibrary, type SeriesContext } from "./SeriesAssetLibrary";
import { WebReferenceSearch } from "./WebReferenceSearch";
import { TimelineEditor, TimelineHeader, type TimelineEdit, type TimelineSource } from "./TimelineEditor";
import { applyContinuityEdit, checkLabels, defaultRevisionModel, defaultVisionModelId, handNames, issueLabels, maxImageReferences, modelLabels, musicCloudModel, numberControls, outputResolution, referenceVisionLabel, referenceVisionProducts, registryImagePrefix, registryVideoPrefix, speechCloudModel, textControls, videoModelGroups, visualColorOptions, visualLightingOptions, preservationLabel, reviewLabel, visualStyleOptions, visualVerdictLabel, workflowVision, workflowVisionFor, type ContinuityIssue, type ContinuityPair, type Control, type ModelField, type NodeEdit, type ReferenceKind, type VisualReview, type WebReferenceSource } from "./engineControls";
import { applyPrevisEdit, previsLayouts, previsRenderedMedia, previsRevision, workflowAudio, workflowClip, workflowImage } from "../canvas/nodeWorkflow";
import type { PrevisSession } from "./graphDraft";
import { workflowPorts } from "./workflowContracts";
import { PrevisPage, type LivePrevis, type PrevisGenerated } from "../inspector/PrevisPage";
import { WorkflowProductPreview } from "../inspector/WorkflowProductPreview";
import { WorkflowTextEditor, type EditedText } from "../inspector/WorkflowTextEditor";
import { editableTextProducts, workflowArtifact } from "./workflowArtifact";
import { type TextModel } from "../crew/roles";
import { ModelQuality } from "./ModelQuality";
import { RepairRegion } from "./RepairRegion";
import { openingGroups } from "./openingGroups";
import { validRegion, severityLabel, repairPrompt, repairLabel, categories } from "./mediaQuality";
import { FrameInspection } from "./FrameInspection";
import { MediaVersions, mediaProducts } from "./MediaVersions";
import { CrewHandoff } from "./CrewHandoff";
import { storySource, storyRequest } from "./storyBook";
import { StoryBookPanel } from "./StoryBookPanel";
import { EpisodeContinuity } from "./EpisodeContinuity";
import { VideoRepair } from "./VideoRepair";
import "./engineWorkspace.css";
import {
  type QualityRepair,
  type Result,
  type Run,
  type PrevisEvent,
  type Execution,
  type InspectorTab,
  type PendingEngine,
  type Draft,
  directorPlanIdentity,
  visionDefaults,
  blank,
  AUTO_RUN_KEY,
  AUTO_RUN_EVENT,
  readAutoRun,
  fitPadding,
  engineKind,
  previewLaneHeight,
  engineNodePosition,
  engines,
  productTitles,
  products,
  roleTitles,
  transferableInputs,
  removeImageMention,
  shiftLibraryMentions,
  editorFields,
  accepts,
  linkError,
  referenceSpecs,
  clipboardReferenceKind,
  sourcePlaceholder,
  hasNodeInput,
  post,
  runNotFound,
  adoptedUpload,
  readRun,
  restore,
  selectedPrevisNode,
  affectedNodes,
  trackRun,
  visionChoices,
  executionInputs,
  modelUses,
  keepResults,
  markResults,
  checkedRunResults,
  retainBetterVersion,
  attachOpinion,
  mergeResults,
  displayResult,
  updateShotNumber,
  applyReplanDraft
} from "./engineDraft";
import {
  ReferencePreviewImage,
  AddReference,
  DirectProductButton,
  DirectScriptButton,
  InlinePrompt
} from "./EngineInputFields";

export function EngineWorkspace({ id, code, title, presetType, canvasHref, canvasHeading, visible, previs, showrunner, editing, series, sourceScript, textModels = [], imageServices = [], mediaModels = {}, visionModels = {} }: {
  id: string; code: string; title: string; presetType: NonNullable<Board["engineWorkflow"]>;
  sourceScript?: string;
  canvasHref: string; canvasHeading: ReactNode; visible: boolean; previs?: { nodeId: string | null; shotId: string | null };
  showrunner?: { open: boolean; host: HTMLDivElement | null; view: DirectorView; onToggleView?: () => void;
    onClose?: () => void; onExpression?: (state?: CharacterState) => void; openCanvas: (keepDirector: boolean) => void;
    createEpisodes?: (request: PlanRequest, episodes: EpisodeScript[]) => void; seriesPending?: boolean; seriesError?: string;
    nextEpisodeId?: () => string; createProduction?: (change: DirectorChange) => Promise<void> } & DirectorCanvasPicker;
  editing?: { nodeId: string | null; onClose: () => void };
  series?: SeriesContext;
  textModels?: TextModel[]; imageServices?: CanvasImageChoice[]; mediaModels?: CanvasMediaModels; visionModels?: CanvasVisionModels;
}) {
  const storageKey = enginePlanStorageKey(id);
  const [directorScope, setDirectorScope] = useState<import("./DirectorComposer").DirectorScope>("auto");
  const blenderPlugin = useBlenderPlugin();
  const selectionKey = storageKey + ":active-previs";
  const [initialDraft] = useState(() => {
    try {
      const value = localStorage.getItem(storageKey);
      return { value, draft: restore(value) };
    } catch { return { value: null, draft: blank }; }
  });
  const [draft, setDraftState] = useState(initialDraft.draft);
  const latestDraft = useRef(draft);
  const storedDraft = useRef(initialDraft.value);
  const readLatestDraft = useCallback(() => {
    try {
      const value = localStorage.getItem(storageKey);
      if (storedDraft.current !== value) {
        storedDraft.current = value;
        return restore(value);
      }
    } catch { /* Keep the in-memory draft when browser storage is unavailable. */ }
    return latestDraft.current;
  }, [storageKey]);
  const history = useCanvasHistory(id);
  const planEpisodeId = /^[A-Za-z0-9_-]{1,32}$/.test(code) ? code : "EP" + id.replace(/-/g, "").slice(0, 20);
  const [form, setForm] = useState<PlanRequest>(() => draft.request ?? {
    ...initialEnginePlanRequest(planEpisodeId, presetType), style: series?.style ?? "", script: sourceScript ?? "",
    sceneContinuity: !!series,
  });
  const [runConfirmOpen, setRunConfirmOpen] = useState(false);
  const [scriptPlanning, setScriptPlanning] = useState(false);
  const [storyOpen, setStoryOpen] = useState(false);
  const [storyRevision, setStoryRevision] = useState<number>();
  const [seriesImportDraft, setSeriesImportDraft] = useState<{ openId: number; script: string }>();
  const [directorPick, setDirectorPick] = useState<((node: EngineNode) => void)>();
  const [crewLines, setCrewLines] = useState<import("./CrewPanel").CrewLine[]>([]);
  const [directorPreviewNodes, setDirectorPreviewNodes] = useState<DirectorPreviewNode[]>([]);
  const directorMention = useRef<DirectorMentionHandle>(null);
  const [directorMentionActive, setDirectorMentionActive] = useState(false);
  const [directorFocus, setDirectorFocus] = useState<{ id: string }>();
  const [deleteTarget, setDeleteTarget] = useState<string>();
  const [picker, setPicker] = useState<{ position: Position; anchor: Position; from?: string }>();
  const [scriptEdit, setScriptEdit] = useState<string>();
  const [splitSource, setSplitSource] = useState<{ nodeId: string; text: string; hash: string }>();
  const [documentId, setDocumentId] = useState<string>();
  const [continuityOpen, setContinuityOpen] = useState(false);
  const [selected, setSelected] = useState<string | null>(() => {
    if (previs) return null;
    const target = selectedPrevisNode(selectionKey);
    return draft.plan?.nodes.some(node => node.id === target && node.artifact === "previs.layouts") ? target : null;
  });
  const [directPrevis] = useExternalPreference("blender");
  const [directEditing] = useExternalPreference("openfilm");
  const editor = useProjectEditor(series?.key);
  const editorTool = editor.ready && editor.value !== "none" ? editor.value : "choose-editor";
  const intent = useEditorRequest();
  const [external, setExternal] = useState<typeof intent>();
  useEffect(() => {
    if (!visible || editing || previs) { setExternal(undefined); return; }
    if (intent && (!intent.episode || intent.episode === id)) {
      setExternal({ ...intent, node: intent.node ?? selected ?? undefined, episode: id });
      closeEditor(intent);
    }
  }, [intent, visible, editing, previs, id, selected]);
  useEffect(() => {
    if (!editor.pending && (external?.tool === "openfilm" || external?.tool === "jianying") &&
        external.tool !== editorTool) setExternal(undefined);
  }, [editor.pending, editorTool, external]);
  const [seriesPickerNode, setSeriesPickerNode] = useState<string>();
  const [canvasPicker, setCanvasPicker] = useState<{ nodeId: string; error?: string }>();
  const [webSearchNode, setWebSearchNode] = useState<string>();
  const creatingTimeline = useRef(false);
  const previsRenderStop = useRef(false);
  const [nodeTool, setNodeTool] = useState<{ id: string; tool: InspectorTab } | undefined>(() =>
    selected ? { id: selected, tool: "prompt" } : undefined);
  const [createdNodeId, setCreatedNodeId] = useState<string>();
  const [execution, setExecution] = useState<Execution>({});
  const [continuityFollowup, setContinuityFollowup] = useState<{ report: string; shotId: string; number: number; grouped?: boolean }>();
  const [versionsTarget, setVersionsTarget] = useState<string>();
  const [qualityRepair, setQualityRepair] = useState<QualityRepair>();
  const [pendingRepair, setPendingRepair] = useState<ContinuityIssue>();
  const [previsConfirmation, setPrevisConfirmation] = useState<{ onGenerated: PrevisGenerated }>();
  const previsCompletion = useRef<{ runId: string; nodeId: string; onGenerated: PrevisGenerated }>(undefined);
  const [storageError, setStorageError] = useState("");
  const [previsEvents, setPrevisEvents] = useState<{ runId: string; nodes: Record<string, LivePrevis> }>();
  const [activeExecution, setActiveExecution] = useState<{ runId: string; nodeIds: string[] }>();
  const [assetWarning, setAssetWarning] = useState("");
  const [nodeRunError, setNodeRunError] = useState("");
  const client = useQueryClient();
  const [showCreationBlock, setShowCreationBlock] = useState(false);
  const [storyboardNotice, setStoryboardNotice] = useState("");
  const [autoRun, setAutoRun] = useState(readAutoRun);
  const [replanNotice, setReplanNotice] = useState<{
    id: string; planHash: string; text: string; target?: string; nextCount: number;
  }>();
  const triedHistoryRecovery = useRef(false);
  const bootstrapped = useRef(false);
  const attemptedCatalogRefresh = useRef("");
  const seededModels = useRef<Set<string>>(new Set());

  useEffect(() => {
    const sync = () => setAutoRun(readAutoRun());
    window.addEventListener(AUTO_RUN_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(AUTO_RUN_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  function toggleAutoRun(next: boolean) {
    setAutoRun(next);
    try {
      localStorage.setItem(AUTO_RUN_KEY, next ? "true" : "false");
      window.dispatchEvent(new Event(AUTO_RUN_EVENT));
    } catch { /* Browser storage can be restricted in private windows. */ }
  }

  function writeBoard(key: string, value: string) {
    try { localStorage.setItem(key, value); }
    catch { throw new Error("画布保存失败。请检查可用空间和存储权限，再从任务中心核对运行记录。"); }
  }
  function setDraft(change: (current: Draft) => Draft, remember = false) {
    const before = readLatestDraft();
    const after = change(before);
    if (latestDraft.current === after) return;
    latestDraft.current = after;
    setDraftState(after);
    if (before === after) return;
    try {
      const value = JSON.stringify(after);
      localStorage.setItem(storageKey, value);
      storedDraft.current = value;
      setStorageError("");
    } catch { setStorageError("当前浏览器无法保存引擎草稿。"); }
    if (remember) history.record(() => restoreDraft(before, after));
  }

  function restoreDraft(target: Draft, from: Draft): CanvasChange {
    const current = readLatestDraft();
    const currentProducts = new Map(current.plan?.nodes.map(node => [node.id, node.artifact]));
    const edits = { ...target.edits };
    const sessions = { ...target.previsSessions };
    for (const node of target.plan?.nodes ?? []) {
      if (currentProducts.get(node.id) !== node.artifact) continue;
      if (from.edits[node.id] === target.edits[node.id]) {
        if (current.edits[node.id]) edits[node.id] = current.edits[node.id]; else delete edits[node.id];
      }
      if (from.previsSessions?.[node.id] === target.previsSessions?.[node.id]) {
        const session = current.previsSessions?.[node.id];
        if (session) sessions[node.id] = session; else delete sessions[node.id];
      }
    }
    const results = target.plan ? { ...target.results, ...keepResults(current, target.plan) } : target.results;
    for (const node of target.plan?.nodes ?? []) {
      if (from.results[node.id] !== target.results[node.id] && target.results[node.id]) results[node.id] = target.results[node.id];
    }
    const next = { ...target, edits, previsSessions: sessions, runId: current.runId, nodeRuns: current.nodeRuns, nodeScopes: current.nodeScopes,
      artifactNames: from.artifactNames === target.artifactNames ? current.artifactNames : target.artifactNames,
      continuityEdits: from.continuityEdits === target.continuityEdits ? current.continuityEdits : target.continuityEdits,
      results,
    };
    setDraft(() => next);
    setSelected(null);
    setNodeTool(undefined);
    setPicker(undefined);
    setScriptEdit(undefined);
    setCreatedNodeId(undefined);
    return () => restoreDraft(current, next);
  }

  const plan = draft.plan;
  function workflowInputs(current: Draft, timeline?: TimelineEdit, target?: string, repair?: ContinuityIssue) {
    const ids = new Set(current.plan?.nodes.map(node => node.id));
    const edits = timeline && target ? { ...current.edits, [target]: { ...current.edits[target], timelineEdit: timeline } } : current.edits;
    return {
      plan: current.request, confirmedHash: current.plan?.hash, seriesKey: series?.key, boardId: id,
      ...(!editor.ready ? { skipEditing: true } : {}),
      edits: Object.fromEntries(Object.entries(edits).filter(([key]) => ids.has(key))
        .map(([key, { webReferenceSources: _sources, ...edit }]) => [key, edit])),
      continuityEdits: applyContinuityEdit(current.continuityEdits, repair),
      previsEdits: Object.fromEntries(Object.entries(current.previsSessions ?? {}).flatMap(([key, session]) =>
        ids.has(key) && Object.keys(session.edits).length && session.basis === JSON.stringify(previsLayouts(current.results[key]))
          ? [[key, session.edits]] : [])),
    };
  }
  const season: import("./directorSeason").SeasonBridge = {
    read(boardId) {
      const episode = (series?.index?.episodes ?? series?.episodes)?.find(item => item.id === boardId);
      if (!episode) return;
      const current = boardId === id ? readLatestDraft() : restore(localStorage.getItem(enginePlanStorageKey(boardId)));
      if (!current.plan || !current.request) return;
      if (current.request.episodeId !== current.plan.episodeId) throw new Error("本集与草稿集号不符，请核对画布");
      const { plan: request, confirmedHash: _, ...fields } = workflowInputs(current);
      return { confirmedHash: current.plan.hash, context: { ...fields, boardId, request, seasonId: series?.season?.id } };
    },
    async sync(boardId, signal) {
      if (boardId === id || !(series?.index?.episodes ?? series?.episodes)?.some(item => item.id === boardId)) return false;
      const key = enginePlanStorageKey(boardId);
      const raw = localStorage.getItem(key);
      const previous = restore(raw);
      const runId = previous.seasonRunId;
      const plan = previous.plan;
      if (!runId || !plan || !previous.request) return false;
      const scoped = Object.entries(previous.nodeRuns ?? {}).find(([, run]) => run === runId)?.[0];
      if (!scoped && previous.runId !== runId) return false;
      const run = await readRun(runId);
      if (signal.aborted || isActive(run.state)) return true;
      const result = run.result;
      if (!result || result.planHash !== plan.hash || run.state === "interrupted" ||
          Object.values(previous.nodeRuns ?? {}).some(run => run !== runId)) {
        throw new Error("请打开本集核对运行结果，暂不重复提交。");
      }
      const versions = await readJson<Record<string, string>>("/v1/engine-input-versions", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal,
        body: JSON.stringify({ ...workflowInputs(previous), boardId }),
      });
      const scope = previous.nodeScopes?.[runId];
      const owned = new Set(scope?.writes ?? Object.keys(result.nodes));
      const nodes = Object.fromEntries(Object.entries(result.nodes).filter(([node]) => owned.has(node)));
      const checked = checkedRunResults({ ...result, nodes }, previous, versions);
      if (Object.keys(nodes).some(node => !checked[node] || checked[node].needsUpdate)) {
        throw new Error("本集输入已变化，请打开画布核对。");
      }
      const draft = { ...previous, seasonRunId: undefined, nodeRuns: { ...previous.nodeRuns },
        nodeScopes: { ...previous.nodeScopes }, runId: previous.runId === runId ? undefined : previous.runId };
      if (scoped) delete draft.nodeRuns[scoped];
      delete draft.nodeScopes[runId];
      const replan = result.replan;
      const next = replan && (replan.reason === "assets" ||
        Object.values(checked).some(row => row.type === "shot.list" && row.status === "ready"))
        ? applyReplanDraft(draft, replan, checked, runId)
        : { ...retainBetterVersion(draft, checked), results: mergeResults(previous.results, checked, plan, runId) };
      if (signal.aborted || localStorage.getItem(key) !== raw) return true;
      const value = JSON.stringify(next);
      writeBoard(key, value);
      window.dispatchEvent(new StorageEvent("storage", { key, storageArea: localStorage, oldValue: raw, newValue: value }));
      return false;
    },
    async reconcile(chain, signal) {
      for (const [index, board] of chain.boards.entries()) {
        const boardId = board.context.boardId;
        const request = board.context.request as PlanRequest;
        const steps = chain.steps.filter(step => step.episode === request.episodeId);
        const opinions = (chain.reviews ?? []).filter(r => r.episode === request.episodeId && r.second && r.revision);
        if ((!steps.length && !opinions.length) || signal.aborted) continue;
        const key = enginePlanStorageKey(boardId);
        const raw = localStorage.getItem(key);
        const previous = boardId === id ? readLatestDraft() : restore(raw);
        const enrich = (value: Draft) => opinions.reduce((draft, item) =>
          attachOpinion(draft, item.nodeId, item.revision!, item.second!), value);
        if (!steps.length || previous.runHistory?.includes(steps[steps.length - 1].runId)) {
          const updated = enrich(previous);
          if (updated !== previous && !previous.runId && !Object.keys(previous.nodeRuns ?? {}).length) {
            if (boardId === id) setDraft(enrich);
            else if (localStorage.getItem(key) === raw) writeBoard(key, JSON.stringify(updated));
          }
          continue;
        }
        const unchanged = () => JSON.stringify(season.read(boardId)) === JSON.stringify(chain.original[index]);
        if (!unchanged() || previous.runId || Object.keys(previous.nodeRuns ?? {}).length) {
          throw new Error(request.episodeId + " 已改动，未覆盖草稿，请核对任务记录");
        }
        const plan = await previewEnginePlan(request);
        if (plan.hash !== board.confirmedHash) throw new Error("分集计划已变化");
        const edits = (board.context as { edits?: Draft["edits"] }).edits ?? {};
        const next = applyReplanDraft(previous, { plan, request, inheritedEdits: edits }, {}, steps[0].runId);
        const versions = await readJson<Record<string, string>>("/v1/engine-input-versions", {
          method: "POST", headers: { "Content-Type": "application/json" }, signal,
          body: JSON.stringify({ ...workflowInputs(next), boardId }),
        });
        for (const step of steps) {
          if (signal.aborted) return;
          const run = await readRun(step.runId);
          if (!run.result || run.result.planHash !== step.planHash) throw new Error("请核对原任务 " + step.runId);
          const checked = checkedRunResults(run.result, next, versions);
          next.results = mergeResults(next.results, Object.fromEntries(Object.entries(checked)
            .filter(([, row]) => !row.needsUpdate && row.status === "ready")), plan, step.runId);
        }
        if (signal.aborted) return;
        if (!unchanged() || localStorage.getItem(key) !== raw) throw new Error("画布已改动，未覆盖本地版本");
        next.results = enrich(next).results;
        next.runHistory = [...new Set([...steps.map(step => step.runId).reverse(), ...previous.runHistory ?? []])].slice(0, 200);
        if (boardId === id) setDraft(() => next, true);
        else {
          const value = JSON.stringify(next);
          writeBoard(key, value);
          window.dispatchEvent(new StorageEvent("storage", { key, storageArea: localStorage, oldValue: raw, newValue: value }));
        }
      }
    },
    track(board, run) {
      const key = enginePlanStorageKey(run.boardId);
      const raw = localStorage.getItem(key);
      const previous = restore(raw);
      if (!raw || board.context.boardId !== run.boardId || !previous.plan ||
          JSON.stringify(season.read(run.boardId)) !== JSON.stringify(board)) {
        throw new Error("草稿已变，未写入运行记录");
      }
      if (previous.runHistory?.includes(run.runId)) return;
      const tracked = trackRun(previous, run.runId, run.nodeScope);
      if (run.boardId !== id) tracked.seasonRunId = run.runId;
      const value = JSON.stringify(tracked);
      writeBoard(key, value);
      // A native storage event only reaches other windows.
      window.dispatchEvent(new StorageEvent("storage", { key, storageArea: localStorage, oldValue: raw, newValue: value }));
    },
  };
  const inputRequest = plan && draft.request ? JSON.stringify(workflowInputs(draft)) : undefined;
  const versionsQuery = useQuery({
    queryKey: ["engine-input-versions", inputRequest],
    enabled: !!inputRequest && (!!draft.runId || !!Object.keys(draft.nodeRuns ?? {}).length),
    queryFn: ({ signal }) => readJson<Record<string, string>>("/v1/engine-input-versions", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: inputRequest, signal,
    }),
    retry: false, staleTime: 60_000,
  });
  const nodeVersions = versionsQuery.data;
  function versionsFor(current: Draft) {
    return inputRequest === JSON.stringify(workflowInputs(current)) ? nodeVersions : undefined;
  }
  useEffect(() => {
    if (triedHistoryRecovery.current || !plan || draft.runId || Object.keys(draft.nodeRuns ?? {}).length) return;
    const missing = new Map(plan.nodes.filter(node => {
      const result = draft.results[node.id];
      return result?.status !== "ready" || result.type !== node.artifact;
    }).map(node => [node.id, node]));
    const history = draft.runHistory ?? [];
    if (!missing.size || !history.length) return;
    triedHistoryRecovery.current = true;
    let active = true;
    void (async () => {
      const restored: Draft["results"] = {};
      for (const runId of history) {
        const run = await readJson<Run>(`/v1/runs/${encodeURIComponent(runId)}`).catch(() => undefined);
        if (!active) return;
        for (const [id, result] of Object.entries(run?.result?.nodes ?? {})) {
          const node = missing.get(id);
          if (!node || result.status !== "ready" || result.type !== node.artifact) continue;
          const value = result.value as { shotId?: string; shot?: { shotId?: string } } | undefined;
          const shotId = value?.shotId || value?.shot?.shotId;
          if (shotId && node.shotIdentity && node.shotIdentity.id !== shotId) continue;
          restored[id] = updateShotNumber(node, { ...result, runId, needsUpdate: true });
          missing.delete(id);
        }
        if (!missing.size) break;
      }
      if (!Object.keys(restored).length) return;
      setDraft(previous => {
        if (previous.plan?.hash !== plan.hash || previous.runId || Object.keys(previous.nodeRuns ?? {}).length) return previous;
        const available = Object.fromEntries(Object.entries(restored).filter(([id]) => previous.results[id]?.status !== "ready"));
        return Object.keys(available).length ? { ...previous, results: { ...previous.results, ...available } } : previous;
      });
    })();
    return () => { active = false; };
  }, [plan?.hash, draft.runId, draft.nodeRuns]);
  const nodeRunEntries = Object.entries(draft.nodeRuns ?? {});
  const hasNodeRuns = nodeRunEntries.length > 0;
  const needsPlanRefresh = !!plan && plan.version !== catalog.version;
  const runModels = runConfirmOpen ? modelUses(plan, draft.edits, execution, visionModels) : [];
  const runScope = runConfirmOpen && plan ? [...executionInputs(plan, draft.edits, execution).scope] : [];
  const storyboardModelRun = runScope.some(id => id.startsWith("shot.list:") && draft.edits[id]?.model);
  const stagedSceneRun = plan && runScope.some(id => {
    const modelId = draft.edits[id]?.imageService;
    return plan.nodes.some(node => node.id === id && node.artifact === "scene.image") &&
      imageServices.some(model => model.id === modelId && model.sceneReferenceEdits);
  });
  const planning = !!showrunner?.open && scriptPlanning;
  useEffect(() => {
    if (!showrunner?.open || planning) setDirectorPick(undefined);
  }, [showrunner?.open, planning]);
  useEffect(() => {
    if (!directorPick) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDirectorPick(undefined);
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [directorPick]);
  const seriesKey = series?.key ?? "";
  const sourceForBook = draft.request?.script;
  const seasonForBook = series?.season?.id;
  useEffect(() => {
    if (!seriesKey || !sourceForBook?.trim()) return;
    const ctrl = new AbortController();
    const entry = series?.episodes.find(item => item.id === id);
    if (!entry) return;
    const source = storySource(entry,draft.request);
    void storyRequest<{version:number}> (seriesKey, "sync", {sources:[source],style:series?.style}, ctrl.signal)
      .then(result => {
        if (ctrl.signal.aborted) return;
        setStoryRevision(result.version);
        void client.invalidateQueries({queryKey:["engine-input-versions"]});
      }).catch(() => {
        if (!ctrl.signal.aborted) setNodeRunError("作品索引未同步，请在小导的作品圣经中核对本集。");
      });
    return () => ctrl.abort();
  },[seriesKey, id, sourceForBook, seasonForBook, client]);
  const hasSeriesReferences = Object.values(draft.edits).some(edit => edit.seriesAssetId || edit.seriesReferenceIds?.length);
  const seriesCatalog = useQuery({
    queryKey: seriesCharactersKey(seriesKey), enabled: !!seriesKey && (hasSeriesReferences || !!showrunner?.open), retry: false,
    queryFn: () => listSeriesCharacters(seriesKey, true),
  });
  const seriesAssetCatalog = useQuery({
    queryKey: seriesAssetsKey(seriesKey), enabled: !!seriesKey && !!showrunner?.open, retry: false,
    queryFn: () => listSeriesAssets(seriesKey),
  });
  const seriesReferences = useMemo(() => new Map(seriesCatalog.data?.assets.map(asset => [asset.id, asset])), [seriesCatalog.data]);
  const saveVideo = useMutation({
    mutationFn: ({ url, name }: { url: string; name: string }) =>
      updateSeriesAssets({ seriesKey, episode: code, media: url.split("/").at(-1)!, title: name.slice(0, 240) }),
    onSuccess: () => client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) }),
  });
  const saveCharacter = useMutation({
    mutationFn: ({ reference }: { nodeId: string; reference: CharacterReference; continueEditing?: boolean }) =>
      saveSeriesCharacter(seriesKey, { ...reference, episode: code }),
    onSuccess: async ({ asset }, { nodeId, continueEditing }) => {
      await client.invalidateQueries({ queryKey: seriesCharactersKey(seriesKey) });
      await client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
      if (continueEditing) {
        updateEdit(nodeId, current => ({ ...current, seriesAssetId: asset.id, seriesRevision: "" }));
        setSelected(nodeId);
        setNodeTool({ id: nodeId, tool: "prompt" });
      }
    },
  });

  useEffect(() => {
    if (planning) setPicker(undefined);
  }, [planning]);

  useEffect(() => {
    const sync = (event?: StorageEvent) => {
      if (event && (event.storageArea !== localStorage || event.key !== null && event.key !== storageKey)) return;
      const next = readLatestDraft();
      if (next !== latestDraft.current) {
        latestDraft.current = next;
        setDraftState(next);
      }
    };
    window.addEventListener("storage", sync);
    sync();
    return () => window.removeEventListener("storage", sync);
  }, [readLatestDraft, storageKey]);

  const preview = useMutation({
    mutationFn: ({ request }: { request: PlanRequest; select?: string; created?: boolean; receiveFromLink?: boolean;
      promote?: string; switchProduct?: boolean; refresh?: boolean; directorEdits?: Draft["edits"]; duplicatePrevis?: { from: string; to: string[] } }) => {
      const before = readLatestDraft().plan;
      return previewEnginePlan(request).then(next => {
        const current = readLatestDraft();
        if (current.plan?.hash !== before?.hash) throw new Error("画布已更新，请重新操作。");
        // An automatic plan rebuild can change inputs outside the directly edited node.
        if (before && current.nodeRuns && Object.keys(current.nodeRuns).length) {
          const reserved = new Set(Object.entries(current.nodeRuns).flatMap(([id, runId]) => {
            const scope = current.nodeScopes?.[runId];
            return scope ? [...scope.writes, ...scope.reads] : [id];
          }));
          const signature = (plan: Plan) => JSON.stringify([
            plan.nodes.filter(node => reserved.has(node.id)).map(node =>
              JSON.stringify([node.id, node.artifact, node.params, node.source, node.target])).sort(),
            plan.edges.filter(edge => reserved.has(edge.to)).map(edge => JSON.stringify([edge.from, edge.to, edge.label])).sort(),
          ]);
          if (signature(before) !== signature(next)) throw new Error("这次修改会改变运行中的节点或其输入，请等待关联任务完成。");
        }
        return next;
      });
    },
    onSuccess: (result, { request, select, created, receiveFromLink, promote, switchProduct, refresh, directorEdits, duplicatePrevis }) => {
      const pendingReplan = !!result.awaitingStoryboard && !!request.shotLayout?.length;
      const savedRequest = request.shotLayout?.length && !request.shotLayoutBasis && !pendingReplan
        ? { ...request, shotLayoutBasis: result.storyboardBasis } : request;
      setStoryboardNotice(pendingReplan ? "镜头待更新 · 生成新的镜头表后展开" : "");
      setAssetWarning("");
      setForm(savedRequest);
      setDraft(previous => {
        const old = new Map(previous.plan?.nodes.map(node => [node.id, node]));
        const previousPrevis = duplicatePrevis && previous.edits[duplicatePrevis.from];
        const edits: Draft["edits"] = pendingReplan ? { ...previous.edits } : {};
        const productEdits: NonNullable<Draft["productEdits"]> = pendingReplan ? { ...previous.productEdits } : {};
        for (const node of result.nodes) {
          const oldProduct = old.get(node.id)?.artifact;
          const saved = previous.productEdits?.[node.id];
          const incomingEdit = directorEdits?.[node.id];
          const previousWebRefs = previous.edits[node.id]?.webReferenceSources;
          const current = incomingEdit
            ? (previousWebRefs && !("webReferenceSources" in incomingEdit)
              ? { ...incomingEdit, webReferenceSources: previousWebRefs } : incomingEdit)
            : previous.edits[node.id] ?? (duplicatePrevis?.to.includes(node.id) ? previousPrevis : undefined);
          const switched = oldProduct && oldProduct !== node.artifact;
          if (switched) productEdits[node.id] = { ...saved, [oldProduct]: current ?? {} };
          else if (saved) productEdits[node.id] = saved;
          let edit = switched ? saved?.[node.artifact] : current;
          if (switched && !edit && (node.freeCreation || old.get(node.id)?.freeCreation)) {
            edit = transferableInputs(current, node.artifact);
          }
          if (edit && node.source !== undefined) {
            const { model, prompt, reasoningEffort, maxTokens, temperature, ...sourceEdit } = edit;
            if (model || prompt || reasoningEffort || maxTokens !== undefined || temperature !== undefined) {
              productEdits[node.id] = { ...saved, [node.artifact]: { model, prompt, reasoningEffort, maxTokens, temperature } };
            }
            edit = old.get(node.id)?.source !== node.source ? { ...sourceEdit, textRevision: undefined } : sourceEdit;
          } else if (old.get(node.id)?.source !== undefined && saved?.[node.artifact]) {
            edit = { ...saved[node.artifact], ...edit };
          }
          if (edit && receiveFromLink && node.id === select) {
            edit = { ...edit, inputMode: undefined };
            if (node.artifact === "shot.image" && edit.imageService?.startsWith("comfyui:")) {
              const count = imageReferenceCount(node.id, edit, result.edges, new Set(result.edges));
              edit.comfyInput = comfyMode(count, edit.comfyInput);
              if (!edit.comfyInput) edit.comfyStrength = undefined;
            }
          }
          if (edit) edits[node.id] = edit;
        }
        return {
          request: savedRequest, plan: result, edits, productEdits,
          artifactNames: previous.artifactNames,
          pendingEngines: previous.pendingEngines && Object.fromEntries(Object.entries(previous.pendingEngines)
            .filter(([id]) => id !== promote)),
          previsSessions: previous.previsSessions && Object.fromEntries(Object.entries(previous.previsSessions)
            .filter(([id]) => result.nodes.some(node => node.id === id && node.artifact === old.get(id)?.artifact
              && node.scope === old.get(id)?.scope && node.params.shotNumber === old.get(id)?.params.shotNumber))),
          continuityEdits: request.script === previous.request?.script ? previous.continuityEdits : undefined,
          runHistory: previous.runHistory, runId: previous.runId, nodeRuns: previous.nodeRuns,
          nodeScopes: previous.nodeScopes, interruptedRuns: previous.interruptedRuns,
          results: keepResults(previous, result),
        };
      }, !refresh);
      setPicker(undefined);
      setSelected(select ?? null);
      const entry = result.nodes.find(node => node.id === select &&
        (promote || switchProduct || (created && (node.freeCreation || node.artifact === "character.sheet"))));
      setNodeTool(current => entry
        ? { id: entry.id, tool: hasNodeInput(entry, result) ? "prompt" : "parameters" }
        : !created && current?.id === select ? current : undefined);
      setCreatedNodeId(created ? select : undefined);
      setScriptEdit(undefined);
    },
  });

  const refreshPlan = preview.mutate;
  useEffect(() => {
    if (bootstrapped.current || draft.request || !sourceScript?.trim()) return;
    bootstrapped.current = true;
    refreshPlan({ request: { ...form, shotMode: "storyboard" }, refresh: true });
  }, [draft.request, form, refreshPlan, sourceScript]);
  useEffect(() => {
    if (!needsPlanRefresh || draft.runId || hasNodeRuns || !draft.request || preview.isPending) return;
    const refreshKey = JSON.stringify([plan?.hash, catalog.version]);
    if (attemptedCatalogRefresh.current === refreshKey) return;
    attemptedCatalogRefresh.current = refreshKey;
    refreshPlan({ request: draft.request, refresh: true });
  }, [needsPlanRefresh, draft.runId, hasNodeRuns, draft.request, refreshPlan, plan?.hash, catalog.version, preview.isPending]);

  const mutationKey = ["engine-submit", id];
  const submitting = useMutationState({
    filters: { mutationKey, status: "pending" },
    select: mutation => (mutation.state.variables as { scope: Execution }).scope,
  });
  function withRepair(current: Draft, quality?: QualityRepair): Draft {
    if (!quality) return current;
    if (quality.companions) {
      const { companions, ...first } = quality;
      return [first, ...companions].reduce((next, item) => withRepair(next, item), current);
    }
    const { target, prompt, source, boundary } = quality;
    if (boundary && (current.results[boundary.reportId]?.runId !== boundary.runId || current.results[boundary.reportId]?.needsUpdate)) {
      throw new Error("连续性报告已变化，请重新核对返工意见");
    }
    const row = current.results[target];
    if (row?.mediaRevision !== source || row.needsUpdate || current.edits[target]?.mediaRevision) {
      throw new Error("产物已变化，请重新核对返工意见");
    }
    return { ...current, edits: { ...current.edits, [target]: { ...current.edits[target], prompt } } };
  }
  const start = useMutation({
    mutationKey,
    mutationFn: ({ scope, confirmModelUse, repair, timeline, quality }: { quality?: QualityRepair; scope: Execution; confirmModelUse: boolean;
      fromDialog?: boolean; onGenerated?: PrevisGenerated; repair?: ContinuityIssue; timeline?: TimelineEdit }) => post<{ runId: string; nodeScope?: NodeScope }>("/v1/engine-workflow", {
      ...workflowInputs(withRepair(readLatestDraft(), quality), timeline, scope.target, repair), ...scope, storyRevision, recoveryInFlight: undefined, confirmModelUse,
      ...(quality?.companions ? { confirmQualityRepair: true,
        repairBatch: [quality, ...quality.companions].map(({ target, source, boundary }) => ({ target, source, boundary })),
      } : quality ? { repairFrom: quality.source, repairFinding: quality.finding, repairBoundary: quality.boundary, confirmQualityRepair: true } : {}),
      ...(quality?.region ? { repairRegion: quality.region, confirmRegion: true } : {}),
    }),
    onSuccess: ({ runId, nodeScope }, { scope, onGenerated, repair, fromDialog, quality }) => {
      if (quality?.boundary) {
        const { reportId, pairIndex, findingIndex } = quality.boundary;
        const value = draft.results[reportId]?.value as { pairs?: ContinuityPair[] } | undefined;
        const finding = value?.pairs?.[pairIndex]?.visual?.findings[findingIndex];
        if (finding?.shotId && finding.shotNumber) {
          setContinuityFollowup({ report: reportId, shotId: finding.shotId, number: finding.shotNumber, grouped: !!quality.companions });
        }
      }
      if (scope.target && onGenerated) previsCompletion.current = { runId, nodeId: scope.target, onGenerated };
      setStoryboardNotice("");
      setNodeRunError("");
      controls.reset();
      setDraft(previous => {
        if (scope.recoverFrom) {
          const interruptedRuns = { ...previous.interruptedRuns };
          delete interruptedRuns[scope.recoverFrom];
          previous = { ...previous, interruptedRuns };
        }
        if (quality && previous.plan) {
          const currentPlan = previous.plan;
          const items = [quality, ...quality.companions ?? []];
          if (items.every(q => previous.results[q.target]?.mediaRevision === q.source && !previous.results[q.target]?.needsUpdate
              && !previous.edits[q.target]?.mediaRevision && (!q.boundary || (previous.results[q.boundary.reportId]?.runId === q.boundary.runId
              && !previous.results[q.boundary.reportId]?.needsUpdate)))) {
            const changed = new Set(items.flatMap(q => [...affectedNodes(currentPlan, q.target)]));
            previous = { ...withRepair(previous, quality), results: markResults(previous.results, changed) };
          }
        }
        const tracked = trackRun(previous, runId, nodeScope);
        if (!repair?.frameNodeId || !previous.plan) return tracked;
        const affected = affectedNodes(previous.plan, repair.frameNodeId);
        return { ...tracked, continuityEdits: applyContinuityEdit(previous.continuityEdits, repair),
          results: markResults(previous.results, affected) };
      });
      if (fromDialog) {
        setQualityRepair(undefined);
        setPendingRepair(undefined);
        setRunConfirmOpen(false);
      }
    },
    onError: error => setNodeRunError(error.message),
  });

  const upload = useMutation({
    mutationFn: async ({ nodeId, kind, files, asProduct, motion }: {
      nodeId: string; kind?: ReferenceKind; files: File[]; asProduct?: boolean;
      motion?: NonNullable<NodeEdit["motionReference"]>; motionModel?: string;
    }) => {
      const product = products[nodesById.get(nodeId)?.artifact ?? ""];
      const current = draft.edits[nodeId];
      const inputs = files.map(file => {
        const type = kind ?? clipboardReferenceKind(file);
        if (!type) throw new Error("不支持此文件格式。可粘贴 PNG、JPG、WebP、MP4、MOV 或 WAV 文件。");
        if (!product?.references?.includes(type)) throw new Error(`当前节点不支持${referenceSpecs[type].name}。`);
        return { file, type };
      });
      const images = inputs.filter(input => input.type === "referenceImage").length;
      if (!asProduct && product.multipleImages && images + uploadedImages(current).length + (current?.seriesReferenceIds?.length ?? 0) > maxImageReferences)
        throw new Error(`每个节点最多添加 ${maxImageReferences} 张参考图。`);
      if (((asProduct || !product.multipleImages) && images > 1) || inputs.filter(input => input.type === "referenceVideo").length > 1 ||
          inputs.filter(input => input.type === "referenceAudio").length > 1)
        throw new Error("当前节点每次只能添加一份此类型的素材。");
      // Decode high-resolution references one at a time, in the selected order.
      const uploaded = [];
      for (const { file, type } of inputs) {
        const id = type === "referenceImage" ? (await uploadWorkflowFrame(file)).frame
          : type === "referenceVideo" ? (asProduct ? await uploadTimelineMedia(file, "video") : await uploadWorkflowVideo(file, motion)).video
          : (await uploadWorkflowAudio(file)).audio;
        uploaded.push({ type, id });
      }
      return uploaded;
    },
    onSuccess: (assets, { nodeId, asProduct, motion, motionModel }) => updateEdit(nodeId, edit => {
      const multi = products[nodesById.get(nodeId)?.artifact ?? ""]?.multipleImages;
      const images = assets.filter(asset => asset.type === "referenceImage").map(asset => asset.id);
      const video = assets.find(asset => asset.type === "referenceVideo");
      const audio = assets.find(asset => asset.type === "referenceAudio");
      return {
        ...edit,
        ...(images.length ? (asProduct ? {
          referenceImage: multi ? undefined : images[0],
          referenceImages: multi ? [images[0]] : undefined,
          adoptReference: true, imageService: undefined, promptModel: undefined, vision: undefined,
        } : {
          referenceImage: multi ? undefined : images[0],
          referenceImages: multi ? [...uploadedImages(edit), ...images] : undefined,
          sourceText: multi ? shiftLibraryMentions(edit, images.length) : edit.sourceText,
          adoptReference: undefined,
        }) : {}),
        ...(video ? { referenceVideo: video.id, motionReference: motion,
          ...(asProduct ? { adoptReference: true, videoModel: undefined, vision: undefined }
            : motion ? { adoptReference: false, videoInput: "auto" as const, videoModel: motionModel,
              audioPolicy: edit.videoModel === motionModel ? edit.audioPolicy : undefined, mediaRevision: undefined }
            : { adoptReference: undefined }) } : {}),
        ...(audio ? { referenceAudio: audio.id } : {}),
      };
    }),
  });

  const uploadDirectScript = useMutation({
    mutationFn: async ({ nodeId, documentPlan, request, directText, file }: {
      nodeId: string; documentPlan: Plan; request: PlanRequest; directText?: string; file?: File;
    }) => {
      const parsed=file?await readDocument(file):undefined;
      const text=(parsed?.text ?? directText ?? "").trim();
      if (text.length>episodeScriptLimit) throw new Error("单集超过 6 万字，请从系列分集导入。");
      if (parsed && documentNotice(parsed)) setStoryboardNotice(documentNotice(parsed));
      if (!text) throw new Error("剧本文本为空，请输入或上传非空剧本内容。");
      return post<EditedText>("/v1/engine-text-artifact", {
        plan: request, confirmedHash: documentPlan.hash, nodeId, seriesKey: series?.key, boardId: id,
        seasonId: series?.season?.id, fileName: file?.name, directText: text,
      });
    },
    onSuccess: (edited, { nodeId, documentPlan }) => {
      const current = readLatestDraft();
      const previousResult = current.results[nodeId];
      const artifact = current.plan?.nodes.find(entry => entry.id === nodeId)?.artifact
        ?? nodesById.get(nodeId)?.artifact ?? "script.final";
      saveText(nodeId, previousResult ?? { status: "ready", type: artifact }, documentPlan, edited);
      if (edited.replan) {
        const nextCount = edited.replan.plan.nodes.filter(node => node.source === undefined && node.id !== nodeId).length;
        const expanded = edited.replan.plan.nodes.some(item => item.artifact === "shot.list");
        const text = `已按上传剧本同步画布（${edited.replan.plan.characters.length} 位角色、${edited.replan.plan.sceneCount} 场）`
          + (expanded && edited.replan.plan.sceneCount > 1 ? "。分镜按场分批，可能产生多次文本调用" : "");
        setStoryboardNotice(`${text}。可继续运行后续节点。`);
        if (nextCount > 0) setReplanNotice({ id: crypto.randomUUID(), planHash: edited.replan.plan.hash, text, nextCount });
      }
    },
  });

  // Another tab can commit the run result before this tab opens the Blender project.
  const observedRunId = previsCompletion.current?.runId ?? draft.runId;
  const run = useQuery({
    queryKey: ["engine-run", observedRunId], enabled: !!observedRunId,
    queryFn: () => readRun(observedRunId!),
    refetchInterval: query => runNotFound(query.state.error) || !isActive(query.state.data?.state)
      ? false : query.state.error ? 4_000 : 900,
    retry: false,
  });
  const individualRuns = useQueries({ queries: nodeRunEntries.map(([, id]) => ({
    queryKey: ["engine-run", id],
    queryFn: () => readRun(id),
    refetchInterval: (query: { state: { data?: Run; error: Error | null } }) =>
      runNotFound(query.state.error) || !isActive(query.state.data?.state) ? false as const : query.state.error ? 4_000 : 700,
    retry: 2,
  })), combine: results => results.map(({ data, error }, index) => ({
    nodeId: nodeRunEntries[index][0], runId: nodeRunEntries[index][1], data, error,
  })) });
  useEffect(() => {
    const terminal = individualRuns.filter(({ data, error }) => runNotFound(error) || data && !isActive(data.state));
    // Reconcile the plan after other node results have been recorded against its original version.
    const finished = terminal.length === individualRuns.length
      ? terminal.sort((a, b) => Number(!!a.data?.result?.replan) - Number(!!b.data?.result?.replan))
      : terminal.filter(({ data }) => !data?.result?.replan);
    if (!finished.length || inputRequest && versionsQuery.isPending) return;
    const failure = finished.map(({ error, data }) => error?.message || data?.error).find(Boolean);
    const warning = finished.map(({ data }) => data?.result?.assetWarning).find(Boolean);
    if (failure) setNodeRunError(failure);
    if (warning) setAssetWarning(warning);
    if (seriesKey) void client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
    void client.invalidateQueries({ queryKey: ["model-quality"] });
    void client.invalidateQueries({ queryKey: ["media-history"] });
    let appliedReplan: { replan: NonNullable<Run["result"]>["replan"]; results: Draft["results"] } | undefined;
    setDraft(previous => {
      const nodeRuns = { ...previous.nodeRuns };
      const nodeScopes = { ...previous.nodeScopes };
      let results = previous.results;
      let changed = false;
      const interruptedRuns = { ...previous.interruptedRuns };
      for (const { nodeId, runId, data } of finished) {
        if (nodeRuns[nodeId] !== runId) continue;
        delete nodeRuns[nodeId];
        const scope = nodeScopes[runId];
        delete nodeScopes[runId];
        if (data?.state === "interrupted" && data.recovery) interruptedRuns[runId] = data.recovery;
        const result = data?.result;
        if (result && previous.plan) {
          const owned = new Set(scope?.writes ?? [nodeId]);
          const nodes = Object.fromEntries(Object.entries(result.nodes).filter(([key]) => owned.has(key)));
          const checked = checkedRunResults({ ...result, nodes }, { ...previous, results }, versionsFor(previous));
          if (result.replan && result.planHash === previous.plan.hash && (result.replan.reason === "assets"
            || checked[nodeId]?.status === "ready" && !checked[nodeId].needsUpdate)) {
            const nextState = applyReplanDraft(
              { ...previous, results, nodeRuns, interruptedRuns },
              result.replan,
              checked,
              runId,
              { clearNodeId: nodeId },
            );
            appliedReplan = { replan: result.replan, results: nextState.results };
            previous = nextState;
            results = nextState.results;
            changed = true;
            continue;
          }
          previous = retainBetterVersion(previous, checked);
          results = mergeResults(results, checked, previous.plan!, runId);
        }
        changed = true;
      }
      return changed ? { ...previous, results,
        nodeRuns, nodeScopes, interruptedRuns } : previous;
    }, finished.some(({ data }) => !!data?.result?.replan));
    if (appliedReplan?.replan) notifyReplan(appliedReplan.replan, appliedReplan.results);
  }, [individualRuns, client, seriesKey, inputRequest, nodeVersions, versionsQuery.isPending]);
  const controls = useMutation({
    mutationFn: ({ runId, action }: { runId: string; action: "pause" | "resume" }) =>
      post<{ state: string }>("/v1/engine-workflow/" + encodeURIComponent(runId) + "/" + action, {}),
    onMutate: ({ runId }) => client.cancelQueries({ queryKey: ["engine-run", runId] }),
    onSuccess: ({ state }, { runId }) => {
      client.setQueryData<Run>(["engine-run", runId], data => data && ({
        ...data, pauseRequested: state === "paused", paused: state === "paused" && data.paused === true,
      }));
    },
    onSettled: (_, __, { runId }) => { void client.invalidateQueries({ queryKey: ["engine-run", runId] }); },
  });
  useEffect(() => {
    if (!observedRunId || !runNotFound(run.error)) return;
    if (previsCompletion.current?.runId === observedRunId) previsCompletion.current = undefined;
    setNodeRunError("服务端找不到这项运行，请查看后端任务记录后再试。");
    setDraft(previous => previous.runId === observedRunId ? { ...previous, runId: undefined } : previous);
  }, [observedRunId, run.error]);
  function isActive(state?: string) { return !state || state === "pending" || state === "running"; }
  const currentRun = observedRunId === draft.runId ? run.data : undefined;
  const exclusiveRunning = !!draft.runId && isActive(currentRun?.state);
  const running = submitting.length > 0 || exclusiveRunning || hasNodeRuns;
  const showLiveLayouts = !!previs;
  const streamRunId = exclusiveRunning ? draft.runId : showLiveLayouts
    ? previsCompletion.current?.runId ?? (previs?.nodeId ? draft.nodeRuns?.[previs.nodeId] : undefined) : undefined;
  const runningNodeIds = useMemo(() => new Set([
    ...(!exclusiveRunning || currentRun?.paused ? [] : activeExecution?.runId === draft.runId && activeExecution
      ? activeExecution.nodeIds : currentRun?.activeNodeIds ?? (currentRun?.activeNodeId ? [currentRun.activeNodeId] : [])),
    ...individualRuns.flatMap(({ data }) => data && !data.paused && isActive(data.state)
      ? data.activeNodeIds ?? (data.activeNodeId ? [data.activeNodeId] : []) : []),
  ]), [exclusiveRunning, activeExecution, draft.runId, currentRun, individualRuns]);
  useEffect(() => {
    const runId = streamRunId;
    if (!runId) return;
    const stream = new EventSource(`/v1/runs/${encodeURIComponent(runId)}/events`);
    stream.onmessage = event => {
      try {
        const payload = JSON.parse(event.data) as { state?: string; nodeId?: string; nodeStatus?: string; activeNodeIds?: string[]; previs?: PrevisEvent };
        if (payload.state && !isActive(payload.state)) {
          setActiveExecution({ runId, nodeIds: [] });
          stream.close();
          void client.invalidateQueries({ queryKey: ["engine-run", runId] });
        } else if (payload.activeNodeIds) {
          setActiveExecution({ runId, nodeIds: payload.activeNodeIds });
        } else if (payload.nodeId && payload.nodeStatus) {
          const { nodeId, nodeStatus } = payload;
          setActiveExecution(previous => {
            const others = previous?.runId === runId ? previous.nodeIds.filter(id => id !== nodeId) : [];
            return { runId, nodeIds: nodeStatus === "running" ? [...others, nodeId] : others };
          });
        }
        const shot = payload.previs;
        if (!showLiveLayouts || !shot?.layout?.shotId) return;
        setPrevisEvents(previous => {
          const nodes = previous?.runId === runId ? previous.nodes : {};
          const existing = nodes[shot.nodeId];
          if (existing && shot.index <= existing.completed) return previous;
          return { runId, nodes: { ...nodes, [shot.nodeId]: { completed: shot.index, total: shot.total,
            layouts: [...(existing?.layouts ?? []), shot.layout] } } };
        });
      } catch { /* The run query still retrieves the final layouts. */ }
    };
    return () => stream.close();
  }, [client, streamRunId, showLiveLayouts]);
  useEffect(() => {
    if (!running && !preview.isPending) setShowCreationBlock(false);
  }, [running, preview.isPending]);
  const activeIndividualRuns = individualRuns.filter(item => isActive(item.data?.state));
  const selectedRun = activeIndividualRuns.find(item => item.nodeId === selected ||
    selected && draft.nodeScopes?.[item.runId]?.writes.includes(selected)) ?? activeIndividualRuns[0];
  const controlRunId = exclusiveRunning ? draft.runId : selectedRun?.runId;
  const controlData = exclusiveRunning ? currentRun : selectedRun?.data;
  const pausedAtBoundary = controlData?.paused === true;
  const pauseRequested = controlData?.pauseRequested === true && !pausedAtBoundary;
  const paused = pausedAtBoundary || pauseRequested;
  const runTitle = exclusiveRunning ? "运行计划" : plan?.nodes.find(node => node.id === selectedRun?.nodeId)?.title ?? "节点任务";
  useEffect(() => {
    const data = run.data;
    if (!data || isActive(data.state) || !observedRunId || inputRequest && versionsQuery.isPending) return;
    if (seriesKey) void client.invalidateQueries({ queryKey: seriesAssetsKey(seriesKey) });
    void client.invalidateQueries({ queryKey: ["model-quality"] });
    void client.invalidateQueries({ queryKey: ["media-history"] });
    const result = data.result;
    if (result?.assetWarning) setAssetWarning(result.assetWarning);
    const checked = result && checkedRunResults(result, draft, nodeVersions);
    const completion = previsCompletion.current;
    if (completion && completion.runId === observedRunId) {
      previsCompletion.current = undefined;
      if (data.state === "succeeded" && checked?.[completion.nodeId]?.status === "ready" && !checked[completion.nodeId].needsUpdate) {
        completion.onGenerated(previsLayouts(checked[completion.nodeId]));
      }
    }
    if (observedRunId !== draft.runId) return;
    if (data.error) setNodeRunError(data.error);
    const currentStoryboard = (results: Draft["results"] | undefined) =>
      Object.values(results ?? {}).some(entry => entry.type === "shot.list" && entry.status === "ready" && !entry.needsUpdate);
    const replan = result?.planHash === plan?.hash && (result?.replan?.reason === "assets" || currentStoryboard(checked))
      ? result?.replan : undefined;
    let replannedResults: Draft["results"] | undefined;
    setDraft(previous => {
      if (previous.runId !== draft.runId) return previous;
      if (data.state === "interrupted" && data.recovery) {
        previous = { ...previous, interruptedRuns: { ...previous.interruptedRuns, [observedRunId]: data.recovery } };
      }
      if (!result || !previous.plan) return { ...previous, runId: undefined };
      const incoming = checkedRunResults(result, previous, versionsFor(previous));
      if (!replan || previous.plan.hash !== result.planHash || (!replan.reason && !currentStoryboard(incoming))) {
        return { ...retainBetterVersion(previous, incoming), runId: undefined,
          results: mergeResults(previous.results, incoming, previous.plan, observedRunId) };
      }
      const nextState = applyReplanDraft(previous, replan, incoming, observedRunId, { clearRunId: true });
      replannedResults = nextState.results;
      return nextState;
    }, !!replan);
    if (replan && replannedResults) notifyReplan(replan, replannedResults);
  }, [run.data, observedRunId, draft.runId, plan?.hash, client, seriesKey, inputRequest, nodeVersions, versionsQuery.isPending]);

  function notifyReplan(
    replan: NonNullable<NonNullable<Run["result"]>["replan"]>,
    nextResults: Draft["results"],
  ) {
    const remaining = replan.plan.nodes.filter(entry =>
      entry.source === undefined && nextResults[entry.id]?.status !== "ready" && !nextResults[entry.id]?.needsUpdate
    ).length;
    const text = replan.reason === "assets"
      ? `已按定稿与角色设定同步画布 · ${replan.plan.characters.length} 位角色、${replan.plan.sceneCount} 场`
      : `镜头表已更新 · ${replan.plan.shotCount} 镜${replan.request.products?.includes("prop.image") && !replan.plan.nodes.some(node => node.prop) ? "（镜头表里没有已登记的道具）" : ""}`;
    setStoryboardNotice(`${text}。${remaining > 0 ? "可继续运行后续节点。" : ""}`);
    if (remaining > 0) {
      setReplanNotice({ id: crypto.randomUUID(), planHash: replan.plan.hash, text, nextCount: remaining });
    }
  }

  const liveResults = currentRun?.result && draft.runId && !versionsQuery.isPending
    ? checkedRunResults(currentRun.result, draft, nodeVersions) : undefined;
  const nodesById = useMemo(() => new Map(plan?.nodes.map(node => [node.id, node])), [plan]);
  useEffect(() => {
    if (!visible || !plan) return;
    return onTaskIntent(seriesKey, code, ({ nodeId, versions, recovery }) => {
      if (recovery) {
        if (recovery.planHash !== plan.hash || needsPlanRefresh) {
          setNodeRunError("原计划已变更，请核对当前画布后再运行");
          return;
        }
        setQualityRepair(undefined);
        setPrevisConfirmation(undefined);
        setPendingRepair(undefined);
        start.reset();
        setExecution({ ...recovery.scope, recoverFrom: recovery.runId, recoveryInFlight: recovery.inFlight });
        setRunConfirmOpen(true);
      }
      if (!nodeId) return;
      const node = nodesById.get(nodeId);
      if (!node) {
        setNodeRunError("当前画布已变更，找不到原任务的节点");
        return;
      }
      setSelected(nodeId);
      setDirectorFocus({ id: nodeId });
      if (versions && mediaProducts.has(node.artifact)) setVersionsTarget(nodeId);
    });
  }, [visible, plan, seriesKey, code, nodesById]);
  const collectedWorkspace = useRef("");
  useEffect(() => {
    const root = series?.workspaceRoot;
    if (!root || !plan || !draft.results) return;
    const entries = Object.entries(draft.results).flatMap(([nodeId, row]) => {
      if (!row || row.status !== "ready" || row.value == null) return [];
      const node = nodesById.get(nodeId);
      const type = node?.artifact ?? row.type;
      if (!type) return [];
      return [{ type, title: node?.title ?? type, value: row.value }];
    });
    if (!entries.length) return;
    const destination = series.workspaceLayout === "work"
      ? { root, workId: series.key, ...episodeFolder({ id, code, seasonId: series.season?.id }) }
      : { root, season: series.title, episode: code };
    const signature = JSON.stringify([destination, entries]);
    if (signature === collectedWorkspace.current) return;
    collectedWorkspace.current = signature;
    void collectWorkspace({ ...destination, entries }).catch(error => {
      if (collectedWorkspace.current !== signature) return;
      collectedWorkspace.current = "";
      setAssetWarning("工作区归档失败 · " + (error instanceof Error ? error.message : "请检查文件夹权限"));
    });
  }, [id, code, draft.results, nodesById, plan, series?.key, series?.season?.id, series?.title, series?.workspaceRoot, series?.workspaceLayout]);
  // 2026-12-06：创作类节点与动态展开节点默认绑可用文本/已配置云端出图模型，避免没选模型时走本地模板/未配置通道；
  // 每个节点只在初次进入画布时播种一次，用户显式改选后不覆盖。
  useEffect(() => {
    if (!plan) return;
    const preferredText = textModels.some(model => model.id === "deepseek-flash") ? "deepseek-flash" : textModels[0]?.id;
    setDraft(previous => {
      if (!previous.plan) return previous;
      let changed = false;
      const edits = { ...previous.edits };
      for (const node of previous.plan.nodes) {
        if (seededModels.current.has(node.id)) continue;
        const spec = products[node.artifact];
        const controls = spec?.controls ?? [];
        const current = edits[node.id];
        let patch: Partial<NodeEdit> | undefined;
        if (controls.includes("model") && preferredText && !(current && "model" in current)) {
          patch = { ...patch, model: preferredText };
        }
        if (controls.includes("imageService") && node.artifact !== "shot.video" && !(current && "imageService" in current)) {
          const compatible = imageServices.filter(model => !model.roles || model.roles.includes(spec?.provider));
          const preferredImage = compatible.find(model => model.configured === true && !model.id.startsWith("comfyui:"));
          if (preferredImage) patch = { ...patch, imageService: preferredImage.id };
        }
        seededModels.current.add(node.id);
        if (patch) {
          edits[node.id] = { ...(current ?? {}), ...patch };
          changed = true;
        }
      }
      return changed ? { ...previous, edits } : previous;
    });
  }, [plan, textModels, imageServices]);
  const activeEdges = useMemo(() => activeConnections(plan?.edges ?? [], draft.edits, nodesById, registryVideoPrefix),
    [plan, draft.edits, nodesById]);
  const locks = nodeRunLocks(
    [...activeEdges],
    new Set(plan?.nodes.filter(node => node.source !== undefined).map(node => node.id)),
    draft.nodeRuns ?? {}, draft.nodeScopes ?? {}, submitting);
  const runBlocked = (scope: Execution) => needsPlanRefresh || preview.isPending || exclusiveRunning || locks.blocked(scope);
  const seriesPickerProduct = seriesPickerNode ? nodesById.get(seriesPickerNode)?.artifact : undefined;
  const layoutNodes = plan?.nodes.filter(entry => entry.artifact === "previs.layouts") ?? [];
  const layoutNode = (previs || external?.tool === "blender") ? (layoutNodes.find(entry => entry.id === (previs?.nodeId ?? external?.node))
    ?? layoutNodes.find(entry => entry.id === selectedPrevisNode(selectionKey)) ?? layoutNodes[0]) : undefined;
  const activePrevisId = previs ? layoutNode?.id : selected && nodesById.get(selected)?.artifact === "previs.layouts" ? selected : undefined;
  useEffect(() => {
    if (!activePrevisId) return;
    try { sessionStorage.setItem(selectionKey, activePrevisId); } catch { /* Selection is optional. */ }
  }, [activePrevisId, selectionKey]);
  const board = useMemo<Board>(() => ({
    id: "engine:" + id + ":" + (draft.request?.manual || !plan ? "manual" : "auto"), title, code,
    items: [...(plan?.nodes ?? []).map<Board["items"][number]>(node => {
      const saved = displayResult(draft.results[node.id], liveResults?.[node.id], node.artifact);
      const result = saved?.status === "ready" && !saved.needsUpdate
        ? saved : adoptedUpload(node.artifact, draft.edits[node.id]) ?? saved;
      const asset = seriesReferences.get(draft.edits[node.id]?.seriesAssetId ?? "");
      const artifactName = draft.artifactNames?.[node.id]?.[node.artifact];
      const nodeTitle = artifactName || (asset ? `角色参考图-${asset.sheet.name}` : node.title);
      const image = workflowImage(result) || asset?.image, clip = workflowClip(result);
      const artifactView = !image && !clip && node.artifact !== "previs.layouts" ? workflowArtifact(result) : undefined;
      const artifactRow = artifactView?.rows.find(row => row.detail) ?? artifactView?.rows[0];
      const metric = artifactView?.metrics.slice(0, 2).map(({ value, label }) =>
        label === "结论" ? String(value) : `${value} ${label}`).join(" · ");
      const detail = artifactRow?.detail ? `${artifactRow.title}\n${artifactRow.detail}` : artifactRow?.title || artifactView?.note;
      const session = node.artifact === "previs.layouts" ? draft.previsSessions?.[node.id] : undefined;
      const media = session?.basis === JSON.stringify(previsLayouts(result)) ? previsRenderedMedia(session) : undefined;
      const free = node.freeCreation && freeTypes.find(type => type.artifact === node.artifact);
      const ports = free ? { required: [], optional: free.inputs }
        : node.source === undefined ? workflowPorts(products[node.artifact]?.provider, node.artifact) : undefined;
      const engineTitle = draft.edits[node.id]?.imageService?.startsWith("comfyui:")
        ? "ComfyUI" : engines[node.engine].title + "引擎";
      const roleTitle = free ? "自由创作" : node.source === undefined ? roleTitles.get(products[node.artifact]?.provider) : undefined;
      return {
        id: node.id, title: nodeTitle, label: roleTitle ?? engineTitle, engineTitle,
        engineId: node.engine,
        artifactType: node.artifact, artifactName, requiredInputs: ports?.required, optionalInputs: ports?.optional,
        versionBadge: result?.needsUpdate ? "待更新" : undefined,
        position: engineNodePosition(node, draft.request?.manual), kind: engineKind(node.engine),
        status: node.source !== undefined || result?.status === "ready" ? "ready" : result && result.status !== "awaiting_confirmation" ? "failed" : "waiting",
        document: node.source, workflowAudio: workflowAudio(result),
        workflowPreview: result?.status === "awaiting_confirmation" ? "待确认"
          : node.artifact === "previs.layouts" && result?.status === "ready" && !media ? "待渲染" : undefined,
        media: media ? { video: media.video, image: media.image, alt: nodeTitle }
          : clip ? { video: clip.video, image, alt: nodeTitle } : image ? { image, alt: nodeTitle } : undefined,
        workflowCard: { metric, issue: result?.lastAttempt || result?.error, detail: detail || (asset && draft.edits[node.id]?.seriesRevision !== undefined
          ? (result?.status === "ready" ? "改图已就绪" : `改图参考 · ${asset.label}`)
          : asset?.label ?? (result?.cacheHit ? "已复用" : undefined)) },
      };
    }), ...Object.entries(draft.pendingEngines ?? {}).flatMap(([id, slot]) => {
      const engine = engines[slot.engine];
      return engine ? [{ id, title: "待选产物", label: engine.title + "引擎", engineTitle: engine.title + "引擎",
        engineId: slot.engine, kind: engineKind(slot.engine), position: slot.position, status: "waiting" as const }] : [];
    })],
    edges: plan?.edges.map(edge => ({ ...edge, inactive: !activeEdges.has(edge),
      label: nodesById.get(edge.from)?.freeCreation ? nodesById.get(edge.from)?.title : edge.label && productTitles[edge.label] })) ?? [],
  }), [id, title, code, plan, activeEdges, draft.request?.manual, draft.edits, draft.artifactNames, draft.results, draft.previsSessions, draft.pendingEngines, liveResults, seriesReferences, nodesById]);
  const directorNodes = useMemo(() => board.items.flatMap(item => {
    const node = nodesById.get(item.id);
    return node ? [{ ...node, title: item.title }] : [];
  }), [board.items, nodesById]);
  const documentItem = documentId ? board.items.find(item => item.id === documentId) : undefined;
  const documentResult = documentItem && displayResult(draft.results[documentItem.id], liveResults?.[documentItem.id], documentItem.artifactType);
  const node = selected ? nodesById.get(selected) : undefined;
  const pendingEngine = selected ? draft.pendingEngines?.[selected] : undefined;
  const nodeToDelete = board.items.find(entry => entry.id === deleteTarget);
  const item = board.items.find(entry => entry.id === selected);
  const result = selected ? displayResult(draft.results[selected], liveResults?.[selected], node?.artifact) : undefined;
  const failed = board.items.find(entry => entry.status === "failed");
  const edit: NodeEdit = (selected ? draft.edits[selected] : undefined) ?? {};
  const { editableScript, modelFields, fixedModel, canPrompt, parameters } = editorFields(node, edit);
  const pairedImageSize = parameters.includes("width") && parameters.includes("height");
  const structureBusy = exclusiveRunning || submitting.length > 0 || preview.isPending;
  const planBusy = structureBusy || hasNodeRuns;
  const structureLocked = (id?: string | null) => structureBusy || !!id && locks.reserved(id);
  const isNodeBusy = (nodeId?: string) => Boolean(nodeId && (runningNodeIds.has(nodeId) || locks.writes.has(nodeId)))
    || (upload.isPending && upload.variables?.nodeId === nodeId)
    || (saveCharacter.isPending && saveCharacter.variables?.nodeId === nodeId)
    || (uploadDirectScript.isPending && uploadDirectScript.variables?.nodeId === nodeId);
  const selectedBusy = isNodeBusy(node?.id);
  const editingOpen = !!editing && editor.ready;
  const editingNode = editing?.nodeId ? nodesById.get(editing.nodeId) : node;
  const routeMaster = editingOpen ? (editingNode?.artifact === "episode.master" ? editingNode
    : plan?.nodes.find(entry => entry.artifact === "episode.master")) : undefined;
  const composeTarget = routeMaster?.id;
  useEffect(() => {
    if (!editingOpen || routeMaster || structureBusy || preview.error || creatingTimeline.current) return;
    creatingTimeline.current = true;
    const request = draft.request ?? { ...form, script: "", manual: true };
    const id = crypto.randomUUID();
    const x = Math.max(-230, ...(plan?.nodes.map(entry => entry.position.x) ?? [])) + 310;
    preview.mutate({ request: { ...request, additions: [...(request.additions ?? []), { id, artifact: "episode.master", position: { x, y: 90 } }] },
      select: `episode.master:manual-${id}`, created: true }, { onSettled: () => { creatingTimeline.current = false; } });
  }, [editingOpen, routeMaster, structureBusy, preview.error, preview.mutate, draft.request, form, plan]);

  function timelineSources(composeTarget: string): TimelineSource[] {
    const edges = composeTarget ? plan?.edges ?? [] : [...(plan?.nodes ?? [])]
      .sort((a, b) => (a.params.shotNumber ?? 0) - (b.params.shotNumber ?? 0))
      .map(n => ({ from: n.id, to: "", label: n.artifact }));
    const config = draft.edits[composeTarget] ?? {};
    const sources = config.inputMode === "manual" ? [] : edges.flatMap<TimelineSource>(edge => {
      if (edge.to !== composeTarget || !["shot.video", "shot.voice", "shot.music"].includes(edge.label ?? "")) return [];
      const output = liveResults?.[edge.from] ?? draft.results[edge.from];
      const label = nodesById.get(edge.from)?.title || productTitles[edge.label ?? ""] || "上游素材";
      if (output?.status !== "ready" || output.needsUpdate || output.lastAttempt) return [];
      const clip = workflowClip(output);
      if (clip?.video) return [{ source: clip.video, kind: "video", label, seconds: clip.seconds,
        soundPlan: clip.soundPlan, cutOnAction: clip.cutOnAction,
        shotId: clip.shotId, shotNumber: clip.shotNumber, sceneId: clip.sceneId }];
      const audio = workflowAudio(output);
      const ranges = (output.value as { lineRanges?: import("./voicePlacement").VoiceRange[] } | undefined)?.lineRanges;
      return audio ? [{ source: audio, kind: "audio", label, track: edge.label === "shot.voice" ? "voice" : "music",
        lineRanges: ranges, seconds: ranges?.at(-1)?.end ?? (output.value as { seconds?: number } | undefined)?.seconds }] : [];
    });
    if (config.referenceVideo) sources.push({ source: `/v1/workflow-media/${config.referenceVideo}`, kind: "video", label: "节点上传视频", uploaded: true });
    if (config.referenceAudio) sources.push({ source: `/v1/workflow-media/${config.referenceAudio}`, kind: "audio", label: "节点上传音频" });
    return sources;
  }

  function renderTimeline() {
    if (!editing) return null;
    if (!composeTarget) return <section className="timeline-workspace">
      <TimelineHeader heading={canvasHeading} />
      <div className="timeline-page-message">
        {preview.error ? <><p role="alert">{preview.error.message}</p>
          <Button type="button" variant="ghost" onClick={() => preview.reset()}>重试</Button></>
          : <p role="status">正在准备当前集的剪辑时间线…</p>}
      </div>
    </section>;
    const config = draft.edits[composeTarget] ?? {};
    const sources = timelineSources(composeTarget);
    const result = liveResults?.[composeTarget] ?? draft.results[composeTarget];
    return <TimelineEditor key={composeTarget} heading={canvasHeading} value={config.timelineEdit} sources={sources} series={series}
      editorContext={{ scope: JSON.stringify([series?.key, id, composeTarget]), workflow: workflowInputs(draft) }}
      busy={runBlocked({ target: composeTarget, reuseInputs: true })} exported={workflowClip(result)?.video} error={storageError || start.error?.message || result?.error}
      onClose={editing.onClose}
      onChange={timelineEdit => updateEdit(composeTarget, edit => ({ ...edit, timelineEdit }))}
      onExport={(timelineEdit, delivery) => {
        updateEdit(composeTarget, current => ({ ...current, timelineEdit }));
        start.mutate({ scope: { target: composeTarget, force: true, reuseInputs: true,
          directorRequireReview: delivery || undefined },
          confirmModelUse: false, timeline: timelineEdit });
      }} />;
  }

  const upstream = picker?.from ? nodesById.get(picker.from) : undefined;
  const maxShot = plan?.shotMode ? plan.shotCount : 200;
  const linkedShotListId = node?.artifact === "previs.layouts" && node.scope !== "shot" && edit.inputMode !== "manual"
    ? plan?.edges.find(edge => edge.to === node.id && edge.label === "shot.list")?.from : undefined;
  const splitShots = linkedShotListId ? (draft.results[linkedShotListId]?.value as { shots?: { shotId: string }[] } | undefined)?.shots : undefined;
  function productOptions(engine: string, origin?: EngineNode, replacing?: string) {
    return Object.entries(engines[engine]?.products ?? {})
      .filter(([id]) => id !== "previs.layouts" || blenderPlugin.data?.enabled)
      .filter(([id]) => id !== "episode.master" || editor.ready)
      .filter(([id]) => !origin || accepts(origin.artifact, id, origin.source !== undefined))
      .map(([id, product]) => ({ id, title: product.title, scope: product.scope, unavailable:
        (id === "script.final" || id === "shot.list") && plan?.nodes.some(n => n.id !== replacing && n.artifact === id)
          ? "本集已存在" : product.scope === "shot" && !maxShot ? "先生成镜头表" : undefined }));
  }
  const pickerOptions: EngineOption[] = !picker || (picker.from && !upstream) ? [] :
    Object.entries(engines).flatMap(([id, entry]) => {
      const options = productOptions(id, upstream);
      return options.length ? [{ id, title: entry.title, products: options }] : [];
    });
  const draftOrigin = pendingEngine?.from ? nodesById.get(pendingEngine.from) : undefined;
  const currentEngine = pendingEngine?.engine ?? node?.engine;
  const availableProducts = currentEngine ? productOptions(currentEngine, draftOrigin, selected ?? undefined) : [];
  const freeType = node?.id.includes(":manual-") && freeTypes.find(type => type.id === currentEngine);
  const currentUse = node?.freeCreation ? "free" : node?.artifact;
  const protectOriginal = !!node && (!!draft.results[node.id]?.value || !!draft.edits[node.id]?.textRevision ||
    !!draft.edits[node.id]?.mediaRevision || plan?.edges.some(edge => [edge.from, edge.to].includes(node.id)));
  const uses = [
    ...(freeType ? [{ id: "free", title: "自由创作" }] : []), ...availableProducts,
  ].map(option => protectOriginal && option.id !== currentUse && (node?.freeCreation || option.id === "free")
    ? { ...option, title: "另建 · " + option.title } : option);

  function openAdd(position: Position, anchor: Position, from?: string) {
    if (structureBusy) {
      setShowCreationBlock(true);
      return;
    }
    preview.reset();
    setPicker({ position, anchor, from });
  }

  function suggestShot(artifact: string) {
    const used = new Set((plan?.nodes ?? []).flatMap(node => {
      const number = node.params.shotNumber;
      return node.artifact === artifact && number !== undefined ? [number] : [];
    }));
    const next = Math.max(0, ...used) + 1;
    if (next <= maxShot) return next;
    for (let number = 1; number <= maxShot; number++) if (!used.has(number)) return number;
    return 1;
  }

  function createPendingEngine(engine: string, origin: { position: Position; from?: string }) {
    const id = "engine-draft:" + crypto.randomUUID();
    setDraft(previous => ({ ...previous, pendingEngines: { ...previous.pendingEngines, [id]: { engine, ...origin } } }), true);
    setPicker(undefined);
    setCanvasPicker(undefined);
    setScriptEdit(undefined);
    setSelected(id);
    setNodeTool({ id, tool: "prompt" });
    setCreatedNodeId(id);
  }

  function updatePendingEngine(id: string, update: Partial<PendingEngine>) {
    setDraft(previous => {
      const engine = previous.pendingEngines?.[id];
      return engine ? { ...previous, pendingEngines: { ...previous.pendingEngines, [id]: { ...engine, ...update } } } : previous;
    });
  }

  function dropOnCanvas(media: DragMedia, position: Position, target?: string) {
    const data = dropMedia(media, series?.key);
    setAssetWarning("");
    if (!data) return setAssetWarning("请从当前系列的资产库拖入素材。");
    if (!target) {
      if (structureBusy) return setAssetWarning("正在更新画布，请稍后再拖入。");
      const shot = products[data.artifact]?.scope === "shot" ? suggestShot(data.artifact) : undefined;
      createNode(data.artifact, position, shot, undefined, undefined, data.edit);
      return;
    }
    const entry = nodesById.get(target);
    if (!entry || entry.source !== undefined || !products[entry.artifact]?.references?.includes(data.field))
      return setAssetWarning("该节点不支持这种素材，请拖到兼容节点或空白处。");
    if (isNodeBusy(target)) return setAssetWarning("该节点正在运行，请稍后再添加。");
    const current = draft.edits[target];
    if (current?.seriesAssetId || (data.field === "referenceImage" ? !products[entry.artifact].multipleImages &&
        uploadedImages(current).length > 0 : current?.[data.field]))
      return setAssetWarning("已保留原素材，请先移除它再替换。");
    if (data.field === "referenceImage") {
      const error = attachImage(target, media.url!);
      if (error) return setAssetWarning(error);
    } else {
      updateEdit(target, edit => ({ ...edit, [data.field]: data.name,
        ...(entry.artifact === "shot.video" ? { videoInput: "auto" as const, adoptReference: undefined } : {}) }));
    }
    setSelected(target);
    setNodeTool({ id: target, tool: "prompt" });
  }

  function createNode(artifact: string, position: Position, shot?: number, from?: string, promote?: string, initial?: NodeEdit, freeCreation?: true) {
    if (structureBusy) return;
    const uid = promote?.slice("engine-draft:".length) ?? crypto.randomUUID();
    const request = draft.request ?? { ...form, script: "", manual: true };
    const target = artifact + ":manual-" + uid;
    const source = from ? nodesById.get(from) : undefined;
    const differentShot = shot !== undefined && source?.scope === "shot" && source.params.shotNumber !== shot;
    preview.mutate({
      request: { ...request, shotCount: request.shotMode ? undefined : Math.max(request.shotCount ?? 6, shot ?? 0),
        additions: [...(request.additions ?? []), { id: uid, artifact, position, freeCreation, shotNumber: shot,
          shotId: shot === undefined ? undefined : plan?.shotLayout?.[shot - 1]?.id }],
        links: from && !differentShot ? [...(request.links ?? []), { from, to: target }] : request.links },
      select: target, created: true, promote, directorEdits: initial ? { [target]: initial } : undefined,
    }, { onSuccess: () => setPicker(undefined) });
  }

  function chooseProduct(use: string) {
    if (!selected || structureLocked(selected) || currentUse === use) return;
    const freeCreation = use === "free" ? true : undefined;
    const artifact = freeCreation && freeType ? freeType.artifact : use;
    const product = availableProducts.find(entry => entry.id === artifact && (freeCreation || !entry.unavailable));
    if (!product) return;
    const retained = node ? draft.request?.productOverrides?.[node.id] : undefined;
    const retainedIndex = retained?.shotId ? plan?.shotLayout?.findIndex(row => row.id === retained.shotId) ?? -1 : -1;
    const retainedNumber = retainedIndex >= 0 ? retainedIndex + 1 : retained?.shotNumber;
    const shot = !freeCreation && product.scope === "shot"
      ? Math.min(maxShot, node?.params.shotNumber ?? retainedNumber ?? draftOrigin?.params.shotNumber ?? suggestShot(artifact)) : undefined;
    if (pendingEngine) {
      createNode(artifact, pendingEngine.position, shot, draftOrigin?.id, selected);
      return;
    }
    if (!node || !draft.request) return;
    const request = draft.request;
    if ((freeCreation || node.freeCreation) && protectOriginal) {
      const position = engineNodePosition(node, request.manual);
      createNode(artifact, { x: position.x + 360, y: position.y + 40 }, shot, undefined, undefined,
        transferableInputs(draft.edits[node.id], artifact), freeCreation);
      return;
    }
    preview.mutate({
      request: { ...request, shotCount: request.shotMode ? undefined : Math.max(request.shotCount ?? 6, shot ?? 0),
        productOverrides: { ...request.productOverrides, [node.id]: {
          artifact, freeCreation, shotNumber: shot ?? node.params.shotNumber ?? retainedNumber,
          shotId: shot === undefined ? node.shotIdentity?.id ?? retained?.shotId : plan?.shotLayout?.[shot - 1]?.id,
        } } },
      select: node.id, switchProduct: true,
    });
  }

  function splitPrevis(entry: EngineNode, shots: { shotId: string }[]) {
    const request = draft.request;
    if (!request || structureLocked(entry.id) || shots.length < 2 || shots.length > maxShot) return;
    const position = engineNodePosition(entry, request.manual);
    const additions = shots.slice(1).map((shot, index) => ({
      id: crypto.randomUUID(), artifact: "previs.layouts", shotNumber: index + 2,
      shotId: plan?.shotMode ? shot.shotId : undefined,
      position: { x: position.x, y: position.y + (index + 1) * previewLaneHeight },
    }));
    const ids = [entry.id, ...additions.map(addition => `previs.layouts:manual-${addition.id}`)];
    const remap = (links?: PlanRequest["links"]) => links?.flatMap(link => {
      if (link.to === entry.id) return ids.map(to => ({ from: link.from, to }));
      if (link.from !== entry.id) return [link];
      const number = nodesById.get(link.to)?.params.shotNumber ?? 1;
      return ids[number - 1] ? [{ from: ids[number - 1], to: link.to }] : [];
    });
    preview.mutate({ request: { ...request, additions: [...(request.additions ?? []), ...additions],
      productOverrides: { ...request.productOverrides, [entry.id]: {
        artifact: "previs.layouts", shotNumber: 1, shotId: plan?.shotMode ? shots[0].shotId : undefined,
      } }, links: remap(request.links), excludedLinks: remap(request.excludedLinks),
    }, select: entry.id, duplicatePrevis: { from: entry.id, to: ids.slice(1) } });
  }
  function connectionError(from: string, to: string) {
    if (locks.reserved(to)) return "该连线会改变运行任务的输入";
    if (nodesById.get(from)?.artifact === "shot.image" && nodesById.get(to)?.artifact === "shot.image"
        && redrawCycle(from, to, plan?.edges ?? [])) return "参考图不能连接回上游";
    return linkError(nodesById.get(from), nodesById.get(to));
  }

  function connectNodes(from: string, to: string) {
    if (!draft.request || structureBusy || connectionError(from, to)) return;
    if (plan?.edges.some(edge => edge.from === from && edge.to === to) && draft.edits[to]?.inputMode !== "manual") return;
    const links = (draft.request.links ?? []).filter(link => link.from !== from || link.to !== to);
    const excludedLinks = draft.request.excludedLinks?.filter(link => link.from !== from || link.to !== to);
    preview.mutate({ request: { ...draft.request, links: [...links, { from, to }], excludedLinks }, select: to, receiveFromLink: true });
  }

  function removeEngineLinks(links: NonNullable<PlanRequest["links"]>) {
    const request = draft.request;
    if (!request || structureBusy) return;
    if (links.some(link => locks.reserved(link.to))) {
      setNodeRunError("该连线正在被任务使用，请等待关联任务结束。");
      return;
    }
    const removed = (edge: { from: string; to: string }) =>
      links.some(link => link.from === edge.from && link.to === edge.to);
    const excludedLinks = [...(request.excludedLinks ?? []).filter(link => !removed(link)), ...links.map(({ from, to }) => ({ from, to }))];
    preview.mutate({ request: { ...request, links: request.links?.filter(link => !removed(link)), excludedLinks } });
  }

  function deleteNode() {
    if (!nodeToDelete || structureLocked(nodeToDelete.id)) return;
    const { id } = nodeToDelete;
    if (draft.pendingEngines?.[id]) {
      setDraft(previous => ({ ...previous, pendingEngines: Object.fromEntries(Object.entries(previous.pendingEngines ?? {})
        .filter(([key]) => key !== id)) }), true);
      if (selected === id) {
        setSelected(null);
        setNodeTool(undefined);
      }
      setDeleteTarget(undefined);
      return;
    }
    const request = draft.request;
    if (!request) return;
    const additions = request.additions?.filter(entry => `${entry.artifact}:manual-${entry.id}` !== id);
    const excludedNodes = additions?.length !== request.additions?.length
      ? request.excludedNodes : [...(request.excludedNodes ?? []), id];
    const links = request.links?.filter(link => link.from !== id && link.to !== id);
    const excludedLinks = request.excludedLinks?.filter(link => link.from !== id && link.to !== id);
    const productOverrides = request.productOverrides && Object.fromEntries(Object.entries(request.productOverrides)
      .filter(([key]) => key !== id));
    preview.mutate({ request: { ...request, additions, excludedNodes, links, excludedLinks, productOverrides } }, {
      onSuccess: () => setDeleteTarget(undefined),
    });
  }

  function updateEdit(nodeId: string, change: (edit: NodeEdit) => NodeEdit) {
    setDraft(previous => {
      if (!previous.plan?.nodes.some(entry => entry.id === nodeId)) return previous;
      const current = previous.edits[nodeId] ?? {};
      let next = change(current);
      if (current.characterReferenceUse === "identity" && uploadedImages(current)[0] !== uploadedImages(next)[0]) {
        next = { ...next, characterReferenceUse: undefined };
      }
      if (next.motionReference && (!next.referenceVideo || next.adoptReference ||
          (next.referenceVideo !== current.referenceVideo && next.motionReference === current.motionReference))) {
        next = { ...next, motionReference: undefined };
      }
      if (next.imageService?.startsWith("comfyui:") && !next.adoptReference) {
        const edges = previous.plan.edges;
        const count = (edit: NodeEdit) => imageReferenceCount(nodeId, edit, edges, new Set(edges));
        if (count(next) !== count(current)) {
          const mode = comfyMode(count(next), next.comfyInput);
          next = { ...next, comfyInput: mode, comfyStrength: mode ? next.comfyStrength : undefined };
        }
      } else if (next.comfyInput || next.comfyStrength != null) {
        next = { ...next, comfyInput: undefined, comfyStrength: undefined };
      }
      if (JSON.stringify(current) === JSON.stringify(next)) return previous;
      return {
        ...previous, edits: { ...previous.edits, [nodeId]: next },
        results: markResults(previous.results, executionInputs(previous.plan, previous.edits,
          { target: nodeId, downstream: true, reuseInputs: true }).scope),
      };
    });
  }
  function saveText(nodeId: string, result: Result, documentPlan: Plan, edited: EditedText) {
    if (readLatestDraft().plan?.hash !== documentPlan.hash) {
      throw new Error("保存期间画布计划已变更。请复制当前修改后，重新打开产物编辑。");
    }
    setDraft(previous => {
      const next = edited.replan?.plan ?? documentPlan;
      const liveIds = new Set(next.nodes.map(entry => entry.id));
      const results = keepResults(previous, next);
      const nextEdits = Object.fromEntries(Object.entries(previous.edits).filter(([id]) => liveIds.has(id)));
      nextEdits[nodeId] = { ...nextEdits[nodeId], textRevision: edited.revisionId };
      return { ...previous, plan: next, request: edited.replan?.request ?? previous.request,
        edits: nextEdits,
        results: mergeResults(results, { [nodeId]: { status: "ready", type: result.type, value: edited.value,
          shotHashes: edited.shotHashes, executionPlans: edited.executionPlans,
          runId: result.runId, textRevision: edited.revisionId } }, next),
      };
    }, true);
    if (edited.replan) setForm(edited.replan.request);
  }
  function setControl<K extends Control | "sourceText" | "inputMode">(key: K, value: NodeEdit[K]) {
    if (!node) return;
    updateEdit(node.id, current => ({ ...current, [key]: value,
      ...(["stylePreset", "lighting", "colorPreset"].includes(key) && current.styleBinding
        ? { stylePreset: current.styleBinding.values.stylePreset, lighting: current.styleBinding.values.lighting,
            colorPreset: current.styleBinding.values.colorPreset, styleBinding: undefined, [key]: value } : {}),
      ...(key === "model" && !value ? { prompt: undefined, temperature: undefined } : {}),
      ...(key === "imageService" && value && current.adoptReference !== true ? { adoptReference: undefined } : {}),
    }));
  }
  function numberInput(key: keyof typeof numberControls) {
    const [label, min, max, step] = numberControls[key];
    return <input type="number" aria-label={label} min={min} max={max} step={step} placeholder="默认"
      value={edit[key] ?? ""} disabled={selectedBusy}
      onChange={event => setControl(key, Number.isFinite(event.target.valueAsNumber) ? event.target.valueAsNumber : undefined)}
      onBlur={event => {
        if (!event.target.value || event.target.validity.valid) return;
        const rounded = Math.round(event.target.valueAsNumber / step) * step;
        setControl(key, Number(Math.min(max, Math.max(min, rounded)).toFixed(1)));
      }} />;
  }
  function attachImage(nodeId: string, url: string, source?: WebReferenceSource) {
    const frame = /^\/v1\/workflow-media\/([a-f0-9]{32}\.png)$/.exec(url)?.[1];
    if (!frame) return "这个节点还没有可引用的图片。";
    const target = nodesById.get(nodeId);
    if (!target) return "找不到要添加参考图的节点。";
    const current = draft.edits[nodeId];
    if (uploadedImages(current).includes(frame)) return "";
    const multi = products[target.artifact].multipleImages;
    if (multi && uploadedImages(current).length + (current?.seriesReferenceIds?.length ?? 0) >= maxImageReferences)
      return `最多可添加 ${maxImageReferences} 张参考图。`;
    updateEdit(nodeId, edit => ({
      ...edit,
      referenceImage: multi ? undefined : frame, referenceImages: multi ? [...uploadedImages(edit), frame] : undefined,
      webReferenceSources: source ? { ...(multi ? edit.webReferenceSources : {}), [frame]: source }
        : multi ? edit.webReferenceSources : undefined,
      sourceText: multi ? shiftLibraryMentions(edit, 1) : edit.sourceText,
      adoptReference: source && products[target.artifact].controls?.includes("adoptReference") ? false : undefined,
    }));
    return "";
  }
  function canvasImage(nodeId: string) {
    return workflowImage(liveResults?.[nodeId] ?? draft.results[nodeId]) || board.items.find(item => item.id === nodeId)?.media?.image;
  }
  function chooseCanvasImage(nodeId: string) {
    if (!canvasPicker || nodeId === canvasPicker.nodeId) return;
    const error = attachImage(canvasPicker.nodeId, canvasImage(nodeId) ?? "");
    setCanvasPicker(error ? { ...canvasPicker, error } : undefined);
  }
  function usesFourView(entry: EngineNode) {
    const current = draft.edits[entry.id] ?? {};
    if (entry.artifact !== "character.anchor_set" || current.inputMode === "manual" ||
        current.adoptReference || current.mediaRevision || current.seriesAssetId) return false;
    const source = plan?.edges.find(edge => edge.to === entry.id && edge.label === "character.sheet")?.from;
    const mode = source && draft.edits[source]?.characterSkill;
    return mode === "clean" || mode === "dream";
  }
  function inputPanel(entry: EngineNode, showSource = true) {
    const input = draft.edits[entry.id] ?? {};
    const nodeBusy = isNodeBusy(entry.id);
    const fourView = usesFourView(entry);
    const kinds = products[entry.artifact].references ?? [];
    const isDirectScript = !entry.freeCreation && (entry.artifact === "script.final" || entry.artifact === "script.draft");
    const finalScenes = entry.artifact === "script.final"
      ? (draft.results[entry.id]?.value as { scenes?: { text?: string; heading?: string }[] } | undefined)?.scenes : undefined;
    const oldProse = finalScenes?.length === 1 && finalScenes[0].heading === "开场" ? finalScenes[0].text : undefined;
    const placeholder = entry.freeCreation ? (entry.engine === "text"
      ? input.model ? "想写什么？也可以粘贴原文，说明怎么改" : "输入或粘贴正文，选择模型可生成文字"
      : entry.engine === "image" ? "描述想要的画面" : "描述画面和动作") : sourcePlaceholder(entry.artifact);
    const hasConnections = plan?.edges.some(edge => edge.to === entry.id);
    const files = uploadedImages(input);
    const chosenRefs = input.seriesReferenceIds ?? [];
    const incompatibleImageModel = files.length > 0 && input.adoptReference !== true
      && imageServices.some(choice => choice.id === input.imageService
        && choice.id.startsWith(registryImagePrefix) && !choice.sceneReferenceEdits);
    const mixedVideo = entry.artifact === "shot.video" && !!input.referenceVideo && files.length > 0;
    const effectiveVideoModel = input.videoModel ?? entry.params.videoModel;
    const videoModel = mediaModels.videoModel?.find(choice => choice.id === effectiveVideoModel);
    const cut = plan && !draft.continuityEdits?.[entry.shotIdentity?.id ?? ""] && cutReference(
      entry, input, plan.nodes, activeEdges, id => liveResults?.[id] ?? draft.results[id], runningNodeIds,
      !!videoModel?.videoModes?.includes("video.i2v") || effectiveVideoModel === "h3" || effectiveVideoModel === "kenburns");
    const supportsMixedVideo = ["video.i2v", "video.r2v"].every(mode => videoModel?.videoModes?.includes(mode));
    const motionWithImages = files.length > 0 || (input.inputMode !== "manual" &&
      !!plan?.edges.some(edge => edge.to === entry.id && videoImages.has(edge.label ?? "")));
    function pasteReference(event: ClipboardEvent<HTMLElement>) {
      if (!kinds.length) return;
      const clipboard = event.clipboardData;
      const files = Array.from(clipboard.files);
      if (!files.length) {
        for (const item of clipboard.items) {
          const file = item.kind === "file" ? item.getAsFile() : null;
          if (file) files.push(file);
        }
      }
      if (!files.length) return;
      event.preventDefault();
      if (!nodeBusy) upload.mutate({ nodeId: entry.id, files });
    }
    const references = [
      ...Array.from({ length: files.length + chosenRefs.length }, (_, index) => `图片${index + 1}`),
      ...(input.referenceVideo ? ["视频1"] : []), ...(input.referenceAudio ? ["音频1"] : []),
    ];
    const referenceExamples = [
      kinds.includes("referenceImage") ? "参考 @图片1 的造型" : "",
      kinds.includes("referenceVideo") ? "参考 @视频1" : "",
      kinds.includes("referenceAudio") ? "参考 @音频1" : "",
    ].filter(Boolean);
    const change = (patch: Partial<NodeEdit>) => updateEdit(entry.id, current => ({ ...current, ...patch }));
    const seriesAsset = input.seriesAssetId ? seriesReferences.get(input.seriesAssetId) : undefined;
    const revisingSeriesAsset = input.seriesRevision !== undefined;
    const supportsAdopt = !!products[entry.artifact].controls?.includes("adoptReference");
    const directProductKind: ReferenceKind | undefined = entry.artifact === "shot.video" ? "referenceVideo"
      : (entry.engine === "voice" || entry.engine === "music") ? "referenceAudio"
      : (supportsAdopt && kinds.includes("referenceImage")) ? "referenceImage" : undefined;
    const canToggleAdopt = supportsAdopt && (
      entry.artifact === "shot.video" ? !!input.referenceVideo : files.length === 1
    );
    const optionalPromptArtifact = entry.artifact === "character.anchor_set" || entry.artifact === "scene.image" || entry.artifact === "prop.image";
    return <div className="engine-input-content" onPaste={pasteReference}>
      {entry.artifact === "character.sheet" && !entry.source && !input.textRevision &&
        <div className="engine-reference-controls">
          <div className="engine-input-mode">
            <span>角色设计</span>
            <div role="group" aria-label="角色设计技能">
              {([["常规", undefined], ["差异化设定", "design"], ["四视图 · 清透", "clean"], ["四视图 · 梦幻", "dream"]] as const)
                .map(([label, mode]) => <button type="button" key={label} disabled={nodeBusy}
                  aria-pressed={mode === input.characterSkill} onClick={() => change({ characterSkill: mode })}>{label}</button>)}
            </div>
          </div>
          {input.characterSkill && <small>{!input.model ? "先选择文本模型。" : ""}
            {input.characterSkill === "design" ? "按骨相和穿搭区分成年角色。下游沿用常规出图。"
              : "含差异化设定。运行这里只写定妆卡，连接角色参考图后每人出一张 2K 白底四视图。"}
          </small>}
        </div>}
      {fourView &&
        <div className="engine-reference-controls">
          <small>白底四视图 · 16:9 · 推荐 GPT Image 2.5 Sunburst。五官和造型请在上游设定，出图后登记为角色定妆。</small>
          {!!files.length && !input.seriesAssetId && <div className="engine-input-mode">
            <span>参考图用途</span>
            <div role="group" aria-label="角色参考图用途">
              <button type="button" disabled={nodeBusy} aria-pressed={input.characterReferenceUse !== "identity"}
                onClick={() => change({ characterReferenceUse: "style", adoptReference: false })}>仅参考审美</button>
              <button type="button" disabled={nodeBusy} aria-pressed={input.characterReferenceUse === "identity"}
                onClick={() => change({ characterReferenceUse: "identity", adoptReference: false })}>图一锁定身份</button>
            </div>
          </div>}
        </div>}
      {entry.artifact === "scene.library" && plan && draft.request?.products && !draft.request.manual
        && !plan.nodes.some(n => n.artifact === "scene.image") &&
        <Button type="button" variant="ghost" disabled={structureBusy || preview.isPending || !plan.sceneCount}
          onClick={() => {
            const request = draft.request!;
            preview.mutate({ request: { ...request,
              products: Array.from(new Set([...(request.products ?? []), "scene.image"])),
              excludedNodes: request.excludedNodes?.filter(key => !key.startsWith("scene.image:scene-")),
            }, select: entry.id });
          }}>展开场景参考图节点（{plan.sceneCount} 场，只建节点）</Button>}
      {entry.artifact === "character.anchor_set" && !entry.freeCreation && !input.seriesAssetId
        && !input.mediaRevision && !files.length && canvasImage(entry.id) &&
        <div className="engine-reference-controls">
          <small>本集未定妆的角色重跑时重新选角。已绑定的角色和跨集定妆仍会保留。</small>
          <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => { const error = attachImage(entry.id, canvasImage(entry.id) ?? ""); if (error) setAssetWarning(error); }}>
            沿用当前图做参考
          </Button>
        </div>}
      {entry.artifact === "episode.master" && <>
        <EditingBackendSelect editor={editor} disabled={nodeBusy}/>
        <button type="button" className="engine-upload-product" disabled={!editor.ready || nodeBusy}
          onClick={() => launchEditor(editorTool, id, entry.id)}>打开剪辑师</button>
      </>}
      {hasConnections && <UpstreamReferences board={board} target={entry.id} running={runningNodeIds}
        preview={setDocumentId} locate={id => setDirectorFocus({ id })} />}
      {cut && <div className="engine-cut" role="group" aria-label="上镜衔接">
        <span className="engine-section-title">接上镜 · {cut.source?.title ?? cut.cut.previousId}</span>
        {cut.cut.inherited.length > 0 && <small>分镜沿用{cut.cut.inherited.join("、")}</small>}
        {cut.cut.openingState && <span>{cut.cut.openingState}</span>}
        {!!cut.plan.opening?.length && <span>{cut.plan.opening.join(" · ")}</span>}
        {[...cut.cut.conflicts, ...cut.mismatches].map(text => <small key={text}>场记待核对 · {text}</small>)}
        {cut.tail && <div className="engine-cut-tail">
          <ReferencePreviewImage src={cut.tail} alt="上镜尾帧" />
          {cut.canUse ? <Button type="button" disabled={nodeBusy} variant="ghost"
            title="复制为本镜参考图，暂停沿线取图。移除后恢复；上镜重拍不会替换已选图。"
            onClick={() => attachImage(entry.id, cut.tail!)}>采用上镜尾帧</Button>
            : <small>{cut.pinned ? "已采用尾帧快照" : "上镜尾帧 · 仅供对照"}</small>}
        </div>}
      </div>}
      {kinds.length > 0 && <div className="engine-reference-controls">
        {input.seriesAssetId && <div className="engine-reference-controls">
          {seriesAsset && <div className="engine-reference-preview"><ReferencePreviewImage src={seriesAsset.image} alt={seriesAsset.sheet.name} /></div>}
          <small>{seriesAsset ? `${seriesAsset.sheet.name} · ${seriesAsset.label} · 来源 ${seriesAsset.episode}` : "已选用系列人物资产"}</small>
          <label className="engine-field">使用方式
            <select disabled={nodeBusy} value={revisingSeriesAsset ? "revise" : "reuse"}
              onChange={event => change(event.target.value === "revise" ? { seriesRevision: "" } : { seriesRevision: undefined, revisionModel: undefined })}>
              <option value="reuse">直接复用（留空描述直接输出，加描述则基于该定妆扩展生成）</option>
              <option value="revise">用作改图参考</option>
            </select>
          </label>
          {revisingSeriesAsset && <label className="engine-field">改图说明
            <textarea rows={3} maxLength={1200} value={input.seriesRevision} disabled={nodeBusy}
              placeholder="例如 只把蓝色外套改成深灰风衣，保留五官、发型和构图"
              onChange={event => change({ seriesRevision: event.target.value })} />
          </label>}
          <div className="engine-reference-uploads">
            {series && <Button type="button" disabled={nodeBusy} onClick={() => setSeriesPickerNode(entry.id)}>更换定妆</Button>}
            <Button type="button" variant="ghost" disabled={nodeBusy}
              onClick={() => change({ seriesAssetId: undefined, seriesRevision: undefined, revisionModel: undefined })}>取消选用</Button>
          </div>
        </div>}
        {(files.length > 0 || chosenRefs.length > 0) && <div className="engine-reference-strip">
          {files.map((asset, index) => <div key={asset} className="engine-reference-thumb">
            <ReferencePreviewImage src={"/v1/workflow-media/" + asset} alt={`参考图 ${index + 1}`} />
            <span className="engine-reference-index" aria-hidden="true">{index + 1}</span>
            {input.webReferenceSources?.[asset] && webUrl(input.webReferenceSources[asset].url) && <a className="engine-reference-web-origin" href={webUrl(input.webReferenceSources[asset].url)?.href}
              target="_blank" rel="noreferrer" title={input.webReferenceSources[asset].title} aria-label={`打开参考图 ${index + 1} 的网页来源`}><Globe size={13} /></a>}
            <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除参考图 ${index + 1}`}
              disabled={nodeBusy} onClick={() => {
                upload.reset();
                const remaining = files.filter(file => file !== asset);
                change({ referenceImage: undefined, referenceImages: remaining.length ? remaining : undefined,
                  webReferenceSources: input.webReferenceSources && Object.fromEntries(Object.entries(input.webReferenceSources)
                    .filter(([frame]) => frame !== asset)),
                  adoptReference: remaining.length === 1 && input.adoptReference === true ? true : undefined,
                  sourceText: removeImageMention(input.sourceText, index + 1) });
              }}><X size={12} /></Button>
          </div>)}
          {chosenRefs.map((id, index) => {
            const asset = seriesReferences.get(id);
            if (!asset) return null;
            return <div key={id} className="engine-reference-thumb" title={`${asset.sheet.name} · ${asset.label}`}>
              <ReferencePreviewImage src={asset.image} alt={asset.sheet.name} />
              <span className="engine-reference-index" aria-hidden="true">{files.length + index + 1}</span>
              <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除${asset.sheet.name}参考图`}
                disabled={nodeBusy} onClick={() => change({ seriesReferenceIds: chosenRefs.filter(key => key !== id),
                  sourceText: removeImageMention(input.sourceText, files.length + index + 1) })}><X size={12} /></Button>
            </div>;
          })}
        </div>}
        <div className="engine-media-actions" role="group" aria-label="素材">
          <AddReference kinds={kinds}
            multipleImages={!!products[entry.artifact].multipleImages}
            disabled={nodeBusy}
            imagesFull={!!products[entry.artifact].multipleImages && files.length + chosenRefs.length >= maxImageReferences}
            onUpload={(kind, files) => upload.mutate({ nodeId: entry.id, kind, files })}
            onCanvas={kinds.includes("referenceImage") ? () => setCanvasPicker({ nodeId: entry.id }) : undefined}
            onSearch={products[entry.artifact].webReferenceSearch ? () => setWebSearchNode(entry.id) : undefined} />
          {entry.artifact === "shot.video" && <MotionClip key={entry.id} model={effectiveVideoModel}
            disabled={nodeBusy || upload.isPending}
            models={(mediaModels.videoModel ?? []).filter(m => m.id.startsWith(registryVideoPrefix)
              && videoSupportsInputs(m.videoModes, motionWithImages, true))}
            onApply={(file, motion, motionModel) => upload.mutate({
              nodeId: entry.id, kind: "referenceVideo", files: [file], motion, motionModel,
            })} />}
          {series && <Button type="button" variant="ghost" disabled={nodeBusy} title="搜索资产库"
            onClick={() => setSeriesPickerNode(entry.id)}>
            <FolderOpen size={15} />资产库
          </Button>}
          {directProductKind && <DirectProductButton kind={directProductKind} disabled={nodeBusy}
            onUpload={selectedFiles => upload.mutate({ nodeId: entry.id, kind: directProductKind, files: selectedFiles, asProduct: true })} />}
        </div>
        {!previs && canvasPicker?.nodeId === entry.id && <div className="engine-reference-pick" role="status">
          <span>{canvasPicker.error || "点击画布上已有图片的节点"}</span>
          <Button type="button" variant="ghost" onClick={() => setCanvasPicker(undefined)}>取消选择</Button>
        </div>}
        {kinds.filter(kind => kind !== "referenceImage").map(kind => {
          const asset = input[kind];
          if (!asset) return null;
          const src = "/v1/workflow-media/" + asset;
          const name = referenceSpecs[kind].name;
          return <div key={kind} className="engine-reference-preview">
            {kind === "referenceVideo" ? <video src={src} aria-label={name} controls playsInline preload="metadata" />
              : <audio src={src} aria-label={name} controls preload="metadata" />}
            <Button type="button" variant="ghost" className="engine-icon-button" aria-label={`移除${name}`}
              title={`移除${name}`} disabled={nodeBusy} onClick={() => {
                upload.reset();
                change({ [kind]: undefined, ...(kind === "referenceVideo" && entry.artifact === "shot.video" ? { adoptReference: undefined } : {}) });
              }}>
              <X size={12} />
            </Button>
          </div>;
        })}
        {input.motionReference && input.referenceVideo && <MotionSummary value={input.motionReference}
          disabled={nodeBusy} change={motionReference => change({ motionReference })} />}
        {canToggleAdopt && !input.motionReference && <div className="engine-input-mode">
          <span>上传用途</span>
          <div role="group" aria-label="上传用途">
            <button type="button" aria-pressed={input.adoptReference !== true} disabled={nodeBusy}
              onClick={() => change({ adoptReference: false })}>用作参考素材</button>
            <button type="button" aria-pressed={input.adoptReference === true} disabled={nodeBusy}
              onClick={() => change({ adoptReference: true, imageService: undefined, videoModel: undefined, promptModel: undefined, vision: undefined })}>直接作为本节点产物</button>
          </div>
        </div>}
        {input.adoptReference === true && (
          <small>将直接输出上传文件作为本节点产物并传给下游，跳过模型生成。</small>
        )}
        {input.referenceAudio && (entry.engine === "voice" || entry.engine === "music") &&
          <small>上传音频将直接用作本节点的产物。</small>}
        {mixedVideo && !supportsMixedVideo && <small role="status">图片和视频已保留。请选择支持混合参考的视频模型，例如 88api Seedance。</small>}
        {incompatibleImageModel && <small role="status">参考图已保留。请在出图模型中选择支持图生图的模型。</small>}
        {entry.artifact === "shot.video" && !mixedVideo && files.length > 1 && !effectiveVideoModel?.startsWith(registryVideoPrefix) &&
          <small role="status">请为多张参考图选择支持多图的视频模型。</small>}
        {upload.variables?.nodeId === entry.id && (upload.isPending ? <small role="status">正在上传素材…</small>
          : upload.error && <p className="form-error" role="alert">{upload.error.message}</p>)}
      </div>}
      {showSource && placeholder && (!fourView || input.sourceText) && <div className="engine-input-section">
        <span className="engine-section-title">{optionalPromptArtifact ? "补充描述" : "描述"}</span>
        <InlinePrompt value={input.sourceText ?? ""} references={references} disabled={nodeBusy}
          placeholder={optionalPromptArtifact
            ? "可选，留空沿用上游设定或所选资产"
            : referenceExamples.length && entry.artifact !== "shot.voice"
              ? `输入你的描述，用 @ 引用素材，例如：${referenceExamples.join("，")}` : placeholder}
          onChange={value => change({
            sourceText: value || undefined,
            adoptReference: input.adoptReference === true ? true : undefined,
          })} />
      </div>}
      {isDirectScript && plan && draft.request && <div className="engine-reference-controls">
        <div className="engine-reference-uploads">
          <DirectScriptButton disabled={nodeBusy}
            onUpload={file => {
              uploadDirectScript.mutate({ nodeId:entry.id, documentPlan:plan, request:draft.request!, file });
            }} />
          {oldProse && oldProse.replace(/\s/g, "").length >= 1200 && plan.shotMode === "storyboard" &&
            <Button type="button" variant="ghost" disabled={structureBusy || uploadDirectScript.isPending}
              onClick={() => setSplitSource({ nodeId: entry.id, text: oldProse, hash: plan.hash })}>按原文重新分场</Button>}
          {input.sourceText?.trim() && <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => uploadDirectScript.mutate({
              nodeId: entry.id, documentPlan: plan, request: draft.request!, directText: input.sourceText!,
            })}>直接采用描述为产物</Button>}
          {input.textRevision && <Button type="button" variant="ghost" disabled={nodeBusy}
            onClick={() => change({ textRevision: undefined })}>恢复模型生成</Button>}
        </div>
        {input.textRevision && <small>已直接采用上传/编辑剧本作为本节点产物并同步下游。</small>}
        {uploadDirectScript.variables?.nodeId === entry.id && (uploadDirectScript.isPending ? <small role="status">正在应用剧本产物…</small>
          : uploadDirectScript.error && <p className="form-error" role="alert">{uploadDirectScript.error.message}</p>)}
      </div>}
      {entry.artifact === "shot.video" && input.inputMode !== "manual" && !input.adoptReference && !input.mediaRevision &&
        plan?.edges.some(edge => edge.to === entry.id && videoImages.has(edge.label ?? "") && !activeEdges.has(edge)) &&
        <small role="status">{(input.videoInput ?? entry.params.videoInput) === "text"
          ? "文生视频不使用图片连线。切换视频取材方式可恢复。"
          : files.length || input.referenceVideo && (!effectiveVideoModel?.startsWith(registryVideoPrefix) || entry.videoStrategy && input.motionReference)
            ? "当前优先使用上传素材。移除后恢复图片连线。"
            : "当前优先使用首帧。断开首帧后将使用连线的参考图。"}</small>}
      {(hasConnections || input.inputMode === "manual") && <div className="engine-input-mode">
        <span>取材方式</span>
        <div role="group" aria-label="取材方式">
          <button type="button" aria-pressed={input.inputMode !== "manual"} disabled={nodeBusy}
            onClick={() => change({ inputMode: undefined })}>沿连线取材</button>
          <button type="button" aria-pressed={input.inputMode === "manual"} disabled={nodeBusy}
            onClick={() => change({ inputMode: "manual" })}>仅用本节点</button>
        </div>
      </div>}
    </div>;
  }
  function confirm(
    target?: string,
    downstream?: boolean,
    force?: boolean,
    reuseInputs?: boolean,
    options?: { skipAutoRun?: boolean; directorRequireReview?: boolean },
  ) {
    setQualityRepair(undefined);
    if (target && draft.edits[target]?.mediaRevision && !downstream && force) {
      setNodeRunError("此节点已固定媒体版本，请先点「恢复生成」");
      setSelected(target);
      setNodeTool({ id: target, tool: "parameters" });
      return;
    }
    const defaultReuse = reuseInputs ?? (
      !!target && !!force && !downstream && !!plan && plan.edges
        .filter(edge => edge.to === target && activeEdges.has(edge))
        .every(edge => nodesById.get(edge.from)?.source !== undefined || draft.results[edge.from]?.status === "ready"
          || adoptedUpload(edge.label ?? "", draft.edits[edge.from]))
    );
    const scope: Execution = {
      target, downstream, force, reuseInputs: defaultReuse,
      ...(options?.directorRequireReview ? { directorRequireReview: true } : {}),
    };
    const blocked = runBlocked(scope);
    setExecution(scope);
    setPrevisConfirmation(undefined);
    setPendingRepair(undefined);
    setReplanNotice(undefined);
    start.reset();
    if (autoRun && !options?.skipAutoRun && !blocked && plan
        && target && !downstream && !modelUses(plan, draft.edits, scope, visionModels).length) {
      setRunConfirmOpen(false);
      start.mutate({ scope, confirmModelUse: false });
      return;
    }
    setRunConfirmOpen(true);
  }

  function repairContinuity(report: string, issue: ContinuityIssue) {
    const repairNode = issue.canApply ? issue.frameNodeId : issue.targetNodeId;
    if (!repairNode || !nodesById.has(repairNode)) return;
    setContinuityFollowup({ report, shotId: issue.shotId, number: issue.shotNumber });
    setSelected(repairNode);
    setNodeTool({ id: repairNode, tool: issue.canApply ? "parameters" : "prompt" });
    if (!issue.canApply) return;
    confirm(issue.videoNodeId ?? repairNode, false, true, false, { skipAutoRun: true });
    if (issue.videoNodeId)
      setExecution({ target: issue.videoNodeId, force: true, reuseInputs: false, repairFrameNodeId: repairNode });
    setPendingRepair(issue);
  }

  function recheckContinuity(followup = continuityFollowup) {
    if (!followup || !nodesById.has(followup.report)) return;
    const { report, shotId } = followup;
    setQualityRepair(undefined);
    setContinuityFollowup(followup);
    setSelected(report);
    setNodeTool({ id: report, tool: "parameters" });
    setExecution({ target: report, reuseInputs: true, force: true, reviewAroundShotId: followup.grouped ? undefined : shotId });
    setPrevisConfirmation(undefined);
    setPendingRepair(undefined);
    start.reset();
    setRunConfirmOpen(true);
  }

  function generatePrevis(target: string, onGenerated: PrevisGenerated) {
    const reuseInputs = (plan?.edges ?? []).filter(edge => edge.to === target && activeEdges.has(edge))
      .every(edge => nodesById.get(edge.from)?.source !== undefined || draft.results[edge.from]?.status === "ready");
    const scope = { target, downstream: false, force: true, reuseInputs };
    if (runBlocked(scope)) {
      setNodeRunError(needsPlanRefresh ? "请先更新画布计划。" : "白模或关联输入正在更新，请稍后再生成。");
      return;
    }
    setExecution(scope);
    start.reset();
    if (modelUses(plan, draft.edits, scope, visionModels).length) {
      setPrevisConfirmation({ onGenerated });
      setRunConfirmOpen(true);
      return;
    }
    start.mutate({ scope, confirmModelUse: false, onGenerated });
  }

  const blockedByRuns = runBlocked(execution);
  const directorSelection = previs ? (nodesById.get(previs.nodeId ?? "")?.artifact === "previs.layouts" ? previs.nodeId
    : plan?.nodes.find(entry => entry.artifact === "previs.layouts")?.id)
    : editing ? composeTarget : selected;

  function directorContext(): DirectorContext {
    const current = readLatestDraft();
    const ids = new Set(current.plan?.nodes.map(entry => entry.id));
    const { edits, continuityEdits, previsEdits } = workflowInputs(current);
    const index = series?.index;
    const workIndex = index && { ...index, episodes: index.episodes.map((entry, i) => {
      if (entry.id !== id && i >= 60) return entry;
      try {
        const board = entry.id === id ? current : restore(localStorage.getItem(enginePlanStorageKey(entry.id)));
        if (!board.plan) return entry;
        const progress = { total: board.plan.nodes.length, ready: 0, failed: 0 };
        for (const node of board.plan.nodes) {
          const row = board.results[node.id];
          if (row?.status === "failed" || row?.lastAttempt) progress.failed++;
          else if (!row?.needsUpdate && (row?.status === "ready" || node.source !== undefined)) progress.ready++;
        }
        return { ...entry, planId: board.plan.episodeId, progress };
      } catch { return entry; }
    }) };
    return {
      request: current.request ?? { ...form, episodeId: planEpisodeId, manual: true },
      edits,
      selected: directorSelection, seriesKey: series?.key, boardId: id, nextEpisodeId: showrunner?.nextEpisodeId?.(),
      seasonId: series?.season?.id, workIndex, directorScope,
      editingBackend: editor.ready ? editor.value : "none",
      runId: current.runId ?? (directorSelection ? current.nodeRuns?.[directorSelection] : undefined) ?? Object.values(current.nodeRuns ?? {})[0],
      failed: Object.keys(current.results).filter(key => ids.has(key) && (current.results[key].status === "failed" || current.results[key].lastAttempt)),
      continuityEdits, previsEdits,
      assets: [...(seriesCatalog.data?.assets ?? []).map(asset => ({
        id: asset.id, label: asset.label, type: "character", episode: asset.episode, sheet: asset.sheet?.name,
      })), ...(seriesAssetCatalog.data?.assets ?? []).map(asset => ({
        id: asset.id, label: asset.title, type: asset.type, episode: asset.episode,
        nodeId: current.plan?.nodes.find(node => node.title === asset.title && node.artifact === asset.type)?.id,
      }))],
    };
  }

  async function renderAllPrevis(nodeIds?: string[]) {
    const plan = draft.plan;
    if (!plan) return;
    previsRenderStop.current = false;
    const targets = nodeIds?.length ? new Set(nodeIds) : undefined;
    const assetSource = series && { seriesKey: series.key, episode: code };
    for (const node of plan.nodes) {
      if (previsRenderStop.current) break;
      if (node.artifact !== "previs.layouts" || (targets && !targets.has(node.id))) continue;
      const layouts = previsLayouts(draft.results[node.id]);
      if (!layouts.length) continue;
      const basis = JSON.stringify(layouts);
      const saved = readLatestDraft().previsSessions?.[node.id];
      const previous = saved?.basis === basis ? saved : undefined;
      const session: PrevisSession = {
        basis, layouts, selected: previous?.selected ?? layouts[0]?.shotId,
        edits: previous?.edits ?? {}, previews: previous?.previews ?? {},
      };
      for (const layout of layouts) {
        if (previsRenderStop.current) break;
        const revision = previsRevision(session.edits[layout.shotId]);
        if (session.previews[layout.shotId]?.revision === revision) continue;
        try {
          const media = await renderPrevisPreview(applyPrevisEdit(layout, session.edits[layout.shotId]), assetSource);
          if (previsRenderStop.current) break;
          setDraft(current => {
            if (current.plan?.hash !== plan.hash || JSON.stringify(previsLayouts(current.results[node.id])) !== basis) return current;
            const latest = current.previsSessions?.[node.id] ?? session;
            if (latest.basis !== basis || previsRevision(latest.edits[layout.shotId]) !== revision) return current;
            const previews = { ...latest.previews, [layout.shotId]: { revision, media } };
            return { ...current, previsSessions: { ...current.previsSessions, [node.id]: { ...latest, previews } } };
          });
        } catch { /* 单镜渲染失败保留布局，继续下一个。 */ }
      }
    }
  }

  function applyPrevisEdits(entries: NonNullable<DirectorChange["previsEdits"]>) {
    setDraft(previous => {
      const sessions = { ...(previous.previsSessions ?? {}) };
      for (const [nodeId, shotEdits] of Object.entries(entries)) {
        const layouts = previsLayouts(previous.results[nodeId]);
        if (!layouts.length) continue;
        const basis = JSON.stringify(layouts);
        const current = sessions[nodeId]?.basis === basis ? sessions[nodeId] : {
          basis, layouts, selected: layouts[0]?.shotId, edits: {}, previews: {},
        } as PrevisSession;
        const edits = { ...current.edits };
        const previews = { ...current.previews };
        for (const [shotId, raw] of Object.entries(shotEdits)) {
          const patch = raw as PrevisEdit;
          edits[shotId] = { ...(edits[shotId] ?? {}), ...patch,
            shot: { ...(edits[shotId]?.shot ?? {}), ...(patch.shot ?? {}) } };
          delete previews[shotId];
        }
        sessions[nodeId] = { ...current, edits, previews };
      }
      return { ...previous, previsSessions: sessions,
        results: markResults(previous.results, Object.keys(entries)) };
    });
  }

  async function applyDirectorChange(change: DirectorChange, expected: DirectorContext) {
    const { op, target, runId, handoff } = change;
    if (change.op === "stop-previs") {
      previsRenderStop.current = true;
      return;
    }
    if (!runId && !["pause", "resume", "cancel"].includes(op)
        && directorPlanIdentity(directorContext()) !== directorPlanIdentity(expected)) {
      throw new Error("画布计划或节点输入已更新，请基于当前画布重新提出计划。");
    }
    if (change.scriptArtifact) {
      const current = readLatestDraft();
      if (op !== "edit" || !target || !current.plan || !current.request?.manual ||
          !current.plan.nodes.some(n => n.id === target && n.artifact === "script.final" && !n.freeCreation) ||
          change.edits[target]?.textRevision !== change.scriptArtifact.revisionId) {
        throw new Error("终稿节点或版本已变化，请在当前画布重新预览。");
      }
      saveText(target, { status: "ready", type: "script.final" }, current.plan, change.scriptArtifact);
      setStoryboardNotice("已采用剧本原文，原有节点和连线已保留。");
      return;
    }
    if (change.op === "previs-edit") {
      applyPrevisEdits(change.previsEdits ?? {});
      return;
    }
    if (change.op === "download-master") {
      const nodeId = change.target;
      const result = nodeId ? draft.results[nodeId] : undefined;
      const url = workflowClip(result)?.video;
      if (!url || result?.status !== "ready" || result.needsUpdate || result.lastAttempt)
        throw new Error("当前成片缺失或已过期，请核对成片节点后再下载。");
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${title}-${code}-成片`;
      anchor.rel = "noreferrer";
      document.body.appendChild(anchor);
      try { anchor.click(); } finally { anchor.remove(); }
      return;
    }
    if (change.op === "render-previs") {
      await renderAllPrevis(change.targets);
      return;
    }
    // 自动补齐“合成前检查 → 成片”的连线后，先把修好的计划应用到画布，再挂运行。
    if (change.planRepair && change.request) {
      await preview.mutateAsync({ request: change.request, directorEdits: change.edits as Draft["edits"] });
    }
    if (runId) {
      if (op === "pause" || op === "resume" || op === "cancel") {
        controls.reset();
        void client.invalidateQueries({ queryKey: ["engine-run", runId] });
        void client.invalidateQueries({ queryKey: ["director-task", runId] });
      } else {
        setStoryboardNotice("");
        setNodeRunError("");
        setDraft(previous => trackRun(previous, runId, change.nodeScope));
      }
    }
    if (op === "pause" || op === "resume" || op === "cancel") return;
    if (op === "production") {
      if (!showrunner?.createProduction) throw new Error("当前入口无法创建单集。");
      if (change.reuseBoard && change.reuseBoard !== id) throw new Error("当前画布已经变化。");
      await showrunner.createProduction(change);
      if (change.reuseBoard) {
        const saved = restore(localStorage.getItem(storageKey));
        if (saved.plan?.hash !== change.episodePlans?.[0].hash) throw new Error("首集保存结果需要核对。");
        setDraft(() => saved);
        if (saved.request) setForm(saved.request);
      }
      return;
    }
    if (op === "adopt-character") {
      const targets = change.targets ?? [];
      setDraft(previous => {
        if (!previous.plan) return previous;
        const edits = { ...previous.edits, ...(change.edits as Draft["edits"]) };
        const stale = new Set(targets.flatMap(target =>
          [...executionInputs(previous.plan!, edits, { target, downstream: true, reuseInputs: false }).scope]));
        return { ...previous, edits, results: markResults(previous.results, stale) };
      }, true);
      setStoryboardNotice(`已采用人物资产 · ${targets.length} 个节点待更新`);
      return;
    }
    if (op === "register-asset") {
      if (!series || !change.assetKind || !change.name || !change.url) throw new Error("资产信息不完整。");
      if (change.assetKind === "character") {
        await saveSeriesCharacter(series.key, { image: change.url, episode: code, label: change.name,
          sheet: { name: change.name, aliases: [], promptFragment: "" } });
      } else {
        await updateSeriesAssets({ seriesKey: series.key, episode: code, entries: [{
          type: change.assetKind === "scene" ? "scene.image" : "prop.image",
          title: change.name, value: { image: change.url },
        }] });
      }
      await Promise.all([
        client.invalidateQueries({ queryKey: ["series-characters", series.key] }),
        client.invalidateQueries({ queryKey: ["series-assets", series.key] }),
      ]);
      setStoryboardNotice(`已存入资产库 · ${change.name}`);
      return;
    }
    if (["plan", "add", "remove", "link", "unlink", "batch"].includes(op)) {
      await preview.mutateAsync({ request: change.request, directorEdits: change.edits as Draft["edits"] });
      if (op === "batch" && change.previsEdits) applyPrevisEdits(change.previsEdits);
    } else if ((op === "edit" || op === "rework") && target) {
      setDraft(previous => {
        if (!previous.plan) return previous;
        const edited = change.edits[target];
        if (!edited || JSON.stringify(expected.edits[target]) === JSON.stringify(edited)) return previous;
        return { ...previous, edits: { ...previous.edits, [target]: {
          ...edited, webReferenceSources: previous.edits[target]?.webReferenceSources,
        } as NodeEdit }, results: markResults(previous.results, executionInputs(previous.plan, previous.edits,
          { target, downstream: true, reuseInputs: true }).scope) };
      }, true);
    }
    if (handoff) {
      showrunner?.openCanvas(false);
      confirm(handoff.target ?? undefined, handoff.downstream, handoff.force, handoff.reuseInputs,
        { directorRequireReview: handoff.directorRequireReview });
    }
  }

  function generationPreview(entry?: EngineNode) {
    if (!entry || !plan || !draft.request || draft.edits[entry.id]?.mediaRevision || !hasCreativeModel(entry, draft.edits[entry.id] ?? {})) return null;
    return <GenerationPreview key={entry.id} previous={(liveResults?.[entry.id] ?? draft.results[entry.id])?.value} payload={() => {
      const upstream = (kind: string) => {
        const edge = plan.edges.find(e => e.to === entry.id && e.label === kind && activeEdges.has(e));
        const row = edge && (liveResults?.[edge.from] ?? draft.results[edge.from]);
        return row?.status === "ready" && !row.needsUpdate ? row : undefined;
      };
      const number = entry.params.shotNumber ?? 1;
      const listing = upstream("shot.list")?.value as { shots?: { shotId?: string; sceneId?: string }[] } | undefined;
      const frame = upstream("shot.image")?.value as { shot?: { shotId?: string; sceneId?: string } } | undefined;
      const shot = listing?.shots?.[number - 1] ?? frame?.shot;
      const script = upstream("script.final")?.value as { scenes?: { id?: string; heading?: string }[] } | undefined;
      const sceneHeading = shot?.sceneId && script?.scenes?.find(scene => scene.id === shot.sceneId)?.heading;
      const layout = previsLayouts(upstream("previs.layouts")).find(row => row.shotId === shot?.shotId);
      const draftText = entry.freeCreation ? upstream("script.draft")?.value as { scenes?: { text?: string }[] } : undefined;
      const linkedText = draftText?.scenes?.map(scene => scene.text ?? "").join("\n");
      const inputStates = Object.fromEntries(plan.edges.filter(edge => edge.to === entry.id).map(edge => {
        const row = liveResults?.[edge.from] ?? draft.results[edge.from];
        return [edge.from, row?.needsUpdate ? "stale" : row?.status === "ready" ? "ready" : "missing"];
      }));
      const previousShot = number > 1 && listing?.shots?.[number - 1] ? listing.shots[number - 2] : undefined;
      const nextShot = entry.pairedShot ? listing?.shots?.[number] : undefined;
      return { ...workflowInputs(draft), target: entry.id, shot, previousShot, nextShot, linkedText, sceneHeading, inputStates, movement: layout?.shot.camera_movement };
    }} />;
  }

  const runDialog = <Modal open={runConfirmOpen} onOpenChange={open => {
    if (!open && !start.isPending) { setRunConfirmOpen(false); setPendingRepair(undefined); setQualityRepair(undefined); }
  }} title="确认运行计划">
    <div className="run-form">
      <p>{qualityRepair?.companions ? "合并返工 · " + execution.onlyTargets?.length + " 张首帧，逐镜计费，复用上游并保留原版" : execution.onlyTargets?.length ? `已选 ${execution.onlyTargets.length} 个节点及所需上游`
        : execution.target ? plan?.nodes.find(entry => entry.id === execution.target)?.title : `全图 · ${plan?.shotCount} 镜 · ${plan?.nodes.length} 个节点`}</p>
      {execution.recoverFrom && <p>续跑会复用已完成和已取回的产物，仅运行剩余节点。若有未核对的请求，请先在任务中心取回原产物。</p>}
      {plan && plan.sceneCount > 1 && plan.shotMode === "storyboard"
        && (execution.target ? nodesById.get(execution.target)?.artifact === "shot.list" : plan.nodes.some(n => n.artifact === "shot.list"))
        && <p>共 {plan.sceneCount} 场，{draft.request?.productionSeconds ? `目标约 ${draft.request.productionSeconds} 秒` : "按剧情安排时长"}。分镜可能分批调用文本模型。</p>}
      {!!execution.recoveryInFlight?.length && <p role="alert">中断时仍在处理 · {execution.recoveryInFlight.map(key =>
        nodesById.get(key)?.title || key).join("、")}。没有任务号的云端请求请先核对账单，避免重复计费。</p>}
      {(!execution.target || execution.downstream || execution.onlyTargets?.length || !execution.reuseInputs) && !qualityRepair &&
        <label className="engine-field">并发上限
          <select disabled={!!execution.recoverFrom || start.isPending} value={execution.parallelism ?? 3}
            onChange={e => { const parallelism = Number(e.currentTarget.value); setExecution(prev => ({ ...prev, parallelism })); }}>
            <option value={3}>最多 3 个节点</option><option value={2}>最多 2 个节点</option><option value={1}>逐个执行</option>
          </select>
          <small>仅并行独立分支。模型和设备仍按各自上限排队。</small>
        </label>}
      {execution.reviewAroundShotId && <p>使用已生成的镜头，只复核第 {continuityFollowup?.number} 镜的前后接点。</p>}
      {qualityRepair?.image && <RepairRegion key={qualityRepair.source} image={qualityRepair.image}
        disabled={start.isPending} region={qualityRepair.region} suggestion={qualityRepair.suggestion}
        onChange={region => setQualityRepair(q => q && ({ ...q, region }))} />}
      {qualityRepair?.companions ? [qualityRepair, ...qualityRepair.companions].map((q, index) =>
        <label key={q.target} className="engine-field">第 {q.shotNumber} 镜 · 返工 {q.attempt} / 2
          <textarea className="engine-prompt" rows={4} maxLength={5000} disabled={start.isPending} value={q.prompt}
            onChange={e => {
              const prompt = e.target.value;
              if (!index) setQualityRepair({ ...qualityRepair, prompt });
              else setQualityRepair({ ...qualityRepair, companions: qualityRepair.companions?.map((item, i) =>
                i === index - 1 ? { ...item, prompt } : item) });
            }} />
        </label>) : qualityRepair && <label className="engine-field">
        返工 {qualityRepair.attempt} / 2 · {qualityRepair.boundary ? "只修此镜的跨镜差异，" : qualityRepair.finding ? "只针对所选问题，" : ""}复用上游，保留原版本。
        <textarea className="engine-prompt" rows={6} maxLength={5000} aria-label="返工要求" disabled={start.isPending}
          value={qualityRepair.prompt} onChange={e => setQualityRepair({ ...qualityRepair, prompt: e.target.value })} />
        <small>{qualityRepair.prompt.length} / 5000</small>
      </label>}
      {pendingRepair && <p>第 {pendingRepair.shotNumber} 镜由{pendingRepair.expected.character}用{handNames[pendingRepair.expected.hand]}持{pendingRepair.expected.prop}。本次更新首帧{pendingRepair.videoNodeId && "和对应视频"}。</p>}
      {execution.target && execution.force && !execution.recoverFrom && !previsConfirmation && !execution.reviewAroundShotId && !pendingRepair && !qualityRepair && <fieldset className="engine-run-scope" disabled={start.isPending}>
        <legend>运行范围</legend>
        <label className="engine-check"><input type="radio" name="engine-scope" checked={!!execution.reuseInputs}
          onChange={() => setExecution(previous => ({ ...previous, downstream: false, reuseInputs: true }))} />仅此节点（使用已就绪的上游产物）</label>
        <label className="engine-check"><input type="radio" name="engine-scope" disabled={runBlocked({ target: execution.target })} checked={!execution.downstream && !execution.reuseInputs}
          onChange={() => setExecution(previous => ({ ...previous, downstream: false, reuseInputs: false }))} />补齐上游并运行</label>
        <label className="engine-check"><input type="radio" name="engine-scope" disabled={hasNodeRuns} checked={!!execution.downstream}
          onChange={() => setExecution(previous => ({ ...previous, downstream: true, reuseInputs: false }))} />此节点及下游</label>
      </fieldset>}
      {!!runModels.length && <p>本次会调用 {runModels.map(id => [...textModels, ...imageServices, ...mediaModels.videoModel ?? []].find(model => model.id === id)?.title ?? id).join("、")}。
        费用按服务商账单结算。</p>}
      {execution.target && !qualityRepair && generationPreview(nodesById.get(execution.target))}
      {storyboardModelRun && <p>分镜模型返回空白或不完整的镜头表时，会自动重试 1 次。</p>}
      {runModels.some(id => id.startsWith(registryImagePrefix)) && <p>出图提示词和模型支持的参考素材会发送给所选服务。</p>}
      {runModels.some(id => id.startsWith(registryVideoPrefix)) && <p>视频提示词与参考素材将发送给 88api。云端按整秒请求，动作按分镜时长安排，导出时裁去尾部余量。</p>}
      {stagedSceneRun && <p>场景参考图会依次生成原图、俯视图和四机位。已有单张原图时出图 2 次，其余情况最多 3 次。成功解读参考图后，还会验收展示板的一致性。</p>}
      {runModels.some(id => id.startsWith(referenceVisionLabel + " · 读图 · ")) &&
        <p>所选模型会一起解读参考图并优化提示词。解读失败时，会用同一模型按文字优化。出图仍会使用上传的参考图。</p>}
      {runModels.some(id => id.endsWith("（" + visualVerdictLabel + "）")) &&
        <p>审片会将首帧或从视频提取的样本画面发送给所选视觉模型。</p>}
      {runModels.some(id => id.endsWith("（" + workflowVision["continuity.report"].label + "）")) &&
        <p>场记将向视觉模型发送首帧或视频接点及对应分镜约束，最多 {execution.reviewAroundShotId ? 2 : 3} 组。视频接点优先。首帧细节看不清时，整份报告最多补查一张高清图。</p>}
      {runModels.some(id => Object.values(workflowVision).some(check => check !== workflowVision["continuity.report"] && id.endsWith("（" + check.label + "）"))) &&
        <p>本次视觉模型会读取对应节点的参考图、首帧或视频按时间抽取的样本。</p>}
      {runModels.some(id => Object.values(workflowVision).some(check => id.endsWith("（" + check.label + "）"))) &&
        <p>视觉抽检超时、临时断网或返回空内容时，每组最多关闭推理重试一次。补查和重试可能单独计费。</p>}
      {qualityRepair && (nodesById.get(qualityRepair.target)?.artifact === "shot.video"
        ? <p>重新生成整条镜头视频，保留原片。生成和复核可能分别计费，其他时段也可能变化。</p>
        : <p>首帧返工将保留原图。支持参考图且有空位时会附上原图约束构图，否则仅用文字约束。启用视觉抽检时同时发送原图对比。</p>)}
      {runModels.includes(speechCloudModel) && <p>对白文本会发送给百炼语音服务。</p>}
      {runModels.includes(musicCloudModel) && <p>配乐提示词会发送给所选配乐服务。</p>}
      {needsPlanRefresh ? <p>请先更新画布计划。</p>
        : hasNodeRuns && <p>{blockedByRuns ? "请等待关联任务结束，或缩小运行范围。" : "可与其他节点并行运行。"}</p>}
      {start.error && <p className="form-error" role="alert">{start.error.message}</p>}
      <div className="form-actions"><Button type="button" variant="primary" onClick={() => start.mutate({
        scope: execution, fromDialog: true, quality: qualityRepair,
        confirmModelUse: !!qualityRepair?.companions || runModels.length > 0, onGenerated: previsConfirmation?.onGenerated, repair: pendingRepair,
      })} disabled={start.isPending || blockedByRuns || !!qualityRepair && (qualityRepair.companions?.some(q => !q.prompt.trim() || q.prompt.length > 5000) || !qualityRepair.prompt.trim() || qualityRepair.prompt.length > 5000 || (qualityRepair.region !== undefined && !validRegion(qualityRepair.region)))}>确认并运行</Button></div>
    </div>
  </Modal>;

  const referenceLibrary = series && seriesPickerNode && seriesPickerProduct && <SeriesAssetLibrary series={series} episode={code}
      onClose={() => setSeriesPickerNode(undefined)} pick={{
        kinds: (products[seriesPickerProduct].references ?? []).map(kind => ({
          referenceImage: "image", referenceVideo: "video", referenceAudio: "audio",
        } as const)[kind]),
        adoptType: ["scene.image", "prop.image"].includes(seriesPickerProduct) ? seriesPickerProduct : undefined,
        onAdopt: asset => {
          if ((asset.type !== seriesPickerProduct && asset.type !== "canvas.image") || !["scene.image", "prop.image"].includes(seriesPickerProduct)) return "产物类型不一致。";
          const file = /^\/v1\/workflow-media\/([a-f0-9]{32}\.png)$/.exec(asset.url ?? "")?.[1];
          if (!file || isNodeBusy(seriesPickerNode)) return "请核对素材，或等待本节点运行完成。";
          updateEdit(seriesPickerNode, current => ({
            ...current, referenceImage: undefined, referenceImages: [file], webReferenceSources: undefined,
            adoptReference: true, imageService: undefined, promptModel: undefined, vision: undefined, visionModel: undefined,
          }));
          setSeriesPickerNode(undefined);
        },
        selection: draft.edits[seriesPickerNode]?.seriesReferenceIds,
        selectionLimit: maxImageReferences - uploadedImages(draft.edits[seriesPickerNode]).length,
        onUse: asset => {
          if (!asset.url) return "素材文件不可用。";
          if (asset.kind === "image") {
            const message = attachImage(seriesPickerNode, asset.url);
            if (!message && !products[seriesPickerProduct].multipleImages) setSeriesPickerNode(undefined);
            return message;
          }
          const file = asset.url.slice("/v1/workflow-media/".length);
          updateEdit(seriesPickerNode, current => asset.kind === "video"
            ? { ...current, referenceVideo: file }
            : { ...current, referenceAudio: file });
          setSeriesPickerNode(undefined);
        },
        onToggleCharacter: seriesPickerProduct === "shot.image" ? asset => {
          updateEdit(seriesPickerNode, current => {
            const keys = current.seriesReferenceIds ?? [];
            const index = keys.indexOf(asset.id);
            return { ...current, adoptReference: undefined, seriesReferenceIds: index < 0
              ? [...keys, asset.id] : keys.filter(key => key !== asset.id),
              sourceText: index < 0 ? current.sourceText
                : removeImageMention(current.sourceText, uploadedImages(current).length + index + 1) };
          });
        } : undefined,
        onCharacter: seriesPickerProduct === "character.anchor_set" ? (asset, mode) => {
          updateEdit(seriesPickerNode, current => ({
            ...current, seriesAssetId: asset.id, adoptReference: undefined,
            seriesRevision: mode === "revise" ? "" : undefined,
            revisionModel: mode === "revise" ? current.revisionModel : undefined,
          }));
          setSeriesPickerNode(undefined);
        } : undefined,
      }} />;

  const webSearchTarget = webSearchNode ? nodesById.get(webSearchNode) : undefined;
  const webSearchProduct = webSearchTarget && products[webSearchTarget.artifact];
  const webSearchDialog = webSearchTarget && webSearchProduct?.webReferenceSearch && <WebReferenceSearch key={webSearchTarget.id}
    title={webSearchProduct.title} onClose={() => setWebSearchNode(undefined)}
    canAdd={!isNodeBusy(webSearchTarget.id) && (!webSearchProduct.multipleImages || uploadedImages(draft.edits[webSearchTarget.id]).length
      + (draft.edits[webSearchTarget.id]?.seriesReferenceIds?.length ?? 0) < maxImageReferences)}
    onUse={(frame, { title, url }) => attachImage(webSearchTarget.id, `/v1/workflow-media/${frame}`, { title, url })} />;

  const revisionChoices = imageServices
    .filter(model => model.multipartReferenceEdits && (!model.roles || model.roles.includes("character_designer")))
    .map(model => ({ ...model, id: model.id.slice(registryImagePrefix.length) }));
  const choicesFor = (artifact: string): Record<ModelField, CanvasModelChoice[]> => ({
    model: textModels, promptModel: textModels,
    imageService: imageServices.filter(model => model.id.startsWith("comfyui:") ? artifact === "shot.image"
      : !model.roles || model.roles.includes(products[artifact]?.provider)),
    videoModel: mediaModels.videoModel ?? [], voiceModel: mediaModels.voiceModel ?? [], musicModel: mediaModels.musicModel ?? [],
    visionModel: visionChoices(artifact, visionModels),
    revisionModel: revisionChoices,
  });
  const modelDefaults: Record<ModelField, string> = {
    model: node?.freeCreation ? "使用原文" : "本地规则", imageService: "默认出图模型", videoModel: "FFmpeg · 静帧运镜",
    voiceModel: "Breeze TTS", musicModel: "优先本地素材，缺失时用和弦垫音", visionModel: "关闭视觉抽检",
    revisionModel: revisionChoices.find(model => model.id === defaultRevisionModel)?.title ?? "选择改图模型",
    promptModel: "使用原提示词",
  };

  const editModels = (entry: EngineNode, patch: Partial<NodeEdit>) =>
    updateEdit(entry.id, current => ({ ...current, ...patch }));

  function acceptsPrompt(entry: EngineNode, current: NodeEdit) {
    const backend = current.videoModel ?? entry.params.videoModel;
    return entry.artifact !== "shot.video" || backend === "h3" || !!backend?.startsWith(registryVideoPrefix);
  }

  function hasCreativeModel(entry: EngineNode, current: NodeEdit) {
    const stopsNormalGen = isPureSeriesReuse(current) || current.seriesRevision !== undefined;
    return !entry.source && !stopsNormalGen &&
      (!current.referenceVideo || (current.videoModel ?? entry.params.videoModel)?.startsWith(registryVideoPrefix)) &&
      (!current.adoptReference || current.imageService) && current.adoptReference !== true && ["image", "video"].includes(entry.engine);
  }

  function renderModelPicker(entry: EngineNode, current: NodeEdit, field: ModelField) {
    const referenceOptimizer = field === "promptModel" && !!referenceVisionProducts[entry.artifact];
    const requiredVision = entry.artifact === "review.verdict" && field === "visionModel";
    const workflowCheck = field === "visionModel" ? workflowVisionFor(entry.artifact) : undefined;
    const label = referenceOptimizer ? referenceVisionLabel
      : requiredVision ? "审片 · VLM"
      : workflowCheck ? workflowCheck.label + " · VLM"
      : entry.artifact === "shot.video" && field === "imageService" ? "起始画面模型" : modelLabels[field];
    const uploadedVideo = field === "videoModel" && !!current.referenceVideo;
    const hasImages = field === "videoModel" && (uploadedImages(current).length > 0 ||
      current.inputMode !== "manual" && !!plan?.edges.some(edge => edge.to === entry.id && activeEdges.has(edge) && videoImages.has(edge.label ?? "")));
    const inputCount = field === "imageService" ? imageReferenceCount(entry.id, current, plan?.edges ?? [], activeEdges) : 0;
    const textVideo = field === "videoModel" && (current.videoInput ?? entry.params.videoInput) === "text";
    const usesVision = field === "visionModel" || referenceOptimizer && !!current.vision;
    const currentModel = usesVision
      ? (requiredVision || current.vision ? current.visionModel ?? defaultVisionModelId(entry.artifact) : "")
      : current[field] ?? (field === "videoModel" ? entry.params.videoModel : undefined) ?? "";
    const defaultTitle = textVideo ? "选择文生视频模型"
      : workflowCheck ? "关闭" + workflowCheck.label : uploadedVideo && hasImages ? "选择混合参考模型"
      : uploadedVideo ? "FFmpeg · 裁切上传视频" : modelDefaults[field];
    const available = choicesFor(entry.artifact);
    const imageReaders = referenceOptimizer ? available.visionModel : [];
    const imageReaderIds = new Set(imageReaders.map(choice => choice.id));
    const choices = (referenceOptimizer ? [
      ...imageReaders.map(choice => ({ ...choice, detail: "图文优化" })),
      ...available.promptModel.filter(choice => !imageReaderIds.has(choice.id)).map(choice => ({ ...choice, detail: "文字优化" })),
    ] : available[field].filter(choice =>
      choice.id.startsWith("comfyui:") ? choice.id === currentModel || inputCount <= (current.comfyInput === "layout"
        ? choice.layoutReferences ?? 0 : choice.maxImages ?? 1) :
      field !== "videoModel" || (choice.id.startsWith(registryVideoPrefix)
        ? choice.id === currentModel || videoSupportsInputs(choice.videoModes, !textVideo && hasImages, !textVideo && uploadedVideo)
        : !textVideo && !uploadedVideo)
    ).map(choice => ({
      ...choice,
      detail: choice.id.startsWith("comfyui:") ? ("ComfyUI · " + (choice.maxImages === 3 ? "最多 3 图 · 实验" : "单图") +
        (choice.width && choice.height ? " · " + choice.width + " × " + choice.height : "")) : field === "videoModel"
        ? videoModelGroups.filter(group => choice.videoModes?.includes(group.mode)).map(group => group.label).join(" / ")
        : undefined,
    })));
    const reasoning = usesVision ? {
      preset: "vision" as const, value: current.visionEffort ?? (visionDefaults[entry.artifact]?.[currentModel] as Effort | undefined),
      onChange: (effort?: Effort) => editModels(entry, { visionEffort: effort }),
    } : field === "promptModel" ? {
      preset: "creative" as const, value: current.promptEffort,
      onChange: (effort?: Effort) => editModels(entry, { promptEffort: effort }),
    } : field === "model" ? {
      preset: textPreset(entry.artifact), value: current.reasoningEffort,
      onChange: (effort?: Effort) => editModels(entry, { reasoningEffort: effort }),
    } : undefined;
    return <ModelMenu key={field} label={label} model={uploadedVideo && currentModel === "h3" ? "" : currentModel} disabled={isNodeBusy(entry.id)} vision={usesVision}
      choices={requiredVision || (uploadedVideo && current.motionReference) ? choices : [{ id: "", title: defaultTitle, provider: "默认" }, ...choices]} reasoning={reasoning}
      onChange={model => {
        const value = model || undefined;
        if (referenceOptimizer) {
          const readsImages = imageReaderIds.has(model);
          editModels(entry, { vision: readsImages || undefined, visionModel: readsImages ? value : undefined, checkConsistency: readsImages ? current.checkConsistency : undefined,
            promptModel: readsImages ? undefined : value, adoptReference: undefined });
        } else if (field === "visionModel")
          editModels(entry, { vision: value && !requiredVision ? true : undefined, visionModel: value });
        else if (field === "model" && !value)
          editModels(entry, { model: undefined, prompt: undefined, temperature: undefined, reasoningEffort: undefined, maxTokens: undefined });
        else if (field === "imageService")
          editModels(entry, { imageService: value, adoptReference: undefined,
            comfyInput: value?.startsWith("comfyui:") ? comfyMode(inputCount, current.comfyInput) : undefined,
            comfyStrength: value?.startsWith("comfyui:") ? current.comfyStrength : undefined });
        else if (field === "promptModel") editModels(entry, { promptModel: value, adoptReference: undefined });
        else if (field === "videoModel") editModels(entry, { videoModel: value, audioPolicy: undefined });
        else if (field === "voiceModel") editModels(entry, { voiceModel: value, voiceBindings: undefined });
        else editModels(entry, { [field]: value });
      }} />;
  }

  function renderModelPickers(entry: EngineNode, current: NodeEdit, fields: ModelField[], fixed?: string) {
    const primary = fields.filter(field => field !== "visionModel" && (entry.artifact !== "shot.video" || field !== "imageService"));
    if (hasCreativeModel(entry, current) && acceptsPrompt(entry, current)) primary.push("promptModel");
    if (fields.includes("visionModel") && !referenceVisionProducts[entry.artifact]) primary.push("visionModel");
    if (!primary.length && !fixed) return null;
    return <div className="engine-compact-models">
      {fixed && <span className="engine-fixed-model">{fixed}</span>}
      {primary.map(field => renderModelPicker(entry, current, field))}
    </div>;
  }

  function renderModelTuning(entry: EngineNode, current: NodeEdit, fields: ModelField[]) {
    const requiredVision = entry.artifact === "review.verdict";
    const referenceOptimizer = !!referenceVisionProducts[entry.artifact];
    const usesVision = fields.includes("visionModel") && (current.vision || requiredVision)
      && (!referenceOptimizer || hasCreativeModel(entry, current));
    const visionId = current.visionModel ?? defaultVisionModelId(entry.artifact);
    const visionEffort = current.visionEffort ?? (visionDefaults[entry.artifact]?.[visionId] as Effort | undefined);
    const nodeBusy = isNodeBusy(entry.id);
    return <>
      {fields.includes("model") && current.model && <ModelSampling model={current.model}
        label={modelLabels.model} preset={textPreset(entry.artifact)} disabled={nodeBusy} outputLimit
        value={{ temperature: current.temperature, effort: current.reasoningEffort, maxTokens: current.maxTokens }}
        onChange={(next: Tuning) => editModels(entry, { temperature: next.temperature, reasoningEffort: next.effort, maxTokens: next.maxTokens })} />}
      {entry.artifact === "shot.image" && !current.adoptReference && current.imageService?.startsWith("comfyui:") &&
        <ComfySettings edit={current} disabled={nodeBusy} update={patch => editModels(entry, patch)}
          storyboard={!entry.freeCreation && !!plan?.edges.some(e => e.to === entry.id && e.label === "shot.list" && activeEdges.has(e))}
          recipe={imageServices.find(item => item.id === current.imageService)}
          count={imageReferenceCount(entry.id, current, plan?.edges ?? [], activeEdges)} />}
      {entry.artifact === "shot.image" && !entry.freeCreation && !current.adoptReference && current.inputMode !== "manual"
        && plan?.edges.some(edge => edge.to === entry.id && edge.label === "shot.list") &&
        <FramingSettings edit={current} disabled={nodeBusy} vision={!!usesVision} update={patch => editModels(entry, patch)} />}
      {hasCreativeModel(entry, current) && acceptsPrompt(entry, current) && <GenerationSettings edit={current} disabled={nodeBusy}
        update={patch => editModels(entry, patch)} optimize={!!current.promptModel || (referenceOptimizer && !!usesVision)}
        audio={entry.engine === "video" && (current.videoModel ?? entry.params.videoModel)?.startsWith(registryVideoPrefix)
          ? !!mediaModels.videoModel?.find(row => row.id === (current.videoModel ?? entry.params.videoModel))?.nativeAudio : undefined} />}
      {usesVision && (!referenceOptimizer || current.promptStrategy !== "original" || current.checkConsistency) && <ModelSampling model={visionId}
        label={referenceOptimizer ? referenceVisionLabel : "VLM"} preset="vision" disabled={nodeBusy} value={{ temperature: current.visionTemperature, effort: visionEffort }}
        onChange={next => editModels(entry, { visionTemperature: next.temperature, visionEffort: next.effort })} />}
      {hasCreativeModel(entry, current) && acceptsPrompt(entry, current) && current.promptStrategy !== "original" && current.promptModel && !(referenceOptimizer && usesVision) && <ModelSampling model={current.promptModel}
        label={referenceOptimizer ? referenceVisionLabel : "创意提示词"} preset="creative" disabled={nodeBusy} value={{ temperature: current.promptTemperature, effort: current.promptEffort }}
        onChange={next => editModels(entry, { promptTemperature: next.temperature, promptEffort: next.effort })} />}

    </>;
  }

  const directorTools = <>
    {series && storyOpen && <StoryBookPanel key={series.key + id} series={series} board={id}
      request={draft.request} nodes={plan?.nodes ?? []} close={() => setStoryOpen(false)}
      updated={(impact,revision) => {
        setStoryRevision(revision);
        void client.invalidateQueries({queryKey:["engine-input-versions"]});
        const affected = impact.find(e => e.id === id);
        if (affected && plan) {
          const current = readLatestDraft();
          void readJson<Record<string, string>>("/v1/engine-input-versions", {
            method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(workflowInputs(current))
          }).then(versions => setDraft(prev => {
            if (prev !== current) return prev;
            const results = {...prev.results};
            for (const [key, row] of Object.entries(results)) {
              if (row.inputVersion && versions[key] && row.inputVersion !== versions[key])
                results[key] = {...row,needsUpdate:true};
            }
            return {...prev, results};
          })).catch(() => setNodeRunError("无法核对作品资料版本，请刷新画布。"));
        }
      }}
      locate={(target, rerun) => {
        setStoryOpen(false); showrunner?.openCanvas(true);
        setSelected(target); setDirectorFocus({ id: target });
        if (rerun && plan) confirm(target,false,true,false,{skipAutoRun:true});
      }} />}
    {showrunner && <DirectorDrawer key={id} onStory={series ? () => setStoryOpen(true) : undefined} host={showrunner.host} open={showrunner.open && !scriptPlanning} onClose={showrunner.onClose}
      view={showrunner.view} onToggleView={showrunner.onToggleView} onExpression={showrunner.onExpression}
      title={title} code={code} conversationId={id} nodes={directorNodes} edits={draft.edits} results={{ ...draft.results, ...liveResults }}
      scope={directorScope} onScope={series ? setDirectorScope : undefined}
      season={season} canvasProjects={showrunner.canvasProjects} surfaceCanvasId={showrunner.surfaceCanvasId} onChooseCanvas={showrunner.onChooseCanvas}
      activeNodes={runningNodeIds} busy={planBusy} runBlocked={runBlocked} runHistory={draft.runHistory}
      onEditorBrief={editorTool === "jianying" || editorTool === "openfilm" && editor.film?.mode === "desktop" ? (brief, task) => {
        showrunner.openCanvas(false);
        launchEditor(editorTool, id, undefined, brief, task);
      } : undefined}
      context={directorContext} onApply={applyDirectorChange} selectedId={directorSelection}
      autoRun={autoRun} onAutoRunChange={toggleAutoRun} onPreviewNodes={setDirectorPreviewNodes} onCrewLines={setCrewLines}
      replanNotice={replanNotice} onContinueWorkflow={() => {
        const target = replanNotice?.target;
        setReplanNotice(undefined);
        if (plan) confirm(target);
      }}
      picking={!!directorPick} onPickNode={pick => {
        setDirectorPick(() => pick);
        if (pick) showrunner.openCanvas(true);
      }}
      mentionRef={directorMention} onMentionActive={setDirectorMentionActive}
      onOpenNode={target => {
        if (!nodesById.has(target)) return;
        showrunner.openCanvas(true);
        setSelected(target); setNodeTool({ id: target, tool: "parameters" }); setScriptEdit(undefined);
        setDirectorFocus({ id: target });
      }}
      onImportScript={(text, options) => {
        if (options?.seriesMode && text) {
          setSeriesImportDraft({ openId: Date.now(), script: text });
        } else {
          setSeriesImportDraft(undefined);
          setForm(current => text ? { ...current, script: text } : current);
        }
        setScriptPlanning(true);
      }} />}
    {showrunner && <ShowrunnerDialog projectId={series?.key} open={planning} onClose={() => setScriptPlanning(false)}
      request={form} onChange={setForm} pending={preview.isPending} running={running} seriesDraft={seriesImportDraft}
      videoModels={mediaModels.videoModel}
      error={preview.error?.message} replacing={draft.request?.manual}
      onCreateEpisodes={showrunner.createEpisodes} seriesPending={showrunner.seriesPending} seriesError={showrunner.seriesError}
      seriesDestination={<p>{series ? `分集将添加到「${series.title} / ${series.season?.title ?? "第一季"}」` : "分集将创建新作品和第一季"}</p>}
      onSubmit={request => {
        const previous = draft.request;
        const selectedProducts = plannedProducts(request);
        const previousProducts = plannedProducts(previous);
        if (previous?.shotMode === "storyboard" && previous.episodeId === request.episodeId &&
            previousProducts.length === selectedProducts.length && previousProducts.every(product => selectedProducts.includes(product))) {
          request = { ...previous, ...request, shotLayoutBasis: previous.shotLayoutBasis ?? plan?.storyboardBasis };
        }
        if (series) request = { ...request, sceneContinuity: true,
          sceneVersions: request.sceneVersions ?? seriesAssetCatalog.data?.sceneVersions };
        preview.mutate({ request }, { onSuccess: () => { setScriptPlanning(false); showrunner.openCanvas(false); } });
      }} />}
  </>;

  if (!visible) return <>{directorTools}</>;
  if (editing && !editor.ready) return <>{directorTools}<main style={{ margin: "20vh auto", textAlign: "center" }}>
    {editor.pending ? "正在检查剪辑插件…" : <>请前往 <a href="/settings">设置 · 外置服务</a> 启用剪辑插件。<EditingBackendSelect editor={editor}/></>}
  </main></>;
  if (editing) return <>{directorTools}{renderTimeline()}</>;
  let externalPanel: ReactNode;
  if (previs || (external?.tool === "blender" && external.episode === id)) {
    if (!blenderPlugin.data?.enabled) return <>{directorTools}<main style={{ margin: "20vh auto", textAlign: "center" }}>
      {blenderPlugin.isPending ? "正在检查白模插件…" : <>白模预演未启用。请前往 <a href="/settings?plugin=blender">设置 · 外置服务</a> 启用 Blender 插件。</>}
    </main></>;
    const shotNode = layoutNode ? plan?.edges.find(edge => edge.to === layoutNode.id && nodesById.get(edge.from)?.artifact === "shot.list")?.from : undefined;
    const layoutResult = layoutNode && (liveResults?.[layoutNode.id] ?? draft.results[layoutNode.id]);
    const shotsResult = shotNode ? (liveResults?.[shotNode] ?? draft.results[shotNode]) : undefined;
    const shotOptions = (shotsResult?.value as { shots?: { shotId?: string; description?: string }[] } | undefined)?.shots;
    const savedSession = layoutNode && draft.previsSessions?.[layoutNode.id];
    const layouts = layoutResult?.status === "ready" ? previsLayouts(layoutResult) : savedSession?.layouts ?? [];
    const streamed = layoutNode && streamRunId && previsEvents?.runId === streamRunId ? previsEvents.nodes[layoutNode.id] : undefined;
    const creatingLayout = !!layoutNode && (isNodeBusy(layoutNode.id) || !!streamed);
    const basis = layoutResult?.status === "ready" ? JSON.stringify(layouts) : savedSession?.basis ?? "[]";
    const layoutEdit = (layoutNode ? draft.edits[layoutNode.id] : undefined) ?? {};
    const updateLayoutModel = (patch: Partial<NodeEdit>) => {
      if (layoutNode) updateEdit(layoutNode.id, entry => ({ ...entry, ...patch }));
    };
    const canvasReferences = canvasPicker ? board.items.flatMap(item => {
      if (item.id === canvasPicker.nodeId) return [];
      const image = canvasImage(item.id);
      return image && /^\/v1\/workflow-media\/[a-f0-9]{32}\.png$/.test(image) ? [{ item, image }] : [];
    }) : [];
    const updateSession = (change: (previous?: PrevisSession) => PrevisSession | undefined) => {
      if (!layoutNode) return;
      setDraft(previous => {
        if (!previous.plan?.nodes.some(node => node.id === layoutNode.id && node.artifact === "previs.layouts")) return previous;
        const current = previous.previsSessions?.[layoutNode.id];
        const next = change(current?.basis === basis ? current : undefined);
        const sessions = { ...previous.previsSessions };
        if (next) sessions[layoutNode.id] = next;
        else delete sessions[layoutNode.id];
        if (JSON.stringify(current?.edits ?? {}) === JSON.stringify(next?.edits ?? {})) return { ...previous, previsSessions: sessions };
        const affected = new Set<string>();
        for (const edge of plan?.edges ?? []) {
          if (edge.from !== layoutNode.id || previous.edits[edge.to]?.referenceVideo) continue;
          const consumer = nodesById.get(edge.to);
          const shotId = consumer?.shotIdentity?.id ?? shotOptions?.[(consumer?.params.shotNumber ?? 1) - 1]?.shotId;
          if (shotId && JSON.stringify(current?.edits[shotId]) === JSON.stringify(next?.edits[shotId])) continue;
          for (const downstream of affectedNodes(plan!, edge.to)) affected.add(downstream);
        }
        return { ...previous, previsSessions: sessions,
          results: markResults(previous.results, affected) };
      });
    };
    if (!previs) {
      externalPanel = <DirectBlender key={external?.key} workspaceId={id} basis={basis} layouts={layouts}
        node={layoutNode?.id} session={savedSession?.basis === basis ? savedSession : undefined}
        busy={creatingLayout} error={layoutResult?.error || start.error?.message}
        assetSource={series && { seriesKey: series.key, episode: code }}
        onGenerate={() => { if (layoutNode) generatePrevis(layoutNode.id, () => {}); }}
        updateSession={updateSession} onClose={() => setExternal(undefined)}
        onInternal={() => openWorkspaceLocation(withOpenDirector(workspacePrevisHref(canvasHref, layoutNode?.id)))} />;
    } else
    return <>
      {directorTools}
      <PrevisPage key={layoutNode?.id} heading={canvasHeading} node={layoutNode?.title}
        workspaceId={id} series={series} assetSource={series && { seriesKey: series.key, episode: code }}
        references={[
          ...(plan?.nodes.flatMap(entry => {
            const data = (liveResults?.[entry.id] ?? draft.results[entry.id])?.value as { primaryImage?: string } | undefined;
            const image = entry.artifact === "scene.image" && (data?.primaryImage ?? canvasImage(entry.id));
            return image ? [{ url: image, label: entry.title }] : [];
          }) ?? []),
          ...uploadedImages(layoutEdit).map((image, index) => ({ url: "/v1/workflow-media/" + image, label: `节点参考图 ${index + 1}` })),
        ]}
        initialShot={previs.shotId ?? undefined}
        nodes={layoutNodes} nodeId={layoutNode?.id} onSelectNode={id => replaceWorkspaceLocation(withOpenDirector(workspacePrevisHref(canvasHref, id)))}
        basis={basis} layouts={layouts} session={savedSession?.basis === basis ? savedSession : undefined}
        generating={creatingLayout} live={streamed} stage={run.data?.stage}
        shotOptions={shotOptions} running={runBlocked({ target: layoutNode?.id, reuseInputs: true })}
        hasShotInput={!!(layoutNode && (shotNode && draft.edits[layoutNode.id]?.inputMode !== "manual" ||
          draft.edits[layoutNode.id]?.sourceText?.trim() || draft.edits[layoutNode.id]?.referenceImage))}
        inputs={layoutNode && inputPanel(layoutNode)}
        modelPickers={layoutNode && renderModelPickers(layoutNode, layoutEdit, ["model", "visionModel"])}
        modelParameters={layoutNode && <>
          {renderModelTuning(layoutNode, layoutEdit, ["model", "visionModel"])}
          {layoutEdit.model && <label className="engine-field">模型专用指令
            <textarea rows={3} maxLength={5000} className="engine-prompt" disabled={isNodeBusy(layoutNode.id)}
              value={layoutEdit.prompt ?? layoutNode.params.prompt ?? ""}
              onChange={event => updateLayoutModel({ prompt: event.target.value })} />
          </label>}
        </>}
        adding={preview.isPending}
        error={start.error?.message || layoutResult?.error || preview.error?.message || run.error?.message || run.data?.error || assetWarning || storageError}
        onGenerate={onGenerated => { if (layoutNode) generatePrevis(layoutNode.id, onGenerated); }}
        onAddNode={() => {
          const request = draft.request;
          if (request?.shotMode === "storyboard" && !request.manual && !layoutNodes.length) {
            const products = new Set([...plannedProducts(request), "previs.layouts"]);
            preview.mutate({ request: { ...request, products: Array.from(products) } });
            return;
          }
          const shotList = plan?.nodes.find(entry => entry.artifact === "shot.list");
          createNode("previs.layouts", { x: Math.max(80, ...(plan?.nodes.map(entry => entry.position.x + 400) ?? [])), y: shotList?.position.y ?? 90 });
        }}
        updateSession={updateSession} />
      {referenceLibrary}
      {webSearchDialog}
      {canvasPicker && <Modal open onOpenChange={open => { if (!open) setCanvasPicker(undefined); }}
        title="从画布选择参考图" className="series-library-dialog">
        <div className="series-library-body">
          {canvasPicker.error && <p className="form-error" role="alert">{canvasPicker.error}</p>}
          {canvasReferences.length ? <ul className="series-library-grid">
            {canvasReferences.map(({ item, image }) => <li className="series-library-card" key={item.id}>
              <div className="series-library-image"><img src={image} alt="" loading="lazy" /></div>
              <div className="series-library-card-details">
                <Button type="button" onClick={() => chooseCanvasImage(item.id)}>{item.title}</Button>
              </div>
            </li>)}
          </ul> : <p className="series-library-empty">当前画布还没有可选的图片产物。</p>}
        </div>
      </Modal>}
      {runDialog}
    </>;
  }

  if (external?.tool === "choose-editor" && external.episode === id) {
    externalPanel = <Dock title="本项目的剪辑工具" onClose={() => setExternal(undefined)}>
      <EditingBackendSelect editor={editor}/>
      <button disabled={!editor.ready} onClick={() => launchEditor(editorTool, id, external.node)}>打开剪辑师</button>
    </Dock>;
  }
  if (editor.ready && external?.episode === id && external.tool === editorTool &&
      (external.tool === "openfilm" || external.tool === "jianying")) {
    const master = plan?.nodes.find(n => n.id === external.node && n.artifact === "episode.master")
      ?? plan?.nodes.find(n => n.artifact === "episode.master");
    const tid = master?.id ?? "";
    const saved = draft.edits[tid]?.timelineEdit;
    const origin = draft.filmOrigins?.[tid];
    const linked = origin && origin.timeline === JSON.stringify(saved) ? origin : undefined;
    const sourceMaster = linked?.master ?? tid;
    const related = new Set([sourceMaster]);
    const queue = [sourceMaster];
    while (queue.length) {
      const target = queue.pop();
      for (const edge of plan?.edges ?? []) {
        if (edge.to !== target || related.has(edge.from) || !activeEdges.has(edge)) continue;
        related.add(edge.from); queue.push(edge.from);
      }
    }
    function excerpt(type: "script.final" | "shot.list", field: "scenes" | "shots", keys: string[]) {
      const matches = (plan?.nodes ?? []).filter(n => n.artifact === type && (!sourceMaster || related.has(n.id)));
      if (matches.length !== 1) return "";
      const nid = matches[0].id;
      const entry = liveResults?.[nid] ?? draft.results[nid];
      if (entry?.status !== "ready" || entry.needsUpdate) return "";
      const rows = (entry.value as Record<string, unknown> | undefined)?.[field];
      if (!Array.isArray(rows)) return "";
      return rows.slice(0, 64).map(row => keys.map(k => row?.[k])
        .filter(v => typeof v === "string" || typeof v === "number").join(" · ").slice(0, 360))
        .filter(Boolean).join("\n").slice(0, 3000);
    }
    const importDraft = async (timelineEdit: TimelineEdit, project?: string, revision?: string) => {
      const uid = crypto.randomUUID();
      const target = "episode.master:manual-" + uid;
      const request = draft.request ?? { ...form, script: "", manual: true };
      const x = Math.max(80, ...(plan?.nodes.map(n => n.position.x + 400) ?? []));
      await preview.mutateAsync({ request: { ...request, additions: [...(request.additions ?? []),
        { id: uid, artifact: "episode.master", position: { x, y: 90 } }] }, select: target, created: true,
        directorEdits: { [target]: { inputMode: "manual", timelineEdit,
          referenceVideo: timelineEdit.clips[0].source.split("/").pop() } } });
      setDraft(prev => ({ ...prev, filmOrigins: project && revision ? { ...prev.filmOrigins,
        [target]: { master: sourceMaster, project, revision, timeline: JSON.stringify(timelineEdit) } } : prev.filmOrigins,
        artifactNames: { ...prev.artifactNames, [target]: {
          "episode.master": project ? "OpenFilm 剪辑草稿" : "剪映剪辑草稿" } } }));
    };
    const scope = JSON.stringify([series?.key, id, sourceMaster]);
    externalPanel = external.tool === "jianying" ? <JianyingDock key={external.key} scope={scope} saved={saved}
      sources={timelineSources(tid)} blocked={structureBusy} brief={external.brief} editorTask={external.editorTask}
      onClose={() => setExternal(undefined)} onImport={importDraft}
      onInternal={() => openWorkspaceLocation(withOpenDirector(workspaceEditingHref(canvasHref, tid || undefined)))} />
      : <OpenFilmDock key={external.key} cliOnly={editor.film?.mode === "cli"} scope={scope}
      editor={{ brief: external.brief, editorTask: external.editorTask, models: visionModels.editor ?? [], reviewers: visionModels.verdict ?? [],
        workflow: plan && draft.request ? workflowInputs(draft) : undefined,
        retake: (nodeId, reason) => {
          queueRetake(id, nodeId, reason);
          setExternal(undefined);
          openWorkspaceLocation(workspaceDirectorHref(canvasHref));
        },
        script: excerpt("script.final", "scenes", ["sceneId", "heading", "text", "location", "action", "description", "summary"]),
        shots: excerpt("shot.list", "shots", ["shotId", "sceneId", "description", "action", "durationSec"]) }}
      origin={linked} saved={saved} sources={timelineSources(tid)}
      onClose={() => setExternal(undefined)} blocked={structureBusy}
      onInternal={() => openWorkspaceLocation(withOpenDirector(workspaceEditingHref(canvasHref, tid || undefined)))}
      onImport={importDraft} />;
  }

  const modelChoices = choicesFor(node?.artifact ?? "");
  const activeTool = nodeTool?.id === selected ? nodeTool?.tool : undefined;
  const downloadUrl = item?.media?.video || item?.media?.image || item?.workflowAudio;
  const isCharacterReference = node?.artifact === "character.anchor_set";
  const characterDownloadUrl = isCharacterReference && result?.status === "ready" ? downloadUrl : undefined;
  const continuity = node?.artifact === "continuity.report" ? result?.value as { pairs?: ContinuityPair[]; aroundShotId?: string } : undefined;
  const characterReference = isCharacterReference && (!edit.seriesAssetId || edit.seriesRevision !== undefined)
    ? result?.value as CharacterReference | undefined : undefined;
  const registerableCharacter = series && result?.status === "ready" && characterReference?.image && characterReference.sheet?.name
    ? characterReference : undefined;
  const referencePrompt = referenceVisionProducts[node?.artifact ?? ""]
    ? (result?.value as { referencePrompt?: ReferencePromptDetails } | undefined)?.referencePrompt : undefined;
  const referencePromptTitle = referencePrompt && `提示词优化 · ${referencePrompt.mode === "text" ? "文字" : "图文"} · ${
    modelChoices.visionModel.find(choice => choice.id === referencePrompt.model)?.title ?? referencePrompt.model}`;
  const referencePromptText = referencePrompt && <>
    {referencePrompt.fallbackReason && <small>{referencePrompt.fallbackReason}，已按文字优化。</small>}
    <p style={{ whiteSpace: "pre-wrap" }}>
      {referencePrompt.optimizedPrompt || referencePrompt.details || "没有可补充的细节，已按原提示词出图。"}
    </p>
  </>;
  const consistencyReview = (result?.value as { consistencyReview?: VisualReview } | undefined)?.consistencyReview;
  const visualReview = (result?.value as { visualReview?: VisualReview } | undefined)?.visualReview;
  const reviewForRepair = [visualReview, consistencyReview].find(report => report && report.priority?.level !== "verify" &&
    (report.verdict === "revise" || report.verdict === "reject") &&
    report.findings.length && !report.findings.some(item => item.severity === "uncertain") &&
    (report.findings.length === 1 || !report.findings.every(item => item.severity === "minor")));
  const repairable = !!(node && result?.mediaRevision && result.status === "ready" && !result.needsUpdate &&
    canPrompt && !edit.mediaRevision && !edit.adoptReference && edit.seriesRevision === undefined &&
    (result.repairAttempt ?? 0) < 2);
  function requestRepair(report: VisualReview, index?: number, group?: number[]) {
    if (!node || !result?.mediaRevision || !repairable) return;
    const single = index ?? (report.findings.length === 1 ? 0 : undefined);
    const subset = group ? { ...report, findings: group.map(i => report.findings[i]) } : report;
    const correction = result.videoGuidance?.find(h => h.route === "retake" && h.index === single)?.instruction;
    if (node.artifact === "shot.video" && (!correction || single === undefined || group || result.lastAttempt)) return;
    const prompt = repairPrompt(edit.prompt ?? node.params.prompt, subset, single, true, correction);
    const asset = result.value as { image?: string; frameSource?: string };
    const image = single !== undefined && node.artifact === "shot.image" &&
      (!asset?.frameSource || asset.frameSource === "generated") &&
      /^\/v1\/workflow-media\/[a-f0-9]{32}\.png$/.test(asset?.image ?? "") ? asset.image : undefined;
    confirm(node.id, false, true, true, { skipAutoRun: true });
    setQualityRepair({ target: node.id, source: result.mediaRevision, attempt: (result.repairAttempt ?? 0) + 1, prompt,
      image, suggestion: single === undefined ? undefined : report.findings[single]?.region,
      region: image && single !== undefined ? report.findings[single]?.region : undefined,
      finding: group ? {report: "visualReview", index: group} : single === undefined ? undefined : {
        report: report === consistencyReview ? "consistencyReview" : "visualReview", index: single,
      } });
  }
  function repairSelection(indices: number[]) {
    if (!node || !visualReview || !repairable || selectedBusy || structureLocked(node.id) ||
        readLatestDraft().results[node.id]?.mediaRevision !== result?.mediaRevision) return;
    setVersionsTarget(undefined);
    requestRepair(visualReview, indices.length === 1 ? indices[0] : undefined, indices.length > 1 ? indices : undefined);
  }
  function boundaryRepair(pair: ContinuityPair, pairIndex: number, findingIndex: number): QualityRepair | undefined {
    const visual = pair.visual;
    const finding = visual?.findings[findingIndex];
    const id = finding?.targetNodeId;
    const runId = result?.runId;
    if (!node || !visual || !finding || !id || !finding.shotNumber || !runId) return;
    const target = nodesById.get(id);
    const row = draft.results[id];
    const source = row?.mediaRevision;
    const options = draft.edits[id];
    const field = visual.mode === "frames" ? "image" : "video";
    const media = row?.value as { image?: string; video?: string } | undefined;
    if (!target || !source || row.status !== "ready" || row.needsUpdate || result?.needsUpdate ||
        media?.[field] !== finding.sourceMedia) return;
    if ((row.repairAttempt ?? 0) >= 2) return;
    if (options?.mediaRevision || options?.adoptReference || options?.seriesRevision !== undefined ||
        !editorFields(target, options).canPrompt) return;
    const sample = "第 " + finding.shotNumber + " 镜 · " + finding.subject;
    const prompt = repairPrompt(options?.prompt ?? target.params.prompt, {
      model: visual.model, verdict: "revise", findings: [{ ...finding, sample }],
    }, 0, true);
    return { target: id, source, prompt, shotNumber: finding.shotNumber, attempt: (row.repairAttempt ?? 0) + 1,
      boundary: { reportId: node.id, runId, pairIndex, findingIndex } };
  }
  function boundaryAction(pair: ContinuityPair, pairIndex: number, findingIndex: number) {
    const q = boundaryRepair(pair, pairIndex, findingIndex);
    if (!q) {
      const target = pair.visual?.findings[findingIndex].targetNodeId;
      if (!target) return null;
      return <small>{(draft.results[target]?.repairAttempt ?? 0) >= 2 ? "已返工两次，请人工检查" : "请先核对生成方式、固定版本和报告状态"}</small>;
    }
    return <Button type="button" variant="ghost" disabled={selectedBusy || structureLocked(q.target)}
      onClick={() => {
        confirm(q.target, false, true, true, { skipAutoRun: true });
        setQualityRepair(q);
      }}>返工第 {q.shotNumber} 镜{pair.visual?.mode === "frames" ? "首帧" : "视频"}</Button>;
  }
  const groupedRepairs = openingGroups(continuity?.pairs ?? []).map(group => {
    const items = group.map(({ pair, pairIndex, findingIndex }) => boundaryRepair(pair, pairIndex, findingIndex));
    if (!items.every((q): q is QualityRepair => !!q)) return null;
    const [first, ...companions] = items;
    const ref = group[0];
    const finding = ref.pair.visual!.findings[ref.findingIndex];
    const scope = { onlyTargets: items.map(q => q.target), force: true, reuseInputs: true };
    return <div className="engine-continuity-issue" key={ref.pairIndex + "-" + ref.findingIndex}>
      <strong>{finding.subject} · {finding.expected}</strong>
      <Button type="button" variant="ghost" disabled={selectedBusy || runBlocked(scope) || items.some(q => structureLocked(q.target))}
        onClick={() => {
          confirm(first.target, false, true, true, { skipAutoRun: true });
          setExecution(scope);
          setQualityRepair({ ...first, companions });
        }}>合并返工第 {items.map(q => q.shotNumber).join("、")} 镜</Button>
    </div>;
  });
  const mediaActions = node && mediaProducts.has(node.artifact) && <div className="mv-actions">
    <Button type="button" variant="ghost" onClick={() => setVersionsTarget(node.id)}>版本与对比</Button>
    {edit.mediaRevision ? <>
      <small>{result?.keptAfterRepair ? "已保留抽检更好的旧版，新图可在版本对比中查看" : "已固定版本，下游直接使用"}</small>
      <Button type="button" disabled={structureLocked(node.id)}
        onClick={() => updateEdit(node.id, old => ({ ...old, mediaRevision: undefined }))}>恢复生成</Button>
    </> : node?.artifact !== "shot.video" && reviewForRepair && !reviewForRepair.contract && result?.mediaRevision && !result.needsUpdate && canPrompt &&
      ((result.repairAttempt ?? 0) >= 2 ? <small>已返工两次，请人工检查素材与描述</small> :
        repairable && <Button type="button" disabled={structureLocked(node.id) || selectedBusy}
          onClick={() => requestRepair(reviewForRepair)}>按抽检意见返工</Button>)}
  </div>;
  const referenceLayouts = node?.artifact === "previs.layouts" ? previsLayouts(result).filter(layout => layout.referenceLayout) : [];
  const sceneReference = node?.artifact === "scene.image" ? result?.value as { primaryImage?: string; topView?: string } | undefined : undefined;
  const frameCharacters = node?.artifact === "shot.image" ? (result?.value as {
    seriesCharacters?: { assetId: string; name: string; label: string }[];
  })?.seriesCharacters : undefined;
  const resultPreview = item && result?.status === "ready" && <div className="engine-result">
    {groupedRepairs}
    {continuity && !continuity.pairs?.length && <p>连接镜头表和对应首帧，开启视觉检查可逐镜核对开场。连续镜头还可检查衔接。</p>}
    {continuity?.pairs?.length ? <ol className="workflow-result-rows engine-continuity-pairs">
      {continuity.pairs.map((pair, pairIndex) => <li key={pair.shotIds.join("/")}>
        <div className="workflow-result-row-heading">
          <strong>第 {pair.shotNumbers.join(pair.openingOnly ? "、" : " → ")} 镜{pair.openingOnly ? " · 分镜核验" : ""}</strong><span>{checkLabels[pair.status]}</span>
        </div>
        <p>{pair.reason}</p>
        {pair.visionRecovery?.some(item => item.retried) && <small>视觉核验已关闭推理重试一次</small>}
        {pair.detailReview && <small>第 {pair.detailReview.shotNumber} 镜 · 高清补查{pair.detailReview.status === "checked" ? "完成" : "仍待核实"}</small>}
        {!!pair.evidence.length && <div className="engine-continuity-evidence">
          {pair.evidence.map(sample => <figure key={sample.label}>
            <a href={sample.image} target="_blank" rel="noreferrer"><img src={sample.image} alt={sample.label} loading="lazy" /></a>
            <figcaption>{sample.label} · {sample.seconds} 秒</figcaption>
          </figure>)}
        </div>}
        {pair.visual && <small>场记 · {pair.openingOnly ? "仅核对开场" : pair.visual.mode === "frames" ? "首帧对比" : "视频接点"} · {pair.visual.model}
          {pair.visual.boundaryStatus && " · 跨镜" + checkLabels[pair.visual.boundaryStatus]}
          {pair.visual.reason !== pair.reason && " · " + pair.visual.reason}</small>}
        {!!pair.visual?.checks?.length && <details>
          <summary>分镜开场 · {pair.visual.checks.filter(c => c.verdict === "match").length} / {pair.visual.checks.length} 项符合</summary>
          {pair.visual.checks.map((check, i) => <p key={i}>第 {check.shotNumber} 镜 · {check.expected} ·
            {({ match: "符合", mismatch: "不符", unknown: "待核实" })[check.verdict]}{check.observed && " · " + check.observed}</p>)}
        </details>}
        {pair.visual?.findings.map((finding, index) => <div key={index} className="engine-continuity-issue">
          <strong>{finding.shotNumber && "第 " + finding.shotNumber + " 镜 · "}{severityLabel({ ...finding, sample: "" })}{categories[finding.category ?? ""]} · {finding.subject}</strong>
          <p>{finding.problem}</p>
          <p>{finding.suggestion}</p>
          {boundaryAction(pair, pairIndex, index)}
        </div>)}
        {pair.deferred && node && edit.vision && (pair.openingOnly ? pair.shotIds : pair.shotIds.slice(-1)).map(shotId => {
          const number = pair.shotNumbers[pair.shotIds.indexOf(shotId)];
          return <Button key={shotId} type="button" variant="ghost" disabled={selectedBusy}
            onClick={() => recheckContinuity({ report: node.id, shotId, number })}>复核第 {number} 镜</Button>;
        })}
        {pair.issues.map(issue => <div key={issue.shotId + issue.expected.propId + issue.kind} className="engine-continuity-issue">
          <p>第 {issue.shotNumber} 镜 · {issueLabels[issue.kind]}。预期 {issue.expected.character}{handNames[issue.expected.hand]}持{issue.expected.prop}，{issue.kind === "plan" ? "分镜写为" : "画面显示"} {issue.actual.character}{handNames[issue.actual.hand]}持{issue.actual.prop}。</p>
          {(issue.canApply || issue.targetNodeId) && node && <Button type="button" variant="ghost" disabled={planBusy}
            onClick={() => repairContinuity(node.id, issue)}>{issue.canApply ? "修正开场持物并重跑" : "前往返工节点"}</Button>}
        </div>)}
      </li>)}
    </ol> : editableScript === undefined && <WorkflowProductPreview item={item} result={result} mediaOnCanvas />}
    {downloadUrl && !isCharacterReference && <a className="engine-result-download" href={downloadUrl} download><Download size={13} />下载产物</a>}
    {sceneReference?.topView && <div className="engine-reference-uploads">
      {sceneReference.primaryImage && <a className="engine-result-download" href={sceneReference.primaryImage} download><Download size={13} />原图 A</a>}
      <a className="engine-result-download" href={sceneReference.topView} download><Download size={13} />俯视图 B</a>
    </div>}
    {!!frameCharacters?.length && <small>系列定妆 · {frameCharacters.map(actor => `${actor.name}（${actor.label}）`).join("、")}</small>}
    {referencePrompt && (isCharacterReference ? <div className="engine-reference-prompt">
      <strong>{referencePromptTitle}</strong>{referencePromptText}
    </div> : <details>
      <summary>{referencePromptTitle}</summary>{referencePromptText}
    </details>)}
    {(!!referencePrompt?.evidence?.length || !!referencePrompt?.optimizedPrompt) && <details>
      <summary>视觉证据</summary>
      <p style={{ whiteSpace: "pre-wrap" }}>{referencePrompt.details}</p>
      {!!referencePrompt.evidence?.length && <ul>{referencePrompt.evidence.map(row => <li key={row.image}>图片 {row.image} · {row.details}</li>)}</ul>}
    </details>}
    {result.repairCheck && <small>返工复核 · {repairLabel(result.repairCheck)}</small>}
    {node?.artifact === "shot.video" && !!result.videoGuidance?.length && <VideoRepair
      key={result.mediaRevision ?? result.runId} hints={result.videoGuidance} report={visualReview}
      video={workflowClip(result)?.video}
      reviewReady={!!edit.vision && (edit.visionModel ?? defaultVisionModelId(node.artifact)) === visualReview?.model}
      onRepair={visualReview && repairable && !node.pairedShot && !result.lastAttempt && !selectedBusy && !structureLocked(node.id)
        ? index => requestRepair(visualReview, index) : undefined}
      locate={Object.fromEntries([...activeEdges].filter(e => e.to === node.id && ["shot.list", "shot.image"].includes(e.label ?? ""))
        .map(e => [e.label === "shot.list" ? "storyboard" : "reference", () => setDirectorFocus({ id: e.from })]))} />}
    <GenerationDetails value={result.value} />
    {Object.entries((result.value as { voiceVersions?: Record<string, number> } | undefined)?.voiceVersions ?? {})
      .map(([name, version]) => <small key={name}>{name} · 声线 v{version}</small>)}
    {[consistencyReview, visualReview].map((visualReview, index) => visualReview && <details key={index}
      open={visualReview.verdict !== "pass" && !(index === 1 && result.videoGuidance?.some(h => h.index !== undefined))}>
      <summary>{index === 0 ? "跨集一致性" : "视觉抽检"} · {reviewLabel(visualReview)} · {modelChoices.visionModel.find(model => model.id === visualReview.model)?.title ?? visualReview.model}</summary>
      {visualReview.priority && visualReview.priority.level !== "clear" && !visualReview.priority.assessment?.advisories &&
        !visualReview.priority.assessment?.blockers && <strong>{visualReview.priority.label}</strong>}
      {visualReview.error && !visualReview.priority?.assessment?.advisories && <p>{visualReview.error}</p>}
      {visualReview.visionRecovery?.some(item => item.retried) && <small>视觉核验已关闭推理重试一次</small>}
      {visualReview.preservation && <p>对比返工原图 · {preservationLabel(visualReview.preservation)}<br />{visualReview.preservation.reason}</p>}
      {!!visualReview.samples?.length && <small>核对样本 · {visualReview.samples.join("、")}</small>}
      {index === 1 && node?.artifact === "shot.image" && visualReview.inputs?.images[0] && (visualReview.findings.length > 0 || !!visualReview.priority?.assessment?.rating || !!visualReview.cropObservations?.length)
        ? <FrameInspection key={result.mediaRevision} image={(result.value as {image:string}).image} report={visualReview}
            onRepair={repairable && !structureLocked(node.id) && !selectedBusy ? repairSelection : undefined}
            onKeep={undefined} />
        : !!visualReview.findings.length && <ul>
        {visualReview.findings.map(({ sample, problem, suggestion, category, evidenceFrames, evidence }, index) =>
          <li key={index}><strong>{severityLabel(visualReview.findings[index])}{category && categories[category] && categories[category] + " · "}{sample}</strong> · {problem}{suggestion ? "。修改建议：" + suggestion : ""}
            {evidenceFrames && <small>{evidenceFrames.join("、")}{evidence && <> · {evidence}</>}</small>}
            {repairable && node && node.artifact !== "shot.video" && visualReview.findings[index].severity !== "uncertain" && (visualReview.verdict === "revise" || visualReview.verdict === "reject") &&
              (visualReview.findings.length > 1 || visualReview !== reviewForRepair) &&
              <Button type="button" variant="ghost" disabled={structureLocked(node.id) || selectedBusy}
                onClick={() => requestRepair(visualReview, index)}>只修此项</Button>}
          </li>)}
      </ul>}
      {visualReview.samplingIssues?.map(issue => <p key={issue}>{issue}</p>)}
    </details>)}
    {!!referenceLayouts.length && <small>VLM 已从参考图提取近似布局 · {referenceLayouts.length} 镜</small>}
    <CrewHandoff data={result.handoff} locate={result.needsUpdate || result.lastAttempt ? undefined :
      id => { if (nodesById.has(id)) setDirectorFocus({ id }); }} />
    {result.evidence && <small title={result.evidence.implementations?.join(" → ") || result.evidence.provider}>
      {result.evidence.model}{result.cacheHit ? " · 已复用" : ""}
    </small>}
  </div>;

  const productSelect = <ProductMenu options={uses} value={currentUse} onChange={chooseProduct}
    disabled={structureLocked(selected) || !uses.some(product => !("unavailable" in product && product.unavailable) && product.id !== currentUse)} />;
  const productPicker = pendingEngine && selected && activeTool && <section key={selected}
    className="engine-inspector engine-inspector--product-only nodrag nopan nowheel" aria-label="选择引擎产物"
    onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
    {productSelect}
    {preview.error && <p className="form-error" role="alert">{preview.error.message}</p>}
  </section>;
  const inspectorPanel = node && item && activeTool && <section key={node.id}
      className="engine-inspector nodrag nopan nowheel" aria-label="引擎节点详情"
      onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
      <div className="engine-panel-tabs" role="group" aria-label="节点设置">
        {([{ key: "prompt", title: "输入", icon: TextCursorInput, available: hasNodeInput(node, plan) },
        { key: "parameters", title: "模型参数", icon: SlidersHorizontal,
          available: !!(modelFields.length || fixedModel || parameters.length || resultPreview || result?.error) }] as const)
          .map(({ key, title, icon: Icon, available }) => <button type="button" key={key} disabled={!available}
            aria-pressed={activeTool === key} onClick={() => setNodeTool({ id: node.id, tool: key })}><Icon size={16} />{title}</button>)}
        <button type="button" className="engine-collapse-panel" aria-label="收起节点设置" onClick={() => setNodeTool(undefined)}><ChevronUp size={16} /></button>
      </div>
      <div className="engine-panel-body">
      <div className="engine-inspector-fields">
        {(result?.lastAttempt || result?.error) && <p className="form-error" role="alert">{result.lastAttempt || result.error}</p>}
        {(edit.mediaRevision || result?.status === "ready" || activeTool === "parameters" || result?.error) && mediaActions}
        {!edit.mediaRevision && <>
        {activeTool === "prompt" && node.sceneBinding && <fieldset className="engine-parameter-fields"
          disabled={selectedBusy || preview.isPending}>
          <legend title={node.sceneBinding.id}>{node.sceneBinding.location} · 场景 v{node.sceneBinding.version}</legend>
          <label className="engine-field">时段<select aria-label="场景时段" value={node.sceneBinding.time}
            onChange={event => updateSceneBinding(node, { time: event.target.value })}>
            <option value="">未指定</option>{["清晨", "白天", "黄昏", "夜晚"].map(value => <option key={value}>{value}</option>)}
          </select></label>
          <label className="engine-field">天气<select aria-label="场景天气" value={node.sceneBinding.weather}
            onChange={event => updateSceneBinding(node, { weather: event.target.value })}>
            <option value="">未指定</option>{["晴天", "阴天", "雨天", "雨后", "雪天", "大雾"].map(value => <option key={value}>{value}</option>)}
          </select></label>
          {node.artifact === "scene.image" && <label className="engine-field">结构版本<input type="number" min={1} max={999}
            key={node.sceneBinding.id + ":" + node.sceneBinding.version} defaultValue={node.sceneBinding.version}
            onBlur={event => {
              const value = event.currentTarget.valueAsNumber;
              if (Number.isInteger(value) && value >= 1 && value <= 999) updateSceneBinding(node, { version: value });
              else event.currentTarget.value = String(node.sceneBinding?.version ?? 1);
            }} onKeyDown={event => { if (event.key === "Enter") event.currentTarget.blur(); }} /></label>}
        </fieldset>}
        {seriesKey && result?.status === "ready" && item?.media?.video &&
          /^\/v1\/workflow-media\/[a-f0-9]{32}\.mp4$/.test(item.media.video) &&
          <div className="binding-row">
            <Button type="button" disabled={selectedBusy || saveVideo.isPending}
              onClick={() => saveVideo.mutate({ url: item.media!.video!, name: item.title })}>视频存入资产库</Button>
            {saveVideo.variables?.url === item.media.video && <small role="status">{saveVideo.error?.message ??
              (saveVideo.data ? (saveVideo.data.duplicate ? "已收录这段视频" : "已存入本系列") : "")}</small>}
          </div>}
        {(registerableCharacter || characterDownloadUrl) &&
          <div className="engine-reference-controls">
            <div className="engine-reference-uploads">
              {registerableCharacter && <Button type="button" disabled={selectedBusy} onClick={() => saveCharacter.mutate({
                nodeId: node.id, reference: registerableCharacter,
              })}><UsersRound size={14} />{registerableCharacter.sourceAssetId ? "另存为新造型" : "登记为角色定妆"}</Button>}
              {characterDownloadUrl && <Button asChild variant="ghost">
                <a href={characterDownloadUrl} download><Download size={14} />下载产物</a>
              </Button>}
              {registerableCharacter?.sourceAssetId && <Button type="button" variant="ghost" disabled={selectedBusy}
                onClick={() => saveCharacter.mutate({
                  nodeId: node.id, reference: registerableCharacter, continueEditing: true,
                })}>另存并继续改</Button>}
            </div>
            {registerableCharacter && saveCharacter.variables?.reference.image === registerableCharacter.image && (saveCharacter.isSuccess
              ? <small role="status">已入库 · {saveCharacter.data.asset.label}</small>
              : saveCharacter.error && <p className="form-error" role="alert">{saveCharacter.error.message}</p>)}
          </div>}
        {activeTool === "prompt" && editableScript !== undefined && <label className="engine-field">剧本
          <textarea rows={3} maxLength={episodeScriptLimit} disabled={selectedBusy}
            value={scriptEdit ?? editableScript} onChange={event => setScriptEdit(event.target.value)} />
        </label>}
        {activeTool === "prompt" && inputPanel(node, editableScript === undefined)}
        {activeTool === "prompt" && !node.source && ["image", "video"].includes(node.engine) && !edit.adoptReference && !usesFourView(node) && <div className="engine-visual-selects" role="group" aria-label="视觉圣经">
          <label className="engine-field">画风
            <select value={edit.styleBinding?.values.stylePreset ?? edit.stylePreset ?? node.visualBible?.stylePreset ?? ""} disabled={selectedBusy}
              onChange={event => setControl("stylePreset", event.target.value)}>
              <option value="">{node.engine === "video" ? "跟随项目（默认 3D 半写实国漫）" : "跟随项目"}</option>
              {visualStyleOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
          <label className="engine-field">灯光
            <select value={edit.styleBinding?.values.lighting ?? edit.lighting ?? node.visualBible?.lighting ?? ""} disabled={selectedBusy}
              onChange={event => setControl("lighting", event.target.value)}>
              <option value="">跟随项目</option>
              {visualLightingOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
          <label className="engine-field">色彩
            <select value={edit.styleBinding?.values.colorPreset ?? edit.colorPreset ?? node.visualBible?.colorPreset ?? ""} disabled={selectedBusy}
              onChange={event => setControl("colorPreset", event.target.value)}>
              <option value="">跟随项目</option>
              {visualColorOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
        </div>}
        {series && !node.source && !edit.adoptReference && !edit.referenceAudio &&
          (activeTool === "prompt" && ["image", "video"].includes(node.engine) ||
           activeTool === "parameters" && node.artifact === "shot.voice") &&
          <SeriesBindings key={series.key + node.id} seriesKey={series.key} voice={node.artifact === "shot.voice"}
            edit={edit} characters={plan?.characters ?? []} defaults={edit.styleBinding?.values ?? node.visualBible} disabled={selectedBusy}
            apply={patch => editModels(node, patch)} />}
        {activeTool === "prompt" && edit.vision && referenceVisionProducts[node.artifact] && !edit.adoptReference &&
          <div className="binding-row"><span>生成后对照基准图 · 额外调用一次视觉模型</span>
            <button type="button" aria-pressed={!!edit.checkConsistency} disabled={selectedBusy}
              onClick={() => editModels(node, { checkConsistency: !edit.checkConsistency })}>{edit.checkConsistency ? "已开启" : "未开启"}</button></div>}
        {activeTool === "prompt" && splitShots && splitShots.length > 1 && splitShots.length <= maxShot &&
          <Button type="button" variant="ghost" disabled={structureLocked(node.id)} onClick={() => splitPrevis(node, splitShots)}>
            拆分为逐镜白模
          </Button>}
        {activeTool === "prompt" && canPrompt && (!usesFourView(node) || edit.prompt) && <details>
          <summary>{node.engine === "image" ? "附加画风" : "模型专用指令"}</summary>
          <textarea className="engine-prompt" aria-label="附加提示词" placeholder="输入额外的生成要求…"
          rows={3} maxLength={5000} disabled={selectedBusy} value={edit.prompt ?? node.params.prompt ?? ""}
          onChange={event => setControl("prompt", event.target.value)} />
        </details>}
        {activeTool === "parameters" && <div className="engine-section">
          <div className="engine-model-settings">
            {node.artifact === "shot.video" && modelFields.includes("imageService") &&
              (edit.videoInput ?? node.params.videoInput) !== "text" && !(edit.videoModel ?? node.params.videoModel)?.startsWith(registryVideoPrefix) &&
              renderModelPicker(node, edit, "imageService")}
            {renderModelTuning(node, edit, modelFields)}
          </div>
          {generationPreview(node)}
          {mediaProducts.has(node.artifact) && <ModelQuality request={{ ...workflowInputs(draft), target: node.id }} />}
        </div>}
        {activeTool === "parameters" && !!parameters.length && <div className="engine-section">
          <span className="engine-section-title">生成参数</span>
          <div className="engine-parameter-fields">
          {pairedImageSize && <div className="engine-image-numbers">
            <div className="engine-image-number" role="group" aria-label="宽 × 高（像素）">
              <span>宽 × 高（px）</span>
              <div className="engine-image-dimensions">
                {usesFourView(node) ? <span>2048 × 1152</span> : <>{numberInput("width")}<span aria-hidden="true">×</span>{numberInput("height")}</>}
              </div>
            </div>
            {(["steps", "seed"] as const).filter(key => parameters.includes(key)).map(key =>
              <label className="engine-image-number" key={key}>{numberControls[key][0]}{numberInput(key)}</label>)}
          </div>}
          {parameters.map(field => {
            if (pairedImageSize && ["width", "height", "steps", "seed"].includes(field)) return null;
            if (field === "videoInput" && node.pairedShot) return <div key={field} className="engine-field engine-field--wide">
              视频取材 · 文生视频 · 短镜合并
              <small>{node.pairReason && `${node.pairReason}，`}{node.savedSeconds ? `少提交 ${node.savedSeconds} 秒。 ` : ""}重跑会重新生成这两镜。</small>
            </div>;
            if (field === "videoInput") return <label key={field} className="engine-field engine-field--wide">视频取材
              <select value={edit.videoInput ?? node.params.videoInput ?? "auto"} disabled={selectedBusy || !!edit.motionReference}
                title={edit.motionReference ? "移除动作参考后可改用文生视频" : undefined}
                onChange={event => setControl("videoInput", event.target.value === "text" ? "text" : "auto")}>
                <option value="auto">按素材生成</option><option value="text">文生视频</option>
              </select>
              {node.soloReason && (edit.videoInput ?? node.params.videoInput) === "text" &&
                <small>{node.soloReason}，本镜单独生成。提交时长见生成预览。</small>}
              {node.videoStrategy && <small>{edit.motionReference && edit.referenceVideo ? "已指定动作参考，沿用所选视频片段" :
                edit.videoInput || edit.inputMode === "manual" || edit.referenceVideo || edit.referenceImages?.length ||
                (edit.videoModel && edit.videoModel !== node.params.videoModel) ? "已手动调整取材，以生成预览为准" :
                [node.videoStrategy.method === "frame" ? "计划用首帧" : "计划用文字", node.videoStrategy.reason, node.videoStrategy.notice].filter(Boolean).join(" · ")}</small>}
            </label>;
            if (field === "videoResolution") return <label key={field} className="engine-field engine-field--wide">输出视频分辨率
              <select value={outputResolution(edit.videoResolution)} disabled={selectedBusy}
                onChange={event => setControl("videoResolution", event.target.value)}>
                {Object.keys(catalog.videoOutputResolutions).map(tier => <option key={tier} value={tier}>{tier}</option>)}
              </select>
            </label>;
            if (field in numberControls) {
              const key = field as keyof typeof numberControls;
              return <label key={field} className="engine-field">{numberControls[key][0]}{numberInput(key)}</label>;
            }
            const key = field as keyof typeof textControls;
            return <label key={field} className={key === "negativePrompt"
              ? "engine-field engine-field--wide engine-negative-prompt" : "engine-field engine-field--wide"}>{textControls[key]}
                <textarea rows={1} placeholder={key === "negativePrompt" ? "输入不希望出现的内容" : undefined}
                maxLength={key === "negativePrompt" || key === "instruction" ? 5000 : 100} value={edit[key] ?? ""} disabled={selectedBusy}
                onChange={event => setControl(key, event.target.value || undefined)} />
            </label>;
          })}
          </div>
        </div>}
        </>}
        {activeTool === "parameters" && resultPreview && (parameters.length > 0 && !isCharacterReference && node.artifact !== "continuity.report"
          ? <details><summary>产物信息</summary>{resultPreview}</details> : resultPreview)}
      </div>
      {activeTool === "prompt" && editableScript !== undefined && scriptEdit !== undefined && draft.request &&
        <Button type="button" variant="primary" className="engine-save-script"
          disabled={selectedBusy} onClick={() => {
            if (draft.request) preview.mutate({ request: { ...draft.request, script: scriptEdit,
              shotLayoutBasis: draft.request.shotLayoutBasis ?? plan?.storyboardBasis }, select: node.id });
          }}>保存剧本</Button>}
      </div>
      <div className="engine-input-footer">
        {productSelect}
        {!edit.mediaRevision && renderModelPickers(node, edit, modelFields, fixedModel)}
      </div>
    </section>;

  function updateSceneBinding(entry: EngineNode, patch: Partial<Pick<NonNullable<EngineNode["sceneBinding"]>,
    "version" | "time" | "weather">>) {
    if (!draft.request || !entry.sceneBinding || preview.isPending) return;
    const { occurrenceId, id, version, time, weather } = entry.sceneBinding;
    const current = { id, version, time, weather };
    if (Object.entries(patch).every(([key, value]) => current[key as keyof typeof current] === value)) return;
    const sceneOverrides = { ...draft.request.sceneOverrides, [occurrenceId]: { ...current, ...patch } };
    let sceneVersions = draft.request.sceneVersions;
    if (patch.version !== undefined) {
      const nextVersion = patch.version;
      sceneVersions = { ...sceneVersions, [id]: nextVersion };
      for (const [key, state] of Object.entries(sceneOverrides)) {
        if (state.id === id) sceneOverrides[key] = { ...state, version: nextVersion };
      }
    }
    preview.mutate({ request: { ...draft.request, sceneVersions, sceneOverrides }, select: entry.id });
  }

  const workspaceError = storageError || run.error?.message || run.data?.error || controls.error?.message || nodeRunError || assetWarning;
  const previewError = !planning && !runConfirmOpen && !picker && !nodeToDelete && preview.error?.message;
  const controlError = controls.error && controls.variables?.runId === controlRunId
    ? `${controls.variables.action === "pause" ? "暂停" : "继续"}失败：${controls.error.message}` : undefined;
  const noticeErrors = [...new Set([workspaceError, previewError, controlError].filter((message): message is string => !!message))];

  return <>
    {directorTools}
    <Suspense fallback={null}>{externalPanel}</Suspense>
    {plan && node && node.id === versionsTarget && <MediaVersions key={node.id}
      request={{ ...workflowInputs(draft), target: node.id, runIds: [...new Set([...(result?.runId ? [result.runId] : []), ...(draft.runHistory ?? [])])].slice(0, 25) }}
      onOpinion={(revision, opinion) => setDraft(d => attachOpinion(d, node.id, revision, opinion))}
      onRepair={repairable && node.artifact === "shot.image" && !structureLocked(node.id) && !selectedBusy ? repairSelection : undefined}
      current={edit.mediaRevision ?? result?.mediaRevision} pinned={edit.mediaRevision}
      allowAudio={(edit.videoModel ?? node.params.videoModel)?.startsWith(registryVideoPrefix)}
      onSettings={!hasCreativeModel(node, edit) || edit.mediaRevision ? undefined : patch => {
        if (structureLocked(node.id) || selectedBusy || readLatestDraft().plan?.hash !== plan.hash) return;
        updateEdit(node.id, previous => ({ ...previous, ...patch }));
        setNodeTool({ id: node.id, tool: "parameters" });
        setVersionsTarget(undefined);
      }}
      disabled={structureLocked(node.id) || selectedBusy} onClose={() => setVersionsTarget(undefined)}
      onAdopt={row => {
        const latest = readLatestDraft();
        if (!latest.plan || latest.plan.hash !== plan.hash || row.type !== node.artifact ||
          latest.edits[node.id] !== draft.edits[node.id] || structureLocked(node.id) || selectedBusy)
          throw new Error("节点已变化，请重新选择版本");
        setDraft(previous => ({
          ...previous, edits: { ...previous.edits, [node.id]: { ...previous.edits[node.id], mediaRevision: row.id } },
          results: mergeResults(previous.results, { [node.id]: { status: "ready", type: row.type, value: row.value,
            mediaRevision: row.id, repairAttempt: row.attempt, evidence: row.evidence, runId: row.runId } }, plan),
        }), true);
        setVersionsTarget(undefined);
      }} />}
    <header className="workspace-header">
      {canvasHeading}
    </header>
    {!!plan?.nodes.length && <NavigationAction>
      {controlRunId ? <Button type="button" variant="primary" className="app-nav-primary"
          title={`${paused ? "继续" : "暂停"} ${runTitle}`}
          onClick={() => controls.mutate({ runId: controlRunId, action: paused ? "resume" : "pause" })}
          disabled={controls.isPending || !controlData}>
          {pauseRequested ? "暂停中…" : paused ? "继续" : "暂停"}
        </Button> : <Button type="button" variant="primary" className="app-nav-primary"
        title={plan.awaitingStoryboard ? "生成镜头表" : "运行计划"} disabled={planBusy || needsPlanRefresh}
        onClick={() => confirm(plan.awaitingStoryboard ? plan.nodes.find(entry => entry.artifact === "shot.list")?.id : undefined)}>
        <Play size={14} aria-hidden="true" />{start.isPending ? "正在提交…" : "运行"}
      </Button>}
    </NavigationAction>}
    <ProductionCanvas onAssetDrop={series ? dropOnCanvas : undefined} key={board.id} board={board} selected={selected}
      crewLines={showrunner?.open ? crewLines : undefined}
      previewNodes={showrunner?.open ? directorPreviewNodes.map(node => ({ ...node, position: engineNodePosition(node, node.manual) })) : undefined}
      selectedDetail={productPicker || inspectorPanel}
      onRenameArtifact={(nodeId, type, name) => setDraft(previous => {
        if (!type || !previous.plan?.nodes.some(node => node.id === nodeId && node.artifact === type)) return previous;
        return { ...previous, artifactNames: { ...previous.artifactNames,
          [nodeId]: { ...previous.artifactNames?.[nodeId], [type]: name } } };
      }, true)}
      history={history} historyDisabled={planBusy}
      runningNodeIds={runningNodeIds}
      engineActions={id => {
        const entry = nodesById.get(id);
        const nodeBusy = isNodeBusy(id) || runBlocked({ target: id, reuseInputs: true });
        return {
          onDelete: structureLocked(id) ? undefined : () => { preview.reset(); setDeleteTarget(id); },
          onRun: !entry || nodeBusy || (id === selected && scriptEdit !== undefined) ? undefined : () => confirm(id, false, true),
          onViewDocument: entry && (() => setDocumentId(id)),
          onOpenTimeline: (editor.available.openfilm || editor.available.jianying) && entry?.artifact === "episode.master" ? () => {
            start.reset();
            if (directEditing || editorTool !== "openfilm") { launchEditor(editorTool, undefined, id); return; }
            openWorkspaceLocation(withOpenDirector(workspaceEditingHref(canvasHref, id)));
          } : undefined,
          onOpenBlender: directPrevis && blenderPlugin.data?.enabled && entry?.artifact === "previs.layouts"
            ? () => launchEditor("blender", undefined, id) : undefined,
          previsHref: blenderPlugin.data?.enabled && entry?.artifact === "previs.layouts"
            ? workspacePrevisHref(canvasHref, id, previsRenderedMedia(draft.previsSessions?.[id])?.shotId) : undefined,
        };
      }}
      onSelect={id => {
        const reference = showrunner?.open && directorNodes.find(node => node.id === id);
        if (reference) {
          if (directorPick) {
            setDirectorPick(undefined);
            directorPick(reference);
            setSelected(reference.id);
            return;
          }
          if (directorMention.current?.pickNode(reference)) {
            setSelected(reference.id);
            return;
          }
        }
        if (canvasPicker && id) {
          chooseCanvasImage(id);
          return;
        }
        setCanvasPicker(undefined);
        setSelected(id);
        if (id !== selected) setScriptEdit(undefined);
        const entry = id ? nodesById.get(id) : undefined;
        setNodeTool(current => entry
          ? current?.id === entry.id ? current : { id: entry.id, tool: hasNodeInput(entry, plan) ? "prompt" : "parameters" }
          : id && draft.pendingEngines?.[id] ? { id, tool: "prompt" } : undefined);
      }}
      getFitPadding={fitPadding} connectionError={connectionError}
      onConnectCards={connectNodes} onRemoveLinks={removeEngineLinks} readOnly allowLinkRemoval={!structureBusy}
      allowConnections={!structureBusy}
      onCreateAt={(position, anchor) => openAdd(position, anchor)}
      onMoveNode={(id, position) => updatePendingEngine(id, { position })}
      createdNodeId={createdNodeId}
      fitRevision={storyboardNotice ? plan?.hash : undefined}
      continuityOpen={continuityOpen} onContinuity={() => setContinuityOpen(current => !current)}
      focusRequest={directorFocus} onLocateIssue={failed ? () => {
        setSelected(failed.id);
        setNodeTool({ id: failed.id, tool: "parameters" });
        setScriptEdit(undefined);
        setDirectorFocus({ id: failed.id });
      } : undefined} pickingReference={(!!directorPick || directorMentionActive) && !!showrunner?.open}
      onAddDownstream={(id, position, anchor) => openAdd(position, anchor, id)}
      emptyHint="双击空白处开始创作" />
    {continuityOpen && <EpisodeContinuity plan={plan} workflow={inputRequest} code={code}
      results={{ ...draft.results, ...liveResults }} active={activeEdges} running={runningNodeIds}
      close={() => setContinuityOpen(false)}
      locate={target => { setSelected(target); setDirectorFocus({ id: target }); }}
      inspect={setDocumentId}
      blocked={target => runBlocked({ target, force: true, reuseInputs: true }) || structureLocked(target)}
      rerun={target => confirm(target, false, true, true, { skipAutoRun: true })} />}
    {continuityFollowup && nodesById.has(continuityFollowup.report) && <div className="engine-actions studio-glass" role="group" aria-label="计划工具">
      <Button type="button" disabled={runBlocked({ target: continuityFollowup.report, reuseInputs: true })} onClick={() => recheckContinuity()}>{continuityFollowup.grouped ? "复核返工后的连续性报告" : "复核第 " + continuityFollowup.number + " 镜衔接"}</Button>
    </div>}
    <div className="engine-notices">
      {(pausedAtBoundary || pauseRequested) && <div className="engine-run-status" role="status" title={runTitle}>
        <Pause size={14} aria-hidden="true" />
        <span>{pausedAtBoundary ? "已暂停" : "已暂停派发，进行中的任务会继续返回结果"}</span>
      </div>}
      {Object.entries(draft.interruptedRuns ?? {}).map(([runId, recovery]) => <div className="board-notice" key={runId}>
        <span>{recovery.scope.target ? plan?.nodes.find(entry => entry.id === recovery.scope.target)?.title || "节点任务" : "全图任务"}已中断。</span>
        <Button type="button" variant="ghost" disabled={running || !plan || needsPlanRefresh} onClick={() => {
          start.reset();
          setExecution({ ...recovery.scope, recoverFrom: runId, recoveryInFlight: recovery.inFlight });
          setRunConfirmOpen(true);
        }}>确认续跑</Button>
        <Button type="button" variant="ghost" onClick={() => setDraft(previous => {
          const interruptedRuns = { ...previous.interruptedRuns };
          delete interruptedRuns[runId];
          return { ...previous, interruptedRuns };
        })}>忽略</Button>
      </div>)}
      {noticeErrors.map(message => <div className="board-notice" role="alert" key={message}>
        <CircleAlert size={16} aria-hidden="true" />
        <span>{message}</span>
        {needsPlanRefresh && message === previewError && draft.request &&
          <Button type="button" variant="ghost" onClick={() => refreshPlan({ request: draft.request!, refresh: true })}>重试更新画布</Button>}
      </div>)}
      {storyboardNotice && <div className="board-notice" role="status">
        <span>{storyboardNotice}</span>
        {replanNotice && replanNotice.planHash === plan?.hash && !running && (
          <Button type="button" variant="ghost" onClick={() => {
            const target = replanNotice.target;
            setReplanNotice(undefined);
            confirm(target);
          }}>继续运行后续节点</Button>
        )}
      </div>}
      {showCreationBlock && structureBusy && <p className="board-notice" role="status">
        {running ? "当前计划正在运行，结束后可新建节点。" : "画布正在更新，请稍后再试。"}
      </p>}
    </div>
    {picker && <EnginePicker key={`${picker.anchor.x}:${picker.anchor.y}:${picker.from ?? ""}`} anchor={picker.anchor}
      source={upstream?.title} sourceArtifact={upstream?.artifact} engines={pickerOptions} busy={preview.isPending} error={preview.error?.message}
      onClose={() => setPicker(undefined)} onCreate={engine => createPendingEngine(engine, { position: picker.position })}
      workflows={imageServices.filter(item => item.id.startsWith("comfyui:")).map(item => ({
        ...item, title: item.title + (item.maxImages === 3 ? " · 最多 3 图" : " · 单图"),
      }))}
      onChooseProduct={(artifact, free, workflow) => {
        if (free) {
          if ((picker.from && !upstream) || !freeChoices(upstream?.artifact).some(type => type.artifact === artifact)) return;
          createNode(artifact, picker.position, undefined, upstream?.id, undefined, workflow ? { imageService: workflow,
            comfyInput: upstream?.engine === "image" ? "image" : undefined } : undefined, true);
          return;
        }
        if (!pickerOptions.some(entry => entry.products.some(p => p.id === artifact && !p.unavailable))) return;
        const shot = products[artifact].scope === "shot" ? upstream?.params.shotNumber ?? suggestShot(artifact) : undefined;
        createNode(artifact, picker.position, shot, upstream?.id);
      }} />}
    {referenceLibrary}
    {webSearchDialog}
    {documentItem && <WorkflowTextEditor key={documentItem.id} item={documentItem} result={documentResult}
      describeImpact={documentItem.artifactType === "shot.list" && plan ? impact => {
        const next = impact.replan?.plan ?? plan;
        const after = mergeResults(keepResults(draft, next), { [documentItem.id]: {
          type: "shot.list", status: "ready", shotHashes: impact.shotHashes } }, next);
        const affected = next.nodes.filter(n => after[n.id]?.needsUpdate && !draft.results[n.id]?.needsUpdate);
        const reused = next.nodes.filter(n => n.shotIdentity && !after[n.id]?.needsUpdate && after[n.id]?.status === "ready");
        return [`影响 ${impact.changed.length} 镜（含接戏），可沿用 ${reused.length} 个镜头产物。`,
          affected.length ? "需更新 · " + affected.map(n => n.title).join("、") : "没有新增待更新产物。"].join(" ");
      } : undefined}
      onClose={() => setDocumentId(undefined)} disabled={isNodeBusy(documentItem.id)}
        source={editableTextProducts.has(documentItem.artifactType ?? "") && !documentItem.media && plan && draft.request &&
          (documentResult?.status === "ready" || documentItem.document?.trim()) ? {
          plan: draft.request, confirmedHash: plan.hash, nodeId: documentItem.id, seriesKey: series?.key, boardId: id,
          revisionId: documentResult?.textRevision, base: documentResult?.value ?? documentItem.document,
          runIds: [...new Set([...(documentResult?.runId ? [documentResult.runId] : []), ...(draft.runHistory ?? [])])].slice(0, 25),
        } : undefined}
        onReset={draft.edits[documentItem.id]?.textRevision && documentItem.document === undefined
          ? () => updateEdit(documentItem.id, edit => ({ ...edit, textRevision: undefined })) : undefined}
        onSave={edited => { if (plan) saveText(documentItem.id, documentResult ?? {
          status: "ready", type: documentItem.artifactType,
        }, plan, edited); }} />}
    {nodeToDelete && <Modal open onOpenChange={open => {
      if (!open && !preview.isPending) { preview.reset(); setDeleteTarget(undefined); }
    }} title="删除节点" description={`删除「${nodeToDelete.title}」及其节点配置。相关连线会重新计算。`}>
      <div className="run-form">
        {preview.error && <p className="form-error" role="alert">{preview.error.message}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={preview.isPending}
            onClick={() => { preview.reset(); setDeleteTarget(undefined); }}>取消</Button>
          <Button type="button" variant="primary" disabled={structureLocked(nodeToDelete?.id)} onClick={deleteNode}>
            {preview.isPending ? "正在删除…" : "确认删除"}
          </Button>
        </div>
      </div>
    </Modal>}
    {splitSource && <Modal open onOpenChange={open => { if (!open) setSplitSource(undefined); }}
      title="按原文重新分场" description="保留原文章节，按段落和转场拆分。清除旧时长、镜数目标与分镜布局，下游需要重新核对。本次不运行模型。">
      <div className="form-actions">
        <Button type="button" variant="ghost" onClick={() => setSplitSource(undefined)}>取消</Button>
        <Button type="button" variant="primary" disabled={structureBusy || !plan || plan.hash !== splitSource.hash}
          onClick={() => {
            if (!plan || !draft.request || plan.hash !== splitSource.hash) return;
            uploadDirectScript.mutate({ nodeId: splitSource.nodeId, documentPlan: plan, request: draft.request, directText: splitSource.text });
            setSplitSource(undefined);
          }}>确认分场</Button>
      </div>
    </Modal>}
    {runDialog}
  </>;
}
