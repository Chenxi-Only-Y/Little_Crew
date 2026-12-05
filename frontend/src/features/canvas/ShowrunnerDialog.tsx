import { useId, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { ChevronRight, FileText, Upload } from "lucide-react";
import catalog from "../../../../contracts/engines.json";
import { Button, Modal } from "../../shared/ui/primitives";
import { defaultProducts, previewEpisodeScripts, type EnginePlanRequest, type EpisodeScript } from "./enginePlan";
import "./showrunnerDialog.css";

const example = "[场1] 末班站台\n@林夏 站在白线后，远处的列车灯亮起。她把信折好放进口袋。\n"
  + "林夏：「再等一会儿。」\n[场2] 车厢\n@林夏 坐进空车厢。窗玻璃倒映出隧道里的蓝光。她展开信。";
const seriesExample = "[第1集] 末班站台\n[场1] 站台\n@林夏 把信折好放进口袋，走向车门。\n"
  + "[第2集] 车厢来信\n[场1] 车厢\n@林夏 坐进空车厢，展开信。";

export function ShowrunnerDialog({ open, onClose, request, onChange, onSubmit, pending, running, error, destination, replacing,
  onCreateEpisodes, seriesPending, seriesError, seriesDestination }: {
  open: boolean; onClose: () => void; request: EnginePlanRequest; onChange: Dispatch<SetStateAction<EnginePlanRequest>>;
  onSubmit: (request: EnginePlanRequest) => void; pending: boolean; running?: boolean; error?: string;
  destination?: ReactNode; replacing?: boolean;
  onCreateEpisodes?: (request: EnginePlanRequest, episodes: EpisodeScript[]) => void;
  seriesPending?: boolean; seriesError?: string; seriesDestination?: ReactNode;
}) {
  const [fileError, setFileError] = useState("");
  const [seriesMode, setSeriesMode] = useState(false);
  const [seriesScript, setSeriesScript] = useState("");
  const [episodeCount, setEpisodeCount] = useState("");
  const [episodes, setEpisodes] = useState<EpisodeScript[]>();
  const [fileReading, setFileReading] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const [splitError, setSplitError] = useState("");
  const scriptId = useId();
  const scriptFile = useRef<HTMLInputElement>(null);
  const busy = pending || seriesPending || splitting || fileReading;
  const scriptLimit = seriesMode ? 120000 : 12000;
  const target = seriesMode ? seriesDestination ?? destination : destination;
  const scriptMode = request.scriptMode ?? (request.preserveScript === false ? "revise" : "auto");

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
      const { script, episodeId, style, pace, products } = request;
      const settings: EnginePlanRequest = { script, episodeId, style, pace, products, scriptMode, voice: false, shotMode: "storyboard" };
      if (!seriesMode) onSubmit(settings);
      else if (episodes) onCreateEpisodes?.({ ...settings, script: seriesScript }, episodes);
      else void previewSeries();
    }}>
      <div className="showrunner-content">
        {onCreateEpisodes && <div className="showrunner-mode" role="group" aria-label="编排方式">
          <Button type="button" variant="ghost" disabled={busy} aria-pressed={!seriesMode}
            onClick={() => { setSeriesMode(false); setFileError(""); }}>单集编排</Button>
          <Button type="button" variant="ghost" disabled={busy} aria-pressed={seriesMode}
            onClick={() => { setSeriesMode(true); setFileError(""); }}>系列分集</Button>
        </div>}
        <div className="showrunner-script">
          <div className="showrunner-script-tools">
            <label htmlFor={scriptId}>{seriesMode ? "系列剧本" : "剧本"}</label>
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
          <textarea id={scriptId} value={seriesMode ? seriesScript : request.script} disabled={busy}
            onChange={event => updateScript(event.target.value)}
            placeholder={seriesMode ? "粘贴全部剧本，可用 [第1集]、[第2集] 标出分集" : "粘贴本集剧本，或上传 TXT / Markdown"}
            rows={6} maxLength={scriptLimit} required />
        </div>
        <div className="showrunner-options">
          {target && <div className="showrunner-destination">{target}</div>}
          <label>剧本处理<select value={scriptMode} disabled={busy} onChange={event =>
            onChange({ ...request, scriptMode: event.target.value as typeof scriptMode })}>
            <option value="auto">小导判断</option><option value="direct">沿用原剧本</option>
            <option value="review">审读原剧本</option><option value="revise">审读后定稿</option>
          </select></label>
          {seriesMode && <label>集数（选填）<input type="number" min={2} max={12} step={1} value={episodeCount}
            disabled={busy} placeholder="按分集标题" onChange={event => {
              setEpisodeCount(event.target.value); setEpisodes(undefined); setSplitError("");
            }} /></label>}
          <label>画风<textarea rows={1} value={request.style} disabled={busy} onChange={event => onChange({ ...request, style: event.target.value })} maxLength={500} /></label>
          <label>节奏<select value={request.pace} disabled={busy} onChange={event => onChange({ ...request, pace: event.target.value })}>
            <option value="steady">稳健</option><option value="fast">紧凑</option><option value="slow">舒缓</option>
          </select></label>
        </div>
        {seriesMode && episodes && <section className="showrunner-episode-preview" aria-label="分集预览">
          {episodes.map((episode, index) => <details key={index}>
            <summary>{episode.title || `分集 ${index + 1}`} · {episode.sceneCount} 场</summary>
            <pre>{episode.script}</pre>
          </details>)}
        </section>}
        <details className="showrunner-products">
          <summary><ChevronRight size={15} aria-hidden="true" />选择产物</summary>
          {Object.entries(catalog.engines).map(([engine, group]) => <div key={engine} className="showrunner-product-row"
            role="group" aria-label={group.title}>
            <strong>{group.title}</strong>
            <div className="showrunner-product-options">
              {Object.entries(group.products).filter(([type]) => type !== "script.draft" && type !== "script.planning")
                .map(([type, product]) => <label key={type}>
                <input type="checkbox" checked={(request.products ?? defaultProducts).includes(type)} disabled={busy || type === "script.final"}
                  onChange={event => {
                    const products = new Set(request.products ?? defaultProducts);
                    if (event.target.checked) products.add(type); else products.delete(type);
                    onChange({ ...request, products: [...products] });
                  }} />{product.title}
              </label>)}
            </div>
          </div>)}
          {request.products?.includes("prop.image") && <small>按镜头表生成并连接关键道具。用本地规则时，可在场次中写「[道具] 转盘电话、怀表」，并在相应镜头的动作描述里写出道具名称。</small>}
        </details>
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
