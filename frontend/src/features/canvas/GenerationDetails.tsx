import { useState } from "react";
import { workflowChanges } from "./workflowComparison";
import { useQuery } from "@tanstack/react-query";
import { readJson, type CanvasModelChoice, type ShotExecutionPlan } from "../../shared/api/client";
import type { NodeEdit } from "./engineControls";

export const directions = ["叙事表演", "空间构图", "光影质感"];
type Detail = {
  hasAudioTrack?: boolean;
  soundPlan?: import("./voicePlacement").SoundPlan;
  compilation?: {
    executionPlans?: ShotExecutionPlan[];
    modelPlan?: { source: string; minSec: number; maxSec: number; modes: string[] };
    version: string; profile: string; sections: string[]; decisions: string[]; sha256: string; creativeApplied?: boolean;
    motion?: { path?: string; startSec: number; endSec: number; rhythm: string };
    transfer?: Array<{ shotId: string; beats: number; dialogue: number }>;
    blocking?: Array<{ shotId: string; mode: string; cue: string; view: string;
      events: Array<{ startSec: number; endSec: number; actor: string; target?: string; partner?: string; kind: string;
        side?: string; support?: string; clearance?: string; source?: string; path?: string[] }> }>;
    directing?: { skills: Array<{ id: string; title: string; role: string; guide: string }> };
    task?: {
      requestSec: number; tailHoldSec: number; sha256: string;
      segments: Array<{ shot: { shotId: string; durationSec: number }; startSec: number; endSec: number;
        taskBeats: Array<{ startSec: number; endSec: number; action?: string; keyAction?: boolean; speaker?: string; line?: string; sound?: string }> }>;
    };
  };
  acceptance?: import("./engineControls").VisualReview["contract"];
  shotSlate?: { opening?: string; framing?: string; angle?: string; lens?: number; move?: string; pitch?: string; hands?: string; gaze?: string; paper?: string };
  frameDecision?: { guideDisabled?: boolean; composition?: string; layout?: { mode: "text" | "guide" | "previs"; reason: string } };
  frameGuide?: { mode: "text" | "guide" | "original"; reason: string; image?: string; scalePermille?: number };
  frameLock?: { targets?: string[]; reframe?: boolean; revision: string; mode: "reference" | "prompt" };
  frameFormat?: {
    fit?: "native" | "cover" | "resize" | "contain"; outsideSha256?: string;
    requested?: number[]; received: number[]; output: number[]; adjusted: boolean; region?: number[];
    paddingPercent?: number; cropPercent?: number;
  };
  stage: string; workflow?: string; workflowName?: string; model?: string; prompt: string; seconds?: number; parameters: Record<string, string | number>;
  handoff?: { fromShotId: string; startState?: string; startHoldings?: unknown[]; startFacts?: Record<string, string>[];
    startExpression?: string[]; incomingMotion?: string[]; startContact?: string[]; openingLight?: { source: string };
    stage?: { marks?: unknown[]; travel?: string[] }; eyeline?: { side?: string } };
  cutHandoff?: Detail["handoff"];
  continuityFacts?: string[]; references?: string[]; warnings?: string[]; characters?: string[]; props?: string[];
};
type Generated = { generationDetails?: Detail[]; creativeVariants?: string[]; creativeSelection?: number;
  visualReview?: { observedEnd?: Record<string, { image: number; side?: string; hand?: string; support?: string; expression?: string }> };
  motionAudit?: { notes: string[]; candidateSec?: number; plannedCutSec?: number; visualEnabled?: boolean;
    alignedCutSec?: number; motionPeaks?: Array<{kind: string; atSec: number; responseSec: number; afterSec: number}>;
    dialogue?: Array<{startSec: number; endSec: number; signal: boolean; heard?: string; matched?: boolean}> } };
const actions: Record<string, string> = { embrace: "搂肩", lean: "依靠", join: "搭手", rise: "起身", sit: "落座",
  screen: "屏幕信息", exchange: "攻守交接", step: "落脚" };
const movementTerms: Record<string, string> = {
  left: "自身左侧", right: "自身右侧", both: "双侧", body: "躯干",
  seat: "座面支撑", floor: "地面支撑", partner: "对方支撑", none: "无支点",
  clear: "空间足够", tight: "空间受限", unknown: "空间待核",
};
const observedTerms: Record<string, string> = {
  neutral: "平静", smile: "微笑", eyes_closed: "闭眼", tense: "紧张",
  left: "画左", right: "画右", center: "居中",
  hand_left: "左手持物", hand_right: "右手持物", hand_both: "双手持物", hand_empty: "空手",
};
const names: Record<string, string> = {
  duration: "请求秒数", resolution: "模型分辨率", ratio: "画幅", fps: "帧率", width: "宽", height: "高",
  denoise: "降噪", comfyStrength: "底图保留 %", seed: "种子", steps: "步数", cfg: "CFG", sampler: "采样器", scheduler: "调度器", audio: "音频", negativePrompt: "避免",
};

export function ComfySettings({ edit, disabled, update, storyboard, count, recipe }: {
  edit: NodeEdit; disabled: boolean; update: (patch: NodeEdit) => void; storyboard: boolean; count: number; recipe?: CanvasModelChoice;
}) {
  const mode = edit.comfyInput;
  const strength = edit.comfyStrength ?? (mode === "layout" ? 42 : 55);
  const trial = mode === "layout" && storyboard ? recipe?.layoutTrial : undefined;
  const sample = trial?.results.find(row => row.references === count);
  const multi = recipe?.inputModes?.includes("multi");
  const limit = mode === "layout" ? recipe?.layoutReferences ?? 0 : recipe?.maxImages ?? 1;
  const hint = !recipe ? "此版本不可用，请检查插件和工作流"
    : mode && recipe.inputModes && !recipe.inputModes.includes(mode) ? "工作流不支持这种取材，请更换工作流或调整素材"
    : mode === "layout" && !storyboard ? "请连接镜头表并沿连线取材"
    : count > limit ? `已接入 ${count} 张，当前方式最多接入 ${limit} 张。请减少参考图或更换工作流`
    : mode === "layout" ? (limit ? `单人分镜生成底图 · 辅助参考 ${count}/${limit}` : "按单人景别生成底图")
    : mode === "multi" ? `已接入 ${count} 张，需 2–3 张。首张控制构图，其余引导外观`
    : mode === "image" && count === 1 ? "未指定尺寸时跟随原图比例"
    : count ? (count > 1 ? "请选择多图参考" : "请选择参考图重绘")
    : mode === "image" ? "请上传一张图片或连接图片节点" : "";
  return <>
    <label className="engine-field engine-field--wide">ComfyUI 取材
      <select disabled={disabled} value={mode ?? "text"} onChange={e => update({
        comfyInput: e.target.value === "text" ? undefined : e.target.value as NodeEdit["comfyInput"],
        comfyStrength: undefined,
      })}>
        <option value="text">文生图</option>
        <option value="image">参考图重绘</option>
        {(multi || mode === "multi") && <option value="multi" disabled={!multi}>多图参考（实验）</option>}
        {((storyboard && recipe?.inputModes?.includes("layout")) || mode === "layout") && <option value="layout">分镜构图</option>}
      </select>
      {hint && <small>{hint}</small>}
    </label>
    {trial && sample && <details className="engine-field--wide">
      <summary>站台实测 · {sample.samples} 镜 · 仅一人 {sample.solo}/{sample.samples}</summary>
      <small>{count === 2 ? "场景和人物" : "人物"}参考，底图保留 {trial.strength}%，种子 {trial.seed}。
        单幅 {sample.single}/{sample.samples}，动作 {sample.action}/{sample.samples}，景别 {sample.framing}/{sample.samples}，
        人物 {sample.identity}/{sample.samples}，场景 {sample.place}/{sample.samples}。由 {trial.reviewer} 抽检，未核实项不计入符合数。</small>
    </details>}
    {mode && <label className="engine-field engine-field--wide">底图保留强度 · {strength}%
      <input type="range" min={5} max={90} step={1} value={strength} disabled={disabled}
        aria-label="底图保留强度" onChange={e => update({ comfyStrength: Number(e.target.value) })} />
      {mode === "layout" && <small>出现灰色轮廓时可调低，人物偏离构图时可调高。</small>}
    </label>}
  </>;
}

export function FramingSettings({ edit, disabled, update, vision }: {
  edit: NodeEdit; disabled: boolean; update: (patch: NodeEdit) => void; vision: boolean;
}) {
  return <>
    <label className="engine-field engine-field--wide">首帧提示词
      <select disabled={disabled} value={edit.framePromptMode ?? "compact"}
        onChange={e => update({ framePromptMode: e.target.value === "standard" ? "standard" : undefined })}>
        <option value="compact">精简</option>
        <option value="standard">标准</option>
      </select>
    </label>
    {!edit.imageService?.startsWith("comfyui:") && <label className="engine-field engine-field--wide">构图参考
      <select disabled={disabled} value={edit.frameGuideMode ?? "auto"}
        onChange={e => update({ frameGuideMode: e.target.value === "text" ? "text" : undefined })}>
        <option value="auto">自动 · 按分镜追加构图图</option>
        <option value="text">不追加 · 保留原参考素材</option>
      </select>
    </label>}
    {vision && <label className="engine-field engine-field--wide">首帧验收
      <select disabled={disabled} value={edit.frameReviewMode ?? "production"}
        onChange={e => update({ frameReviewMode: e.target.value === "strict" ? "strict" : undefined })}>
        <option value="production">成片可用 · 只拦明显错误</option>
        <option value="strict">严格还原 · 逐项核对</option>
      </select>
    </label>}
    {vision && edit.frameReviewMode !== "strict" && <label className="engine-field engine-field--wide">景别验收
      <select disabled={disabled} value={edit.strictFraming ? "strict" : "weighted"}
        onChange={e => update({ strictFraming: e.target.value === "strict" || undefined })}>
        <option value="weighted">轻微偏差仅提示</option>
        <option value="strict">景别与机位必须符合分镜</option>
      </select>
    </label>}
  </>;
}

export function GenerationSettings({ edit, update, disabled, optimize, audio }: {
  edit: NodeEdit; update: (patch: NodeEdit) => void; disabled: boolean; optimize: boolean; audio?: boolean;
}) {
  return <>
    {optimize && <label className="engine-field engine-field--wide">提示词策略
      <select disabled={disabled} value={edit.promptStrategy ?? "smart"}
        onChange={e => update({ promptStrategy: e.target.value as NodeEdit["promptStrategy"], promptVariant: undefined })}>
        <option value="original">原始 · 不调用优化模型</option>
        <option value="smart">智能优化</option><option value="faithful">精准还原</option>
        <option value="explore">创意探索</option>
      </select>
    </label>}
    {optimize && edit.promptStrategy === "explore" && <label className="engine-field engine-field--wide">采用方向
      <select disabled={disabled} value={edit.promptVariant ?? 1} onChange={e => update({ promptVariant: Number(e.target.value) })}>
        {directions.map((name, i) => <option value={i + 1} key={name}>{name}</option>)}
      </select>
      <small>一次生成三条补充，仅选中方向用于制作。</small>
    </label>}
    {audio !== undefined && <label className="engine-field engine-field--wide">镜头声音
      <select disabled={disabled} value={edit.audioPolicy ?? "auto"}
        onChange={e => update({ audioPolicy: e.target.value as NodeEdit["audioPolicy"] })}>
        <option value="auto">自动 · {audio ? "模型原声" : "未要求原声"}</option>
        <option value="native" disabled={!audio}>要求模型原声</option><option value="silent">静音输出</option>
      </select>
    </label>}
  </>;
}

function DetailView({ data }: { data: Detail }) {
  const handoffs = [data.handoff, data.cutHandoff] as const;
  const dialogue = data.compilation?.task?.segments.flatMap(segment => segment.taskBeats.filter(beat => beat.line)) ?? [];
  const inherited = (handoff: Detail["handoff"]) => [
    handoff?.startState && "结束画面",
    handoff?.incomingMotion && "动作动势",
    handoff?.stage?.marks?.length && "人物站位",
    handoff?.stage?.travel?.length && "移动方向",
    handoff?.eyeline?.side && "视线方向",
    handoff?.startExpression && "人物神态",
    handoff?.startContact && "接触部位",
    handoff?.openingLight && "光源",
    handoff?.startFacts?.some(row=>row.character && row.position) && "人物位置",
    handoff?.startFacts?.some(row=>row.propId && row.position) && "道具位置",
    ...Object.entries({ wardrobe: "穿戴", pose: "姿态", injury: "伤痕", environment: "环境" })
      .filter(([key]) => handoff?.startFacts?.some(row => row[key])).map(([, label]) => label),
    handoff?.startHoldings?.length && "持物",
  ].filter(Boolean);
  const facts = [data.model, data.seconds && ("成片 " + data.seconds + " 秒"),
    ...Object.entries(data.parameters ?? {}).map(([key, value]) => (names[key] ?? key) + " " + value)].filter(Boolean);
  return <div className="generation-detail">
    <strong>{data.stage}</strong>
    {data.compilation?.task && <div>
      <small>{dialogue.length ? `分镜对白 · ${dialogue.length} 句` : "本段分镜无对白"}
        {data.parameters?.audio === "静音" ? " · 静音输出" : data.hasAudioTrack === true
          ? dialogue.length ? " · 有音轨，台词待试听" : " · 有音轨" : ""}
      </small>
      {dialogue.map(beat => <p key={beat.startSec}>{beat.startSec}–{beat.endSec} 秒　{beat.speaker}「{beat.line}」</p>)}
      {!!data.soundPlan?.leadSec && <small>自动合成时尝试让环境声提前 {data.soundPlan.leadSec} 秒，避开对白。</small>}
    </div>}
    {data.compilation?.modelPlan && <small>
      本次取材 · {data.compilation.modelPlan.source} · 单条 {data.compilation.modelPlan.minSec}–{data.compilation.modelPlan.maxSec} 秒
      {data.compilation.modelPlan.modes.includes("video.r2v") && " · 可接视频参考"}
    </small>}
    {data.compilation?.motion?.path && <small>
      运镜 · {data.compilation.motion.startSec}–{data.compilation.motion.endSec} 秒 · {data.compilation.motion.path}
      {data.compilation.motion.rhythm && <>，{data.compilation.motion.rhythm}</>}
    </small>}
    {data.compilation?.blocking?.map(block => <details key={block.shotId}>
      <summary>动作调度 · {block.shotId}</summary>
      <small>{block.mode === "auto" ? "建议机位" : "保留原机位，可选"} · {block.view}</small>
      {block.events.map(event => <p key={event.startSec}>
        {event.startSec}–{event.endSec} 秒 · {event.actor} {actions[event.kind] ?? event.kind}
        {event.partner && <> · {event.partner} {event.target}</>}
        {!!event.path?.length && <small>{event.path.join(" → ")}</small>}
        {event.source === "authored" && <small>{[event.side, event.support, event.clearance]
          .map(term => movementTerms[term ?? ""]).filter(Boolean).join(" · ")}</small>}
      </p>)}
      {block.cue && <small>{block.cue}</small>}
    </details>)}
    {data.compilation?.executionPlans?.map(plan => <details key={plan.shotId}>
      <summary>镜头执行方案 · {plan.purpose}{data.compilation?.executionPlans?.length === 2 && " · " + plan.shotId}</summary>
      <small>{[plan.framing, plan.axis, plan.fromShotId && "承接 " + plan.fromShotId].filter(Boolean).join(" · ")}</small>
      {!!plan.opening?.length && <p>开场　{plan.opening.join(" · ")}</p>}
      {plan.accent && <p>{plan.accent.startSec}–{plan.accent.endSec} 秒　{plan.accent.action}</p>}
      {plan.choices?.map(note => <p key={note}>{note}</p>)}
      {!!plan.ending?.length && <p>镜末　{plan.ending.join(" · ")}</p>}
      {plan.cutReason && <small>切镜依据　{plan.cutReason}</small>}
    </details>)}
    {data.compilation?.task && <details>
      <summary>镜头安排 · 请求 {data.compilation.task.requestSec} 秒
        {data.compilation.task.tailHoldSec > 0 && <> · 尾部保持 {data.compilation.task.tailHoldSec} 秒</>}
      </summary>
      {data.compilation.task.segments.map((segment, index) => <div key={segment.shot.shotId}>
        <small>{segment.shot.shotId} · 分镜 {segment.shot.durationSec} 秒 · 计划使用 {segment.startSec}–{segment.endSec} 秒</small>
        {data.compilation?.transfer?.[index] && <small>已写入提示词 · {data.compilation.transfer[index].beats} 拍 · {data.compilation.transfer[index].dialogue} 句对白</small>}
        {segment.taskBeats.filter(beat => beat.action || beat.sound).map(beat => <p key={beat.startSec}>{beat.startSec}–{beat.endSec} 秒　{beat.keyAction && <strong>关键动作 · </strong>}{[beat.action, beat.sound].filter(Boolean).join(" · ")}</p>)}
      </div>)}
      <small>{data.compilation.directing?.skills.map((skill, i) =>
        <span key={skill.id} title={skill.guide}>{i > 0 && " · "}{skill.title}</span>)}</small>
    </details>}
    {data.shotSlate && <details>
      <summary>分镜与构图</summary>
      {data.shotSlate.opening && <p>{data.shotSlate.opening}</p>}
      <small>{[data.shotSlate.framing, data.shotSlate.angle, data.shotSlate.lens && data.shotSlate.lens + " mm",
        data.shotSlate.move].filter(Boolean).join(" · ")}</small>
      {(data.shotSlate.pitch || data.shotSlate.hands || data.shotSlate.gaze) && <small>开场动作 · {[
        data.shotSlate.pitch, data.shotSlate.gaze && "看向" + data.shotSlate.gaze,
        data.shotSlate.paper || data.shotSlate.hands,
      ].filter(Boolean).join(" · ")}</small>}
    </details>}
    {data.workflow && <small title={data.workflow}>{data.workflowName ?? "工作流"} · {data.workflow.slice(-8)}</small>}
    {data.compilation && <details open={data.compilation.decisions.length > 0}>
      <summary>提示词编译 · {data.compilation.profile}{data.compilation.version.startsWith("shot-prompt/compact-") && " · 精简"}</summary>
      <small>{data.compilation.sections.join(" › ")}</small>
      {data.compilation.decisions.map((note, index) => <p key={index}>{note}</p>)}
      <small title={data.compilation.sha256}>{data.compilation.version} · {data.compilation.sha256.slice(0, 12)}</small>
    </details>}
    {data.acceptance && <details>
      <summary>本镜验收标准</summary>
      {data.acceptance.opening && <p>{data.acceptance.opening}</p>}
      {data.acceptance.scoring && <p>{data.acceptance.scoring.label} · {data.acceptance.releasePolicy
        ? "评分供参考，轻微偏差不影响继续制作" : "通过线 " + data.acceptance.scoring.threshold + " 分"}
        <br />必查项　{data.acceptance.scoring.required.map(key => data.acceptance?.checks?.[key] ?? key).join("、")}</p>}
      <p>{data.acceptance.visibility}</p>
      <small>{data.acceptance.priority.join(" › ")}</small>
    </details>}
    {data.frameGuide?.mode === "guide" && data.frameGuide.image && /^\/v1\/workflow-media\/[0-9a-f]{32}\.png$/.test(data.frameGuide.image)
      ? <details><summary>已发送构图参考 · {data.frameGuide.reason}</summary>
          {data.frameGuide.scalePermille && <small>返修构图 · 人物缩放至原示意的 {data.frameGuide.scalePermille / 10}%</small>}
          <img src={data.frameGuide.image} alt="构图与遮挡示意" style={{maxWidth:"100%", maxHeight:210}} />
        </details>
      : data.frameGuide ? <small>{data.frameGuide.mode === "original" ? "原图构图" : "文字构图"} · {data.frameGuide.reason}</small>
      : data.frameDecision?.guideDisabled ? <small>本镜不追加构图参考</small>
      : data.frameDecision?.layout && <small>{{ guide:"拟使用构图参考", text:"文字构图", previs:"白模构图" }[data.frameDecision.layout.mode]} · {data.frameDecision.layout.reason}</small>}
    {data.frameDecision?.composition && <small>开场构图 · {data.frameDecision.composition}</small>}
    {data.frameLock && <small>原版 {data.frameLock.revision.slice(0, 8)} · {data.frameLock.mode === "reference"
      ? (data.frameLock.reframe ? "原图已连接，按新景别取景" : "已将原图作为构图参考")
      : "未向生图模型发送原图"}</small>}
    {!!data.frameLock?.targets?.length && <small>返修范围 · {data.frameLock.targets.join("、")} · {data.frameLock.reframe ? "允许重新取景" : "保留构图"}</small>}
    {data.frameFormat?.outsideSha256 && <small title={data.frameFormat.outsideSha256}>选区外像素已核对 · 无变化</small>}
    {!!facts.length && <small>{facts.join(" · ")}</small>}
    {data.frameFormat && <small>{data.frameFormat.requested && <>请求 {data.frameFormat.requested.join(" × ")} · </>}
      模型返回 {data.frameFormat.received.join(" × ")} · 输出 {data.frameFormat.output.join(" × ")}
      {data.frameFormat.region ? " · 已按原图选区合成" : data.frameFormat.fit === "cover" ?
        (data.frameFormat.cropPercent != null ? ` · 居中裁去原图约 ${data.frameFormat.cropPercent}%` : " · 等比居中裁切")
        : data.frameFormat.fit === "contain" ? (data.frameFormat.paddingPercent != null ?
          ` · 补边占画面约 ${data.frameFormat.paddingPercent}%，请核对构图` : " · 画幅差异较大，已补边保留全图")
        : data.frameFormat.adjusted ? " · 已适配画幅，保留完整构图" : ""}</small>}
    {handoffs.map((handoff, i) => {
      const labels = inherited(handoff);
      return labels.length > 0 && <small key={i} title={handoff?.fromShotId}>
        {i ? "合镜切点" : "承接上一镜"} · {labels.join("、")}
      </small>;
    })}
    {data.continuityFacts?.map((fact, i) => <small key={i}>{fact}</small>)}
    {!!data.references?.length && <small>{data.references.join("　")}</small>}
    {data.warnings?.map((message, i) => <small className="generation-note" key={i}>{message}</small>)}
    {data.prompt && <p>{data.prompt}</p>}
  </div>;
}

export function GenerationPreview({ payload, previous }: { payload: () => object; previous?: unknown }) {
  const [open, setOpen] = useState(false);
  const body = open ? JSON.stringify(payload()) : "";
  const preview = useQuery({
    queryKey: ["generation-preview", body], enabled: open, retry: false, gcTime: 0,
    queryFn: ({ signal }) => readJson<Detail>("/v1/engine-generation-preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body, signal,
    }),
  });
  const last = (previous as Generated | undefined)?.generationDetails?.at(-1);
  const differences = workflowChanges(last, preview.data);
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>生成前检查 · 基础提示词与素材</summary>
    {open && (preview.isPending ? <small>正在核对镜头…</small> : preview.error
      ? <p role="alert">{preview.error.message}</p> : <>
        {!!differences.length && <details open className="generation-detail">
          <summary>与上次运行对比 · {differences.length} 项参数变化</summary>
          {differences.map(row => <small key={row.field}>{names[row.field] ?? row.field}　{row.old} → {row.next}</small>)}
        </details>}
        <DetailView data={preview.data} />
      </>)}
  </details>;
}

export function GenerationDetails({ value }: { value: unknown }) {
  const { generationDetails, creativeVariants, creativeSelection, motionAudit, visualReview } = (value ?? {}) as Generated;
  const omitted = generationDetails?.some(item => item.compilation?.creativeApplied === false);
  return <>
    {motionAudit && (motionAudit.notes.length > 0 || motionAudit.plannedCutSec != null || motionAudit.visualEnabled === false || !!motionAudit.motionPeaks?.length) && <details open={motionAudit.notes.length > 0}>
      <summary>动作、切点与声音 · 本机检测</summary>
      {motionAudit.visualEnabled === false && <small>未开启视觉抽检，动作与遮挡需人工核对。</small>}
      {motionAudit.plannedCutSec != null && <small>计划切镜 {motionAudit.plannedCutSec} 秒
        {motionAudit.candidateSec != null && <> · 画面变化 {motionAudit.candidateSec} 秒</>}
        {motionAudit.alignedCutSec != null ? " · 用于剪辑对齐" : " · 沿用计划"}</small>}
      {motionAudit.motionPeaks?.map((peak, i) => <small key={i}>
        {actions[peak.kind] ?? "动作"}候选采样点 · {peak.atSec} / {peak.responseSec} / {peak.afterSec} 秒
      </small>)}
      {motionAudit.dialogue?.map(line => <small key={line.startSec}>{line.startSec}–{line.endSec} 秒 · {line.signal ? "有声音" : "未检测到明显声音"}
        {line.matched != null && <> · {line.matched ? "台词匹配" : "台词待核"}{line.heard && " · " + line.heard}</>}
      </small>)}
      {motionAudit.notes.map(note => <p key={note}>{note}</p>)}
    </details>}
    {visualReview?.observedEnd && <details>
      <summary>末次抽帧 · 视觉模型观察</summary>
      {Object.entries(visualReview.observedEnd).map(([actor, fact]) => <p key={actor}>
        {actor} · 图 {fact.image} · {[observedTerms[fact.side ?? ""], movementTerms[fact.support ?? ""],
          observedTerms["hand_" + fact.hand], observedTerms[fact.expression ?? ""]].filter(Boolean).join(" · ")}
      </p>)}
    </details>}
    {!!generationDetails?.length && <details><summary>生成详情 · 上次运行</summary>
      {generationDetails.map((data, i) => <DetailView key={i} data={data} />)}
    </details>}
    {!!creativeVariants?.length && <details><summary>{creativeVariants.length === 1 ? "提示词补充" : "创意提示词变体"}</summary>
      {creativeVariants.map((variant, i) => <div key={i} className="generation-detail">
        {creativeVariants.length > 1 && <strong>{creativeSelection ? directions[i] : "方案 " + (i + 1)}
          {(creativeSelection ?? 1) === i + 1 && (omitted ? " · 未采用" : " · 已采用")}</strong>}
        {creativeVariants.length === 1 && omitted && <small>与分镜冲突，未采用</small>}
        <p>{variant}</p>
      </div>)}
    </details>}
  </>;
}
