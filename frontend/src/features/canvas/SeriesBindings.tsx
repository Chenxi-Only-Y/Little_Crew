import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { listSeriesAssets, saveSeriesProfile, type SeriesProfile } from "../../shared/api/client";
import { visualColorOptions, visualLightingOptions, visualStyleOptions, type NodeEdit } from "./engineControls";
import type { VisualBible } from "./enginePlan";
import "./seriesBindings.css";

type Props = {
  seriesKey: string; voice: boolean; characters: string[]; edit: NodeEdit; defaults?: VisualBible; disabled: boolean;
  apply: (patch: NodeEdit) => void;
};

const options = { stylePreset: visualStyleOptions, lighting: visualLightingOptions, colorPreset: visualColorOptions };
function description(row: SeriesProfile) {
  if (row.kind === "voice") return row.values.voice + " · " +
    (row.values.voiceModel === "tts-http" ? "云端 TTS" : row.values.voiceModel === "sapi" ? "SAPI" : "Breeze");
  return (Object.keys(options) as (keyof VisualBible)[]).flatMap(k =>
    options[k].filter(opt => opt.value === row.values[k]).map(opt => opt.label)).join(" · ");
}

export function SeriesBindings({ seriesKey, voice, edit, defaults, disabled, apply, characters }: Props) {
  const [name, setName] = useState("");
  const queryClient = useQueryClient();
  const queryKey = ["series-profiles", seriesKey];
  const library = useQuery({ queryKey, queryFn: async () => (await listSeriesAssets(seriesKey)).profiles ?? [], retry: false });
  const rows = (library.data ?? []).filter(row => row.kind === (voice ? "voice" : "style")).reverse();
  const bound = edit.voiceBindings ?? [];
  const current = voice ? bound : edit.styleBinding ? [edit.styleBinding] : [];
  function bind(profile: SeriesProfile) {
    if (voice) {
      const others = bound.filter(row => row.name.toLowerCase() !== profile.name.toLowerCase());
      apply({ voiceModel: profile.values.voiceModel || undefined, voiceBindings: [...others, profile] });
    } else {
      apply({ styleBinding: profile, stylePreset: undefined, lighting: undefined, colorPreset: undefined });
    }
  }
  const save = useMutation({
    mutationFn: () => saveSeriesProfile(seriesKey, {
      kind: voice ? "voice" : "style", name: name.trim(),
      values: voice ? { voice: edit.voice, voiceModel: edit.voiceModel, instruction: edit.instruction, seed: edit.seed }
        : { stylePreset: edit.stylePreset ?? defaults?.stylePreset, lighting: edit.lighting ?? defaults?.lighting,
          colorPreset: edit.colorPreset ?? defaults?.colorPreset },
    }),
    onSuccess: () => {
      setName("");
      void queryClient.invalidateQueries({ queryKey });
    },
  });
  const label = voice ? "角色声线" : "系列画风";
  return <details className="series-bindings" open={current.length > 0 || undefined}>
    <summary>{label} {current.map(p => p.name + " v" + p.revision).join("、")}</summary>
    <fieldset disabled={disabled || save.isPending}>
      {current.map(row => <div className="binding-row" key={row.id}>
        <span>{row.name} v{row.revision} · {description(row)}</span>
        <button type="button" aria-label={"解除 " + row.name} onClick={() => apply(voice
          ? { voiceBindings: bound.filter(p => p.id !== row.id) } : { styleBinding: undefined })}><X size={15} /></button>
      </div>)}
      {rows.length > 0 && <select aria-label={"绑定" + label} value="" onChange={e => {
        const row = rows.find(p => p.id === e.target.value);
        if (row) bind(row);
      }}>
        <option value="">选择已保存的{label}</option>
        {rows.map(p => <option value={p.id} key={p.id} disabled={voice && p.values.voiceModel !== (edit.voiceModel ?? "")}>
          {p.name} v{p.revision} · {description(p)}</option>)}
      </select>}
      <div className="binding-row">
        {voice && <datalist id="voice-binding-cast">{characters.map(speaker =>
          <option value={speaker} key={speaker} />)}</datalist>}
        <input list={voice ? "voice-binding-cast" : undefined} aria-label={voice ? "角色名" : "画风名"} placeholder={voice ? "剧本中的角色名" : "画风名称"} value={name}
          maxLength={80} onChange={e => setName(e.target.value)} />
        <button type="button" disabled={!name.trim() || voice && !edit.voice?.trim()} onClick={() =>
          save.mutate(undefined, { onSuccess: ({ profile }) => bind(profile) })}>保存并绑定</button>
      </div>
      <small>{voice ? "按角色名匹配，未绑定的角色使用节点音色。切换语音模型会解除当前绑定。" : "保存当前画风、灯光和色彩。同名另存新版，其他集保持原版。"}</small>
      {(save.error || library.error) && <p role="alert">{(save.error ?? library.error)?.message}</p>}
    </fieldset>
  </details>;
}
