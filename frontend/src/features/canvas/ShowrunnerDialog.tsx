import { useEffect, useId, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { FileText, Upload } from "lucide-react";
import catalog from "../../../../contracts/engines.json";
import { Button, Modal } from "../../shared/ui/primitives";
import { defaultProducts, previewEpisodeScripts, type EnginePlanRequest, type EpisodeScript } from "./enginePlan";
import { readTextFile } from "../../shared/api/client";
import "./showrunnerDialog.css";

const visualStyles = [
  ["game_cg", "次世代游戏CG"], ["anime_3d", "二次元三维漫剧"], ["live_action", "影视真人写实"],
  ["oil_painting", "厚重油画"], ["cold_cinema", "冷调电影"], ["jp_healing", "日系治愈胶片"],
  ["dunhuang", "敦煌壁画"], ["new_chinese", "新中式平涂"], ["guofeng_anime", "治愈动画"],
  ["oriental_ink", "写意东方"], ["korean_webtoon", "清新韩漫"], ["retro_opera", "复古戏曲"], ["hk_film", "港式胶片"],
] as const;

const example = "[场1] 末班站台\n@林夏 站在白线后，远处的列车灯亮起。她把信折好放进口袋。\n"
  + "林夏：「再等一会儿。」\n[场2] 车厢\n@林夏 坐进空车厢。窗玻璃倒映出隧道里的蓝光。她展开信。";
const seriesExample = "[第1集] 末班站台\n[场1] 站台\n@林夏 把信折好放进口袋，走向车门。\n"
  + "[第2集] 车厢来信\n[场1] 车厢\n@林夏 坐进空车厢，展开信。";

export function ShowrunnerDialog({ open, onClose, request, onChange, onSubmit, pending, running, error, destination, replacing,
  onCreateEpisodes, seriesPending, seriesError, seriesDestination, seriesDraft }: {
  open: boolean; onClose: () => void; request: EnginePlanRequest; onChange: Dispatch<SetStateAction<EnginePlanRequest>>;
  onSubmit: (request: EnginePlanRequest) => void; pending: boolean; running?: boolean; error?: string;
  destination?: ReactNode; replacing?: boolean;
  onCreateEpisodes?: (request: EnginePlanRequest, episodes: EpisodeScript[]) => void;
  seriesPending?: boolean; seriesError?: string; seriesDestination?: ReactNode;
  seriesDraft?: { openId: number; script: string };
}) {
  const [fileError, setFileError] = useState("");
  const [seriesMode, setSeriesMode] = useState(false);
  const [seriesScript, setSeriesScript] = useState("");
  const [episodeCount, setEpisodeCount] = useState("");
  const [episodes, setEpisodes] = useState<EpisodeScript[]>();
  const [fileReading, setFileReading] = useState(false);
  const [scriptPath, setScriptPath] = useState("");
  const [splitting, setSplitting] = useState(false);
  const [splitError, setSplitError] = useState("");
  const scriptId = useId();
  const scriptFile = useRef<HTMLInputElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const busy = pending || seriesPending || splitting || fileReading;
  const scriptLimit = seriesMode ? 300000 : 12000;
  const target = seriesMode ? seriesDestination ?? destination : destination;
  const scriptMode = request.scriptMode ?? (request.preserveScript === false ? "revise" : "auto");
  const styleChoice = request.visualBible?.stylePreset ?? (request.style.trim() ? "custom" : "");
  const selectedProducts = request.products ?? defaultProducts;

  useEffect(() => {
    if (!open) return;
    contentRef.current?.scrollTo({ top: 0 });
  }, [open, seriesMode]);

  useEffect(() => {
    if (!seriesDraft) return;
    setSeriesMode(true);
    setSeriesScript(seriesDraft.script);
    setEpisodes(undefined);
    setSplitError("");
    setFileError("");
  }, [seriesDraft?.openId]);

  // 按鼠标所在区域决定滚动对象：先让文本域/产物列表自己滚，到头后交回弹窗主滚动区。
  useEffect(() => {
    if (!open) return;
    const content = contentRef.current;
    if (!content) return;
    const dialog = content.closest(".showrunner-dialog") as HTMLElement | null;
    if (!dialog) return;
    const onWheel = (event: WheelEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      const inner = target.closest("textarea, .showrunner-product-groups") as HTMLElement | null;
      if (inner && inner !== content) {
        const canScroll = event.deltaY > 0
          ? inner.scrollTop + inner.clientHeight < inner.scrollHeight - 1
          : inner.scrollTop > 0;
        if (canScroll) return;
      }
      event.preventDefault();
      content.scrollTop += event.deltaY;
    };
    dialog.addEventListener("wheel", onWheel, { passive: false });
    return () => dialog.removeEventListener("wheel", onWheel);
  }, [open]);

  function updateScript(script: string) {
    if (seriesMode) {
      setSeriesScript(script);
      setEpisodes(undefined);
      setSplitError("");
    } else {
      onChange(current => ({ ...current, script }));
    }
  }

  async function readScript(file?: File) {
    if (!file) return;
    setFileError("");
    setFileReading(true);
    setScriptPath("");
    try {
      const script = await file.text();
      if (!script.trim() || script.length > scriptLimit) throw new Error(`请选择 1–${scriptLimit} 字的文本剧本。`);
      updateScript(script);
    } catch (failure) {
      setFileError(failure instanceof Error ? failure.message : "无法读取剧本。");
    } finally {
      setFileReading(false);
    }
  }

  async function loadScriptPath(path = scriptPath) {
    if (!path.trim()) { setFileError("请先填写剧本文件路径。"); return; }
    setFileError("");
    setFileReading(true);
    try {
      const result = await readTextFile(path.trim());
      if (!result.text.trim() || result.text.length > scriptLimit) throw new Error(`剧本需为 1–${scriptLimit} 字。`);
      setScriptPath(result.path);
      updateScript(result.text);
    } catch (failure) {
      setFileError(failure instanceof Error ? failure.message : "无法读取剧本文件。");
    } finally {
      setFileReading(false);
    }
  }

  async function chooseScriptFile() {
    const api = (window as Window & { pywebview?: { api?: { window_action?: (action: string) => Promise<boolean | string> } } })
      .pywebview?.api?.window_action;
    if (!api) { setFileError("当前环境不能打开系统文件选择器，请直接填写文件路径。"); return; }
    const path = await api("choose-script-file");
    if (typeof path === "string" && path) await loadScriptPath(path);
  }

  async function chooseWorkspaceFolder() {
    const api = (window as Window & { pywebview?: { api?: { window_action?: (action: string) => Promise<boolean | string> } } })
      .pywebview?.api?.window_action;
    if (!api) { setFileError("当前环境不能打开系统文件夹选择器，请直接填写路径。"); return; }
    const path = await api("choose-folder");
    if (typeof path === "string" && path) onChange(current => ({ ...current, workspaceRoot: path }));
  }

  async function previewSeries() {
    setSplitting(true);
    setSplitError("");
    try {
      const result = await previewEpisodeScripts(seriesScript, episodeCount ? Number(episodeCount) : undefined);
      setEpisodes(result.episodes);
    } catch (failure) {
      setSplitError(failure instanceof Error ? failure.message : "无法预览分集。");
    } finally {
      setSplitting(false);
    }
  }

  return <Modal open={open} onOpenChange={next => { if (!next && !busy) onClose(); }}
    title="小导 · 从剧本自动编排" className="showrunner-dialog">
    <form className="showrunner-form" onSubmit={event => {
      event.preventDefault();
      if (busy || (!seriesMode && running)) return;
      const { script, episodeId, style, pace, products, visualBible, workspaceRoot } = request;
      const settings: EnginePlanRequest = { script, episodeId, style, pace, products, visualBible, workspaceRoot, scriptMode, voice: false, shotMode: "storyboard" };
      if (!seriesMode) onSubmit(settings);
      else if (episodes) onCreateEpisodes?.({ ...settings, script: seriesScript }, episodes);
      else void previewSeries();
    }}>
      {onCreateEpisodes && <div className="showrunner-mode" role="group" aria-label="编排方式">
        <Button type="button" variant="ghost" disabled={busy} aria-pressed={!seriesMode}
          onClick={() => { setSeriesMode(false); setFileError(""); }}>单集编排</Button>
        <Button type="button" variant="ghost" disabled={busy} aria-pressed={seriesMode}
          onClick={() => { setSeriesMode(true); setFileError(""); }}>系列分集</Button>
      </div>}
      <div className="showrunner-content" ref={contentRef}>
        <section className="showrunner-section">
          <div className="showrunner-section-head">
            <h3>剧本</h3>
            <Button type="button" variant="ghost" disabled={busy} onClick={() => scriptFile.current?.click()}>
              <Upload size={15} />上传文本剧本
            </Button>
            <input ref={scriptFile} type="file" hidden accept=".txt,.md,text/plain,text/markdown" disabled={busy}
              onChange={event => {
                const file = event.currentTarget.files?.[0];
                event.currentTarget.value = "";
                void readScript(file);
              }} />
          </div>
          <textarea id={scriptId} className="showrunner-script-input" value={seriesMode ? seriesScript : request.script}
            disabled={busy} onChange={event => updateScript(event.target.value)}
            placeholder={seriesMode ? "粘贴全部剧本，可用 [第1集]、[第2集] 标出分集" : "粘贴本集剧本，或上传 TXT / Markdown"}
            rows={5} maxLength={scriptLimit} required />
          <div className="showrunner-script-path">
            <input value={scriptPath} disabled={busy} placeholder="剧本文件路径，例如 D:/剧本/第一集.txt"
              onChange={event => setScriptPath(event.target.value)} />
            <Button type="button" variant="ghost" disabled={busy || !scriptPath.trim()} onClick={() => void loadScriptPath()}>
              读取路径
            </Button>
            <Button type="button" variant="ghost" disabled={busy} onClick={() => void chooseScriptFile()}>
              选择文件…
            </Button>
          </div>
        </section>
        <section className="showrunner-section">
          <div className="showrunner-section-head">
            <h3>编排设置</h3>
            {target && <div className="showrunner-destination">{target}</div>}
          </div>
          <div className="showrunner-fields">
            <label className="showrunner-field">剧本处理<select value={scriptMode} disabled={busy} onChange={event =>
              onChange({ ...request, scriptMode: event.target.value as typeof scriptMode })}>
              <option value="auto">小导判断</option><option value="direct">沿用原剧本</option>
              <option value="review">审读原剧本</option><option value="revise">审读后定稿</option>
            </select></label>
            <label className="showrunner-field">节奏<select value={request.pace} disabled={busy}
              onChange={event => onChange({ ...request, pace: event.target.value })}>
              <option value="steady">稳健</option><option value="fast">紧凑</option><option value="slow">舒缓</option>
            </select></label>
            <label className="showrunner-field">画风<select value={styleChoice} disabled={busy} onChange={event => {
              const value = event.target.value;
              onChange(current => ({
                ...current,
                style: value === "custom" ? current.style : "",
                visualBible: { ...current.visualBible, stylePreset: value && value !== "custom" ? value : undefined },
              }));
            }}>
              <option value="">不指定</option>
              {visualStyles.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              <option value="custom">自定义画风</option>
            </select></label>
            {styleChoice === "custom" && <label className="showrunner-field showrunner-field--wide">自定义画风
              <textarea rows={1} value={request.style} disabled={busy}
                onChange={event => onChange({ ...request, style: event.target.value })} maxLength={500} /></label>}
            {seriesMode && <label className="showrunner-field">集数（选填）<input type="number" min={2} max={30} step={1}
              value={episodeCount} disabled={busy} placeholder="按标题或长文自动拆" onChange={event => {
                setEpisodeCount(event.target.value); setEpisodes(undefined); setSplitError("");
              }} /></label>}
            <label className="showrunner-field showrunner-field--wide">工作区文件夹（选填）
              <span className="showrunner-workspace-input">
                <input value={request.workspaceRoot ?? ""} disabled={busy} placeholder="例如 D:/AI/短剧工作区"
                  onChange={event => onChange({ ...request, workspaceRoot: event.target.value || undefined })} />
                <Button type="button" variant="ghost" disabled={busy} onClick={() => void chooseWorkspaceFolder()}>选择…</Button>
              </span>
            </label>
          </div>
        </section>
        {seriesMode && episodes && <section className="showrunner-section showrunner-episode-preview" aria-label="分集预览">
          <div className="showrunner-section-head"><h3>分集预览</h3><span className="showrunner-muted">{episodes.length} 集</span></div>
          {episodes.map((episode, index) => <details key={index}>
            <summary>{episode.title || `分集 ${index + 1}`} · {episode.sceneCount} 场</summary>
            <pre>{episode.script}</pre>
          </details>)}
        </section>}
        <section className="showrunner-section showrunner-products">
          <div className="showrunner-section-head">
            <h3>产物</h3>
            <span className="showrunner-muted">已选 {selectedProducts.length} 项</span>
          </div>
          <div className="showrunner-product-groups">
            {Object.entries(catalog.engines).map(([engine, group]) => <div key={engine} className="showrunner-product-row"
              role="group" aria-label={group.title}>
              <strong>{group.title}</strong>
              <div className="showrunner-product-options">
                {Object.entries(group.products).filter(([type]) => type !== "script.draft" && type !== "script.planning")
                  .map(([type, product]) => {
                    const selected = selectedProducts.includes(type);
                    const locked = type === "script.final";
                    return <button type="button" key={type} className="showrunner-product-card"
                      aria-pressed={selected} aria-label={product.title} disabled={busy || locked}
                      onClick={() => {
                        const products = new Set(selectedProducts);
                        if (selected) products.delete(type); else products.add(type);
                        onChange({ ...request, products: [...products] });
                      }}>
                      <span>{product.title}</span>{locked && <small>必选</small>}
                    </button>;
                  })}
              </div>
            </div>)}
          </div>
          {request.products?.includes("prop.image") && <small className="showrunner-product-note">按镜头表生成并连接关键道具。用本地规则时，可在场次中写「[道具] 转盘电话、怀表」，并在相应镜头的动作描述里写出道具名称。</small>}
        </section>
        {(fileError || (seriesMode ? splitError || seriesError : error)) &&
          <p className="form-error" role="alert">{fileError || (seriesMode ? splitError || seriesError : error)}</p>}
        {!seriesMode && (running ? <p role="status">运行结束后可以重新编排本集。</p>
          : replacing && <p>自动编排会用新计划替换当前手动节点。</p>)}
      </div>
      <div className="form-actions showrunner-actions">
        <Button type="button" variant="ghost" onClick={() => { updateScript(seriesMode ? seriesExample : example); setEpisodeCount(""); }} disabled={busy}>
          <FileText size={15} />载入示例剧本
        </Button>
        <Button type="submit" variant="primary"
          disabled={busy || (!seriesMode && running) || !(seriesMode ? seriesScript : request.script)?.trim()}>
          {seriesMode ? (splitting ? "正在分集…" : seriesPending ? "正在创建…" : episodes ? `创建 ${episodes.length} 集画布` : "预览分集")
            : pending ? "正在铺图…" : "生成计划"}
        </Button>
      </div>
    </form>
  </Modal>;
}
