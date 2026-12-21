import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Upload } from "lucide-react";
import { readJson } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";

type Preset = {
  name: string; steps: number; cfg: number; seed: string;
  loras: { lora_name: string; strength_model: number; strength_clip?: number }[];
};
type Recipe = Preset & {
  id: string; model: string; width: number; height: number; basedOn?: string; testPreset?: Preset;
  sampler: string; scheduler: string; negativePrompt: boolean;
  weights: string[]; inputModes: string[]; maxImages: number;
  readyModes?: string[]; unavailableModes?: Record<string, string>;
};
const modeNames: Record<string, string> = { text: "文生图", image: "单图重绘", layout: "分镜构图", multi: "多图参考（实验）" };
const url = "/v1/settings/comfy-workflows";
const post = <T = Recipe,>(data: Record<string, unknown>) => readJson<T>(url, {
  method: "POST", headers: { "Content-Type": "application/json", "X-Little-Crew-Settings": "1" },
  body: JSON.stringify(data),
});

function Summary({ item }: { item: Recipe }) {
  return <details className="workflow-summary">
    <summary>{item.name} · {item.id.slice(-8)}</summary>
    {item.basedOn && <p>源版本 · {item.basedOn.slice(-8)}</p>}
    <p>{item.model} · {item.width} × {item.height} · {item.steps} 步</p>
    <p>{item.inputModes.map(mode => modeNames[mode]).join(" · ")} · 最多 {item.maxImages} 张图</p>
    <p>{item.sampler} / {item.scheduler} · CFG {item.cfg} · 种子 {item.seed}</p>
    {item.weights.map((file, index) => <p key={index}>{file}</p>)}
    {item.loras.map((l, i) => <p key={i}>{i + 1}. {l.lora_name} · 模型 {l.strength_model}
      {l.strength_clip != null && " · 文本 " + l.strength_clip}</p>)}
    {item.negativePrompt && <p>保留工作流中的负面提示词</p>}
  </details>;
}

function PresetEditor({ item, busy, cancel, save }: {
  item: Recipe; busy: boolean; cancel: () => void; save: (preset: Preset) => void;
}) {
  const [source, setSource] = useState<Preset>(item);
  const initial = source === item ? { ...item, name: item.name.slice(0, 75) + " · 副本" } : source;
  return <form className="workflow-preset" key={source === item ? "source" : "test"}
    onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      save({ name: String(data.get("name")).trim(), steps: Number(data.get("steps")),
        seed: String(data.get("seed")), cfg: Number(data.get("cfg")),
        loras: item.loras.map((l, i) => ({ lora_name: l.lora_name, strength_model: Number(data.get("model" + i)),
          ...(l.strength_clip == null ? {} : { strength_clip: Number(data.get("clip" + i)) }) })) });
    }}>
    <p>基于 {item.name} · {item.id.slice(-8)}<br />{item.model} · {item.width} × {item.height} · {item.sampler} / {item.scheduler}</p>
    {item.testPreset && <Button type="button" disabled={busy} onClick={() => setSource(source === item ? item.testPreset! : item)}>
      {source === item ? "载入 D 组测试参数" : "恢复源参数"}
    </Button>}
    <label>预设名称<input name="name" required maxLength={80} defaultValue={initial.name} /></label>
    <div className="workflow-sampling">
      <label>步数<input name="steps" type="number" required min={1} max={100} defaultValue={initial.steps} /></label>
      <label>CFG<input name="cfg" type="number" required min={0} max={100} step="any" defaultValue={initial.cfg} /></label>
      <label>种子<input name="seed" required inputMode="numeric" pattern="[0-9]{1,20}" defaultValue={initial.seed} /></label>
    </div>
    {initial.loras.map((l, i) => <div className="workflow-weights" key={i}>
      <span>LoRA {i + 1} · {l.lora_name}</span>
      <label>模型强度<input name={"model" + i} type="number" required min={-10} max={10} step="any" defaultValue={l.strength_model}/></label>
      {l.strength_clip != null && <label>文本强度<input name={"clip" + i} type="number" required min={-10} max={10}
        step="any" defaultValue={l.strength_clip}/></label>}
    </div>)}
    <p>保存后可在画布切换版本。对照时固定种子、提示词和参考图，每次只改一项。</p>
    <footer>
      <Button type="button" disabled={busy} onClick={cancel}>取消</Button>
      <Button type="submit" disabled={busy} variant="primary">另存预设</Button>
    </footer>
  </form>;
}

export function ComfyWorkflows({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Recipe>();
  const [draft, setDraft] = useState<{ item: Recipe; json: string }>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const client = useQueryClient();
  const list = useQuery({ queryKey: ["comfy-workflows"], enabled: open, refetchOnMount: "always",
    queryFn: () => readJson<{ workflows: Recipe[]; preferredLayout: string }>(url, { cache: "no-store" }), retry: false });

  async function perform(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try { await action(); }
    catch (e) { setError(e instanceof Error ? e.message : "操作失败"); }
    finally { setBusy(false); }
  }
  function inspect(file: File) {
    setEditing(undefined); setDraft(undefined);
    void perform(async () => {
      if (file.size > 512000) throw new Error("请选择 500 KB 内的工作流 JSON。");
      // Keep 64-bit seeds out of the JS number parser.
      const json = await file.text();
      const item = await post({ action: "inspect", name: file.name.replace(/\.json$/i, ""), json });
      setDraft({ item, json });
    });
  }
  return <>
    <Button type="button" disabled={disabled} onClick={() => setOpen(true)}>工作流</Button>
    <Modal title={editing ? "另存工作流预设" : "ComfyUI 工作流"} className="plugin-installer workflow-dialog" open={open}
      onOpenChange={next => { if (!busy) { setOpen(next); setEditing(undefined); setDraft(undefined); setError(""); setNotice(""); } }}>
      <div className="plugin-install-body">
        {editing ? <PresetEditor item={editing} busy={busy} cancel={() => { setEditing(undefined); setError(""); }}
          save={preset => void perform(async () => {
            const saved = await post({ action: "preset", id: editing.id, ...preset });
            setEditing(undefined);
            const existing = list.data?.workflows.some(w => w.id === saved.id);
            setNotice((existing ? "参数与已有版本相同，沿用 " : "已保存 ") + saved.name + " · " + saved.id.slice(-8));
            await Promise.all([list.refetch(), client.invalidateQueries({ queryKey: ["crew-catalog"] })]);
          })}/> : <>
        <p>导入 Krea 2 Turbo FP8 或 SDXL 文生图工作流。支持多图的工作流可用一张底图控制构图，另加两张图引导外观。</p>
        <input hidden ref={input} type="file" accept=".json" onChange={event => {
          const file = event.currentTarget.files?.[0];
          if (file) inspect(file);
          event.currentTarget.value = "";
        }} />
        {draft ? <>
          <Summary item={draft.item} />
          <footer>
            <Button type="button" disabled={busy} onClick={() => setDraft(undefined)}>取消</Button>
            <Button type="button" disabled={busy} variant="primary" onClick={() => void perform(async () => {
              const item = await post({ action: "import", name: draft.item.name, json: draft.json });
              setDraft(undefined);
              setNotice(item.name + " 已加入画布可选工作流");
              await Promise.all([list.refetch(), client.invalidateQueries({ queryKey: ["crew-catalog"] })]);
            })}>确认导入</Button>
          </footer>
        </> : <Button type="button" disabled={busy} onClick={() => input.current?.click()}>
          <Upload size={15}/> 导入工作流 JSON
        </Button>}
        {list.data?.workflows.map(item => <div key={item.id} className="workflow-entry">
          <Summary item={item} />
          <div className="workflow-actions">
          <Button type="button" disabled={busy} onClick={() => { setEditing(item); setNotice(""); setError(""); }}>另存预设</Button>
          <Button type="button" disabled={busy} onClick={() => void perform(async () => {
            const checked = await post({ action: "check", id: item.id });
            const ready = checked.readyModes?.map(mode => modeNames[mode]).join("、");
            const missing = Object.entries(checked.unavailableModes ?? {}).map(([mode, detail]) => modeNames[mode] + "不可用，" + detail);
            setNotice([item.name + " 已就绪 · " + ready, ...missing].join("。"));
          })}>检查依赖</Button>
          {item.inputModes.includes("layout") && <Button type="button" disabled={busy}
            aria-pressed={list.data?.preferredLayout === item.id}
            onClick={() => void perform(async () => {
              const id = list.data?.preferredLayout === item.id ? "" : item.id;
              await post<{ preferredLayout: string }>({ action: "preferLayout", id });
              await list.refetch();
              setNotice(id ? "小导新建分镜优先用 " + item.name + "，已绑定的镜头不变。" : "已取消分镜首选");
            })}>{list.data?.preferredLayout === item.id ? "取消分镜首选" : "设为分镜首选"}</Button>}
          </div>
        </div>)}
        </>}
        {(error || list.error) && <p role="alert" className="form-error">{error || list.error?.message}</p>}
        {(busy || notice) && <p role="status">{busy ? "正在处理…" : notice}</p>}
      </div>
    </Modal>
  </>;
}
