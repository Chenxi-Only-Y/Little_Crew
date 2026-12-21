import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowUpRight, MessageCircle, RefreshCw } from "lucide-react";
import { imageBreakdown, imageSummary, profileConflicts, reviewModes, reviewSummary, seasonBrief, seasonSummary, statusText, type Episode, type EpisodeRow, type Preview,
  type Chain, type Progress, type SeasonBridge, type SeasonRun } from "./directorSeason";
import "./directorSeason.css";

type Props = {
  initialCodes?: string[];
  initialGoal?: string;
  project: { title: string; episodes: Episode[] };
  bridge: SeasonBridge;
  post: <T>(body: unknown, signal?: AbortSignal) => Promise<T>;
  onJump: (id: string) => void;
  onBrief: (text: string) => void;
  onBack: () => void;
};
type Plan = { id: string; code: string; preview?: Preview; error?: string };
const describe = (error: unknown) => error instanceof Error ? error.message : "无法读取画布";
const goals = [
  ["chain", "连续制作到首帧"], ["frames", "逐步推进到首帧"], ["storyboard", "推进到镜头表"], ["script", "推进到终稿剧本"], ["characters", "准备角色设定"],
  ["scenes", "准备场景设定"], ["failed", "重试每集首个失败节点"],
];

export function DirectorSeasonPanel(props: Props) {
  const { project, onBack, onBrief, onJump } = props;
  const latest = useRef(props);
  latest.current = props;
  const [rows, setRows] = useState<EpisodeRow[]>([]);
  const [selected, select] = useState<string[]>(() => project.episodes.filter(e => props.initialCodes?.includes(e.code)).map(e => e.id));
  const [plans, setPlans] = useState<Plan[]>([]);
  const [receipts, setReceipts] = useState<string[]>([]);
  const [goal, setGoal] = useState(props.initialGoal ?? (props.initialCodes?.length ? "chain" : "storyboard"));
  const [busy, setBusy] = useState("");
  const controller = useRef<AbortController | undefined>(undefined);
  const signature = JSON.stringify(project.episodes.map(e => [e.id, e.code, e.title]));
  const refresh = useCallback(async () => {
    controller.current?.abort();
    const { signal } = controller.current = new AbortController();
    const { project, bridge, post } = latest.current;
    const next = await Promise.all(project.episodes.map(async ({ id, code, title }): Promise<EpisodeRow> => {
      const episode = { id, code, title };
      try {
        const pending = await bridge.sync?.(id, signal);
        const board = bridge.read(id);
        if (!board) return episode;
        const progress = await post<Progress>({ ...board, op: "inspect" }, signal);
        if (pending && !progress.active) progress.active = 1;
        return { ...episode, progress };
      } catch (error) { return { ...episode, error: describe(error) }; }
    }));
    if (signal.aborted) return;
    setRows(next);
    select(ids => ids.filter(id => next.some(r => r.id === id && r.progress?.total && !r.progress.active && !r.progress.interrupted)));
  }, []);
  useEffect(() => {
    setPlans([]);
    void refresh();
    return () => controller.current?.abort();
  }, [signature, refresh]);
  useEffect(() => {
    if (busy || plans.length || !rows.some(r => r.progress?.active)) return;
    const timer = window.setTimeout(refresh, 4000);
    return () => window.clearTimeout(timer);
  }, [busy, plans, rows, refresh]);

  const [chain, setChain] = useState<Chain>();
  const [job, setJob] = useState("");
  const [revision, reload] = useState(0);
  const [blind, setBlind] = useState(false);
  const [confirmCompare, askCompare] = useState(false);
  const checkBoards = (value: Chain) => value.boards.map(board => {
    const current = latest.current.bridge.read(board.context.boardId);
    if (!current) throw new Error("未找到联审画布，请刷新分集");
    return current;
  });
  const running = chain?.phase === "running" || chain?.phase === "pausing";
  const confirming = chain?.phase === "preview";
  useEffect(() => {
    const ctl = new AbortController();
    let timer = 0;
    async function observe() {
      const { bridge, post } = latest.current;
      try {
        const result = await post<Chain>({ op: "chain-status", chainId: job }, ctl.signal);
        if (ctl.signal.aborted || result.phase === "idle") return;
        // A previous verdict remains historical until the live board versions match.
        setChain(result.comparison ? { ...result, phase: "review", comparisonStale: true } : result);
        if (["running", "pausing", "comparing"].includes(result.phase)) {
          timer = window.setTimeout(observe, 2400);
        } else {
          await bridge.reconcile(result, ctl.signal);
          if (ctl.signal.aborted) return;
          void refresh();
          if (result.comparison) {
            askCompare(false);
            const current = await post<Chain>({ op: "chain-check", chainId: result.chainId,
              boards: checkBoards(result) }, ctl.signal);
            if (!ctl.signal.aborted) setChain(current);
          }
        }
      } catch (error) {
        if (!ctl.signal.aborted) setReceipts([describe(error)]);
      }
    }
    void observe();
    return () => { ctl.abort(); window.clearTimeout(timer); };
  }, [signature, job, refresh, revision]);

  async function checkComparison() {
    if (!chain) return;
    setBusy("正在核对首帧版本");
    setReceipts([]);
    askCompare(false);
    try {
      const result = await latest.current.post<Chain>({op: "chain-check", chainId: chain.chainId, boards: checkBoards(chain)});
      setChain(result);
      if (result.phase === "comparing") reload(x => x + 1);
      else if (result.comparisonModel && (!result.comparison || result.comparisonStale)) askCompare(true);
      else setReceipts(["首帧和审片依据没有变化，已保留原联审。"]);
    } catch (error) { setReceipts([describe(error)]); }
    finally { setBusy(""); }
  }

  async function submitChain(op: "preview" | "start" | "pause" | "compare") {
    setBusy("正在核对");
    setReceipts([]);
    try {
      const { bridge, post } = latest.current;
      const boards = op === "compare" && chain ? checkBoards(chain) : op === "pause" ? undefined : rows.filter(r => selected.includes(r.id)).map(row => bridge.read(row.id));
      const result = await post<Chain>({ op: "chain-" + op, chainId: chain?.chainId, confirmed: op === "start" || op === "compare", model: op === "compare" ? chain?.comparisonModel : chain?.limits?.[0]?.visionModel, boards,
        comparisonKey: op === "compare" ? chain?.comparisonKey : undefined,
        secondReviewer: op === "preview" && blind ? "mimo-v2.6-flash" : op === "start" ? chain?.secondReviewer : undefined });
      setChain(result);
      askCompare(false);
      if (op === "start" || op === "compare") { setJob(result.chainId); reload(x => x + 1); select([]); }
    } catch (error) {
      setReceipts([describe(error)]);
      if (op === "start") setChain(undefined);
    } finally { setBusy(""); }
  }

  async function preview() {
    setBusy("正在核对范围");
    setReceipts([]);
    const { bridge, post } = latest.current;
    setPlans(await Promise.all(rows.filter(r => selected.includes(r.id)).map(async ({ id, code }) => {
      try {
        const board = bridge.read(id);
        if (!board) throw new Error("画布已变，请刷新");
        return { id, code, preview: await post<Preview>({ ...board, op: "preview", goal }) };
      } catch (error) { return { id, code, error: describe(error) }; }
    })));
    setBusy("");
  }

  async function dispatch() {
    setBusy("正在提交");
    const { bridge, post } = latest.current;
    const messages = await Promise.all(plans.map(async ({ id, code, preview, error }) => {
      if (!preview) return code + " · 未提交 · " + error;
      try {
        const board = bridge.read(id);
        if (!board) throw new Error("画布已变，请刷新");
        const result = await post<SeasonRun>({ ...board, op: "dispatch", goal, ticket: preview.ticket, confirmed: true });
        try { bridge.track(board, result); }
        catch { return code + " · 已提交 " + result.runId + "，本地记录未同步，请查审计，勿重复提交"; }
        return code + " · 已提交 " + result.runId;
      } catch (error) { return code + " · " + describe(error); }
    }));
    setReceipts(messages);
    setPlans([]);
    select([]);
    setBusy("");
    void refresh();
  }

  const count = plans.filter(p => p.preview).length;
  const differences = profileConflicts(rows);
  const { headline, advice, conflicts } = seasonSummary(rows);
  return <section className="director-season" aria-label="整季统筹">
    <header>
      <button type="button" disabled={!!busy} onClick={onBack} aria-label="返回对话"><ArrowLeft size={18} /></button>
      <strong>整季统筹 · {project.title}</strong>
      <button type="button" disabled={!!busy} aria-label="刷新整季进度" onClick={() => { setPlans([]); if (!confirming) reload(x => x + 1); void refresh(); }}>
        <RefreshCw size={16} />
      </button>
    </header>
    <div className="season-scroll">
      {chain && <article aria-live="polite">
        <strong>{{ preview: "确认连续制作", comparing: "审片组正在对照跨集画面", running: "制作中", pausing: "当前步骤结束后暂停", paused: "已暂停",
          interrupted: "服务中断，请核对原任务", blocked: "需要处理", completed: "首帧已核验", usable: "首帧可继续制作", review: "等待复核" }[chain.phase]}
          {running && chain.stage && " · " + chain.stage}</strong>
        {confirming ? <>
          {!!chain.estimates?.length && <div className="season-estimate">
            <strong>{imageSummary(chain.estimates)}</strong>
            {chain.estimates.map(row => <p key={row.episode}>{row.episode} · {imageBreakdown(row)}</p>)}
            {chain.estimates.some(row => !row.expanded) &&
              <p>分镜尚未展开，新增角色、场景和道具会增加用量。跨集复用后可能减少。</p>}
            {chain.estimates.some(row => row.references.scene >= 2 || row.high > row.low) &&
              <small>场景按原图、俯视图和四机位图分别计次。已有原图可省一次。</small>}
          </div>}
          <details open={!chain.estimates?.length}><summary>模型与确认范围</summary>
            {chain.limits.map(l => <p key={l.episode}>{l.episode} · {l.frames} 镜 · 最多 {l.maxReferences} 个参考节点<br />
              {[...l.textModels, l.imageService, l.visionModel].join(" · ")}</p>)}
          </details>
          {chain.secondReviewer && <p>需要第二意见的首帧由 MiMo 独立复核，仅提示的镜头跳过，每镜最多 1 次，额外最多 {chain.limits.reduce((n,l) => n + l.frames, 0)} 次视觉调用。</p>}
          <p>按集生成参考图和首帧并抽检。预估不含重试，按实际用量计费。返工另行确认，不生成视频。</p>
        </> : <>
          {running && chain.remaining && <div className="season-estimate">
            <strong>{chain.remaining.episode} · 本步开始前{imageSummary([chain.remaining])}</strong>
            <p>{imageBreakdown(chain.remaining)}</p>
          </div>}
          {chain.steps && <p>已执行 {chain.steps.length} 步 · 核验通过 {chain.verified.length}/{chain.limits.length} 集</p>}
          {Object.entries(chain.metrics ?? {}).map(([ep, n]) => <p key={ep}>{ep} · 严格通过 {n.strict}/{n.total} · 可继续制作 {n.usable}/{n.total}
            {n.scoring && <><br /><small>加权通过 {n.scoring.passed}/{n.scoring.rated} 张已评分首帧 · 已返工 {n.scoring.repaired}/{n.total} 镜
              {" · 首帧节点费用 "}{n.scoring.costCny == null ? "以供应商账单为准" : "¥" + n.scoring.costCny.toFixed(2)}</small></>}
          </p>)}
          {chain.reason && <p>{chain.reason}</p>}
          {chain.reviews?.map(item => <details key={item.episode + item.nodeId}>
            <summary>{item.episode} · {item.title} · {item.priority?.assessment?.rating?.score != null
              ? item.priority.assessment.rating.score + " 分" : item.priority?.assessment?.grade === "U" ? "未评分" : item.priority?.assessment?.grade} {item.priority?.label || item.reason}</summary>
            {item.priority?.label && item.priority.label !== item.reason && <p>{item.reason}</p>}
            {item.second && <strong>主审 · DeepSeek Flash</strong>}
            {item.issues?.map((text, i) => <p key={i}>{text}</p>)}
            {item.second && <><strong>独立复核 · {item.second.model}</strong>
              {item.second.error ?? (item.second.findings?.length ? item.second.findings.map((f,i) => <p key={i}>{f.problem} {f.suggestion}</p>) : <p>未报告可定位的问题</p>)}</>}
            {chain.boards[chain.limits.findIndex(l => l.episode === item.episode)]?.context?.boardId &&
              <button type="button" onClick={() => onJump(chain.boards[chain.limits.findIndex(l => l.episode === item.episode)].context.boardId)}>打开本集</button>}
          </details>)}
          {chain.comparison && <details open={!chain.comparisonStale}>
            <summary>审片组 · {chain.comparison.model} · {chain.comparisonStale ? "历史联审 · 已过期" : chain.comparison.verdict === "pass" ? "此版本对照通过" :
              chain.comparison.verdict === "revise" ? "建议调整" : "待核对"}</summary>
            {chain.comparison.sameReviewer && <small>联审与逐镜使用了相同模型，仅作交叉对照。</small>}
            {chain.comparison.modelVerdict === "pass" && chain.comparison.verdict !== "pass" &&
              <p>联审模型给出通过，仍有逐镜证据待核对。</p>}
            {chain.comparison.advisories?.map(note => <p key={note}>提示 · {note}</p>)}
            {[...(chain.comparison.conflicts ?? []), ...(chain.comparison.pending ?? []), chain.comparison.identity, chain.comparison.place, chain.comparison.continuity, chain.comparison.error]
              .map((text, i) => text && <p key={i}>{text}</p>)}
          </details>}
          {["review", "completed", "usable"].includes(chain.phase) && chain.limits.length > 1 &&
            chain.limits.reduce((sum, l) => sum + l.frames, 0) <= 8 &&
            chain.limits.every(l => l.visionModel === chain.limits[0].visionModel) &&
            (confirmCompare && chain.comparisonModel ? <div>
              {!!chain.changedFrames?.length && <p>已变化 · {chain.changedFrames.join("、")}</p>}
              <p>主审 {chain.limits[0].visionModel}，由 {chain.comparisonModel} 独立对照当前 {chain.limits.reduce((n,l) => n+l.frames,0)} 张首帧一次，按供应商计费，不重画。</p>
              <button type="button" disabled={!!busy} onClick={() => askCompare(false)}>取消</button>
              <button type="button" disabled={!!busy} onClick={() => void submitChain("compare")}>确认付费对照</button></div>
              : <button type="button" disabled={!!busy} onClick={() => void checkComparison()}>{chain.comparison ? "检查返工版本" : "对照跨集画面"}</button>)}
          {!!chain.steps?.length && <details><summary>运行记录</summary>
            {chain.steps.map(step => <p key={step.runId}>{step.episode} · {step.target} · {step.runId}</p>)}
          </details>}
        </>}
      </article>}
      {goal === "chain" && !confirming && !running && !plans.length && <label>争议镜头
        <select aria-label="争议镜头复核" value={blind ? "blind" : "manual"} disabled={!!busy} onChange={e => setBlind(e.target.value === "blind")}>
          <option value="manual">人工核对</option>
          <option value="blind">DeepSeek 主审，MiMo 独立复核（另计费）</option>
        </select>
      </label>}
      <div role="status">{receipts.map(line => <small key={line}>{line}</small>)}</div>
      {confirming ? null : !rows.length ? <p>正在核对画布…</p> : plans.length ? <>
        <strong>{goals.find(([id]) => id === goal)?.[1]} · {count} 集可提交</strong>
        {plans.map(({ id, code, preview: p, error }) => <article key={id}>
          <strong>{code} · {p ? p.target : "跳过"}</strong>
          {p ? <>
            <p>{p.affected.map(node => node.title).join("、")}</p>
            <p>{p.cost.status === "local" ? "本地执行 · ¥0" : "涉及模型调用，费用按供应商账单结算"}</p>
            {p.risks.map((risk, index) => <small key={index}>{risk}</small>)}
          </> : <p>{error}</p>}
        </article>)}
        <p>仅提交可运行的集。各集独立执行，一集失败不会撤销其他集。</p>
      </> : <>
        <div className="season-summary"><strong>{advice}</strong><p>{headline}</p>
          {!!differences.length && <details open><summary>声线与画风版本差异</summary>
            {differences.map(line => <p key={line}>{line}</p>)}</details>}
          {!!conflicts.length && <details open><summary>同一地点有多个结构版本</summary>
            {conflicts.map(line => <p key={line}>{line}</p>)}</details>}
          <button type="button" disabled={!!busy} onClick={() => onBrief(seasonBrief(rows))}>带入对话分析 <ArrowUpRight size={14} /></button>
        </div>
        {rows.map(row => {
          const { id, code, title, progress: p } = row;
          const chosen = selected.includes(id);
          return <article key={id} className="season-row" data-selected={chosen}>
            <button type="button" className="season-pick" aria-pressed={chosen}
              disabled={!!busy || !p?.total || !!p.active || p.interrupted}
              onClick={() => select(ids => ids.includes(id) ? ids.filter(key => key !== id) : [...ids, id])}>
              <span className="season-description">
                <strong>{code} · {title}</strong>
                <span>{statusText(row)}</span>
                {p?.issue && <small>{p.issue}</small>}
              </span>
              {p && <span className="season-count">{p.ready}/{p.total}</span>}
            </button>
            <button type="button" className="season-chat" aria-label={"切换到 " + code + " 对话"}
              title="切换到本集对话" disabled={!!busy} onClick={() => onJump(id)}>
              <MessageCircle size={16} aria-hidden="true" />
            </button>
            {!!p?.profileVersions?.length && <details className="season-assets">
              <summary>声线与画风 · {p.profileVersions.length} 个版本</summary>
              {p.profileVersions.map(({ name, kind, revision, count }) => <p key={kind + name + ":" + revision}>
                {kind === "voice" ? "声线" : "画风"} · {name} v{revision} · {count} 个节点</p>)}
            </details>}
            {!!p?.staleTitles?.length && <details className="season-assets" open={chosen && goal === "chain"}>
              <summary>需先核对 {p.staleTitles.length} 个节点</summary>
              <p>{p.staleTitles.join("、")}</p>
              {p.afterRefresh && <p>若分镜与素材不变，{imageSummary([p.afterRefresh])}。{imageBreakdown(p.afterRefresh)}。更新后请重新预览。</p>}
            </details>}
            {!!p?.assetReview?.length && <details className="season-assets">
              <summary>{reviewSummary(p.assetReview)}</summary>
              {p.assetReview.map(item => <p key={item.node}>
                {item.title} · {reviewModes[item.mode]}{item.source && " · 来源 " + item.source}{item.revision && " v" + item.revision}
                {item.change && " · " + item.change}
              </p>)}
            </details>}
          </article>;
        })}
      </>}
    </div>
    <footer>
      {chain?.phase === "comparing" ? <span>正在对照本次首帧</span> : running ? <button type="button" disabled={!!busy || chain?.phase !== "running"}
        onClick={() => void submitChain("pause")}>本步完成后暂停</button> : confirming ? <>
        <button type="button" disabled={!!busy} onClick={() => setChain(undefined)}>返回选择</button>
        <button type="button" className="season-primary" disabled={!!busy} onClick={() => void submitChain("start")}>确认付费制作</button>
      </> : <>
      {plans.length ? <button type="button" disabled={!!busy} onClick={() => setPlans([])}>返回选择</button>
        : <select aria-label="整季目标" data-selection-mark="none" value={goal} disabled={!!busy} onChange={e => setGoal(e.target.value)}>
          {goals.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>}
      <button type="button" className="season-primary" disabled={!!busy || !(plans.length ? count : selected.length)}
        onClick={plans.length ? dispatch : goal === "chain" ? () => void submitChain("preview") : preview}>{busy || (plans.length ? "确认运行 " + count + " 集" : "预览调度" + (selected.length ? " · " + selected.length : ""))}</button>
      </>}
    </footer>
  </section>;
}
