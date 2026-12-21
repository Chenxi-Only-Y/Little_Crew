import { useState } from "react";
import { readJson } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";
import type { TimelineEdit, TimelineSource } from "./TimelineEditor";

export type EditorContext = { scope: string; workflow: object };
type Result = {
  video: string; seconds: number; notes: string[]; captions: number; timeline: TimelineEdit;
  comparison: { id: string; label: string; selected: string; versions: {
    version: string; id: string; evidence: string; excluded: boolean; issue: string;
  }[] }[];
};
const choices = [
  ["takes", "选片", [["keep","沿用选定版本"],["best","同镜版本比选"]]],
  ["story", "叙事", [["auto","按画面与对白"],["hold","情绪留白"],["drive","动作推进"],["off","关闭"]]],
  ["pace", "节奏", [["normal","自然"],["preserve","保留停顿"],["brisk","紧凑"]]],
  ["speed", "无声片段速度", [["1","原速"],["0.85","慢放 0.85×"],["1.15","加速 1.15×"]]],
  ["transition", "画面转场", [["keep","沿用时间线"],["auto","按叙事选择"],["cut","直接切换"],["fade","淡入淡出"]]],
  ["split", "原声衔接", [["off","跟随画面"],["auto","按原声余量"],["J","J-cut · 声音先入"],["L","L-cut · 声音延续"]]],
  ["voice", "独立配音", [["keep","保留当前轨道"],["fill","仅补缺声原句"],["replace","按原句重新对齐"]]],
  ["captions", "字幕", [["keep","保留已有字幕"],["lines","按分镜对白补齐"],["recognize","离线转写原声"]]],
  ["mix", "对白时配乐", [["soft","压低 9 dB"],["strong","压低 15 dB"],["off","不调整"]]],
] as const;

export function PolishPanel({ timeline, initial, sources, context, onClose, onApply, busy }: {
  timeline: TimelineEdit; initial: boolean; sources: TimelineSource[]; context?: EditorContext;
  onClose: () => void; onApply: (v: TimelineEdit) => void; busy: boolean;
}) {
  const [options, setOptions] = useState<Record<string,string>>(() => Object.fromEntries(choices.map(([key,,values]) => [key,values[0][0]])));
  const [result,setResult] = useState<Result>();
  const [error,setError] = useState("");
  const [loading,setLoading] = useState(false);
  const [basis] = useState(() => JSON.stringify([timeline, sources, context]));
  const changed = basis !== JSON.stringify([timeline, sources, context]);
  async function preview() {
    setLoading(true); setError("");
    try {
      const body = { timeline, initial, sources, ...context, options: { ...options, speed: Number(options.speed) } };
      setResult(await readJson<Result>("/v1/editor-polish", { method:"POST", body:JSON.stringify(body),
        headers:{"Content-Type":"application/json","X-Little-Crew-Workspace":"1"} }));
    } catch (e) { setError(e instanceof Error ? e.message : "无法预览本次剪辑"); }
    finally { setLoading(false); }
  }
  return <Modal open onOpenChange={open => { if (!open) onClose(); }} title="剪辑师精剪" className="polish-modal">
    <div className="polish-content">
      {!result ? <>
        <div className="polish-grid">{choices.map(([key,label,items]) => <label key={key}>{label}
          <select disabled={loading} value={options[key]} onChange={e => setOptions({ ...options, [key]: e.target.value })}>
            {items.map(([v,text]) => <option key={v} value={v}>{text}</option>)}
          </select></label>)}</div>
        <p>本机预览 · 补配音使用已有对白素材，原声衔接需要剪点外有可用声音。</p>
      </> : <>
        <video controls preload="metadata" src={result.video} />
        <strong>{result.timeline.clips.length} 段 · {result.seconds.toFixed(2)} 秒 · {result.captions} 条字幕</strong>
        <div className="polish-notes">{result.notes.map((line,i) => <p key={i}>{line}</p>)}
          {result.comparison.map(c => c.versions.length > 1 && <details key={c.id}>
            <summary>{c.label} · {c.versions.length} 个版本</summary>
            {c.versions.map(v => <p key={v.id}>{v.version} · {v.id === c.selected ? "采用" : v.excluded ? "排除" : "候选"} · {v.evidence}</p>)}
          </details>)}
        </div>
      </>}
      {error && <p role="alert">{error}</p>}
      {changed && <p role="alert">时间线或素材有变化，请重新打开精剪。</p>}
      <footer><Button variant="ghost" onClick={result ? () => setResult(undefined) : onClose}>{result ? "调整方案" : "关闭"}</Button>
        <Button variant="primary" disabled={loading || changed || busy} onClick={() => result ? onApply(result.timeline) : void preview()}>
          {loading ? "正在分析并渲染…" : result ? "应用到时间线" : "生成本地预览"}</Button></footer>
    </div>
  </Modal>;
}
