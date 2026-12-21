import { useId, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";
import * as Slider from "@radix-ui/react-slider";
import { ArrowLeft, Check, ChevronDown, ChevronRight, RotateCcw, Search } from "lucide-react";
import type { CanvasModelChoice } from "../../shared/api/client";
import catalog from "../../../../contracts/engines.json" with { type: "json" };

export type Effort = "none" | "low" | "medium" | "high" | "max";
export type Tuning = { temperature?: number; effort?: Effort; maxTokens?: number };
type Preset = keyof typeof catalog.modelPresets;
const namedPresets: Record<string, string> = catalog.textModelPresets;
export const textPreset = (artifact: string) => (namedPresets[artifact] ?? "text") as Preset;
export const effortLabels: Record<Effort, string> = { none: "关闭", low: "低", medium: "中", high: "高", max: "Max" };

function modelSettings(model: string) {
  if (["deepseek-flash", "deepseek-v4-pro"].includes(model)) {
    return { levels: ["none", "low", "high", "max"] as Effort[], fixedTemperature: true };
  }
  if (model === "mimo-v2.6-flash" || model === "qwen3-max" || model === "vlm-judge-cloud") {
    return { levels: ["none", "high"] as Effort[], fixedTemperature: model === "mimo-v2.6-flash" };
  }
  return { levels: [] as Effort[], fixedTemperature: false };
}

function resolveEffort(model: string, preset: Preset, effort?: Effort, fallbackEffort: Effort = "high") {
  const { levels } = modelSettings(model);
  const desired = effort ?? catalog.modelPresets[preset].effort as Effort;
  if (levels.includes(desired)) return desired;
  if (levels.includes(fallbackEffort)) return fallbackEffort;
  return levels.includes("high") ? "high" : levels[0];
}

type Reasoning = { preset: Preset; value?: Effort; fallbackEffort?: Effort; onChange: (effort?: Effort) => void };
type ModelOption = CanvasModelChoice & { detail?: string };
type ModelView = "models" | "effort";

function focusModelView(menu: HTMLDivElement, view: ModelView) {
  const target = view === "models"
    ? menu.querySelector<HTMLElement>('.engine-model-option[aria-pressed="true"]:not(:disabled)')
      ?? menu.querySelector<HTMLElement>(".engine-model-option:not(:disabled), .engine-model-back")
    : menu.querySelector<HTMLElement>(".engine-reasoning-model");
  target?.focus({ preventScroll: true });
  if (target?.classList.contains("engine-model-option")) target.scrollIntoView({ block: "nearest" });
}

export function ModelMenu({ label, model, choices, disabled, onChange, reasoning, vision }: {
  label: string;
  model: string;
  choices: ModelOption[];
  disabled: boolean;
  onChange: (model: string) => void;
  reasoning?: Reasoning;
  vision?: boolean;
}) {
  const id = useId();
  const popup = useRef<HTMLDivElement>(null);
  const heightBeforeChange = useRef<number | undefined>(undefined);
  const resizeAnimation = useRef<Animation | undefined>(undefined);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<ModelView>();
  const selected = choices.find(choice => choice.id === model);
  const title = selected?.menuTitle ?? selected?.title ?? "已移除的模型";
  const effort = reasoning && resolveEffort(model, reasoning.preset, reasoning.value, reasoning.fallbackEffort);
  const view = effort ? page ?? "effort" : "models";

  function showView(next: ModelView) {
    if (next === view) return;
    heightBeforeChange.current = popup.current?.getBoundingClientRect().height;
    resizeAnimation.current?.cancel();
    setQuery("");
    setPage(next);
  }

  useLayoutEffect(() => {
    const from = heightBeforeChange.current;
    heightBeforeChange.current = undefined;
    const menu = popup.current;
    if (!menu?.matches(":popover-open") || from === undefined) return;
    focusModelView(menu, view);
    const to = menu.getBoundingClientRect().height;
    if (Math.abs(from - to) > 1 && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      resizeAnimation.current = menu.animate([{ height: from + "px" }, { height: to + "px" }], {
        duration: 185, easing: "cubic-bezier(.2,.8,.2,1)",
      });
    }
  }, [view]);
  const groups = new Map<string, ModelOption[]>();
  for (const choice of choices) {
    const provider = choice.provider ?? "模型";
    if (choices.length > 5 && ![provider, choice.id, choice.title, choice.menuTitle].join(" ").toLowerCase().includes(query.trim().toLowerCase())) continue;
    const group = groups.get(provider);
    if (group) group.push(choice);
    else groups.set(provider, [choice]);
  }
  return <div className="engine-compact-model" data-vision={vision || undefined}>
    <span className="engine-compact-model-label">{label}</span>
    <button type="button" className="engine-model-trigger" popoverTarget={id} aria-haspopup="dialog"
      aria-label={label + "，当前 " + title + (effort ? "，推理 " + effortLabels[effort] : "")}
      disabled={disabled} title={title} onClick={event => {
        const menu = popup.current;
        if (!menu) return;
        const box = event.currentTarget.getBoundingClientRect();
        const width = Math.min(312, window.innerWidth - 24);
        const below = window.innerHeight - box.bottom - 20;
        const above = box.top - 20;
        const opensBelow = below >= 320 || below >= above;
        menu.style.left = Math.max(12, Math.min(box.right - width, window.innerWidth - width - 12)) + "px";
        menu.style.top = opensBelow ? box.bottom + 8 + "px" : "auto";
        menu.style.bottom = opensBelow ? "auto" : window.innerHeight - box.top + 8 + "px";
        menu.style.setProperty("--engine-model-menu-height", Math.max(100, Math.min(388, opensBelow ? below : above)) + "px");
      }}>
      <span className="engine-model-trigger-name">{title}</span>
      {effort && <span className="engine-model-effort">{effortLabels[effort]}</span>}
      <ChevronDown size={14} aria-hidden="true" />
    </button>
    <div className="engine-model-popover" id={id} ref={popup} popover="auto" role="dialog" aria-label={label}
      onToggle={event => {
        if (event.newState === "open") {
          focusModelView(event.currentTarget, view);
        } else {
          resizeAnimation.current?.cancel();
          heightBeforeChange.current = undefined;
          setQuery("");
          setPage(undefined);
        }
      }} onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()} onKeyDown={event => {
        if (event.key === "Escape" && effort && view === "models") {
          event.preventDefault();
          event.stopPropagation();
          showView("effort");
        }
      }}>
      <div key={view} className="engine-model-view" data-view={view}>
        {view === "effort" && effort && reasoning && <>
          <button type="button" className="engine-model-back" aria-label="关闭推理设置" onClick={() => popup.current?.hidePopover()}>
            <ArrowLeft size={14} aria-hidden="true" />推理强度
          </button>
          <ReasoningSlider label={label} model={model} title={title} effort={effort} value={reasoning.value}
            disabled={disabled} onChange={reasoning.onChange} onChooseModel={() => showView("models")} />
        </>}
        {view === "models" && <>
          {effort && <button type="button" className="engine-model-back" onClick={() => showView("effort")} aria-label="返回推理强度">
            <ArrowLeft size={14} aria-hidden="true" />模型
          </button>}
          {choices.length > 5 && <label className="engine-search"><Search size={15} />
            <input aria-label="搜索模型或供应商" placeholder="搜索模型或供应商" value={query}
              onChange={event => setQuery(event.currentTarget.value)} onKeyDown={event => {
                if (event.nativeEvent.isComposing || !["Enter", "ArrowDown"].includes(event.key)) return;
                event.preventDefault();
                const first = popup.current?.querySelector<HTMLButtonElement>(".engine-model-option:enabled");
                if (event.key === "ArrowDown") first?.focus();
                else first?.click();
              }} /></label>}
          <div className="engine-model-options" onKeyDown={event => {
            if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
            const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"));
            const index = buttons.indexOf(event.target as HTMLButtonElement);
            if (index < 0) return;
            event.preventDefault();
            const step = event.key === "ArrowDown" ? 1 : -1;
            buttons[(index + step + buttons.length) % buttons.length]?.focus();
          }}>
            {!groups.size && <p role="status" className="engine-no-match">暂无匹配模型</p>}
            {Array.from(groups, ([provider, models]) => <div key={provider} className="engine-model-group" role="group" aria-label={provider}>
              <div className="engine-model-group-label">{provider}</div>
              {models.map(choice => <button key={choice.id} type="button" className="engine-model-option"
                disabled={disabled || choice.configured === false} aria-pressed={choice.id === model}
                onClick={() => {
                  if (choice.id !== model) onChange(choice.id);
                  if (reasoning && resolveEffort(choice.id, reasoning.preset, reasoning.value, reasoning.fallbackEffort)) showView("effort");
                  else popup.current?.hidePopover();
                }}>
                <span>{choice.menuTitle ?? choice.title}</span>
                {choice.configured === false ? <small>待配置</small> : choice.detail && <small>{choice.detail}</small>}
                {choice.id === model && <Check size={15} aria-hidden="true" />}
              </button>)}
            </div>)}
          </div>
        </>}
      </div>
    </div>
  </div>;
}

function ReasoningSlider({ label, model, title, effort, value, disabled, onChange, onChooseModel }: {
  label: string;
  model: string;
  title: string;
  effort: Effort;
  value?: Effort;
  disabled: boolean;
  onChange: (effort?: Effort) => void;
  onChooseModel: () => void;
}) {
  const [dragPosition, setDragPosition] = useState<number>();
  const { levels } = modelSettings(model);
  const limit = levels.length - 1;
  const selected = levels.indexOf(effort);
  const position = dragPosition ?? selected;
  const preview = Math.round(position);
  // LeiBox 的色相随进度加速向紫色过渡。
  const progress = position / limit;
  const hue = 210 + progress ** 2 * 63;
  function commit(position: number) {
    const next = levels[Math.max(0, Math.min(limit, Math.round(position)))];
    setDragPosition(undefined);
    if (next !== effort) onChange(next);
  }
  return <div className="engine-model-reasoning" style={{ "--engine-effort-hue": hue } as CSSProperties}>
    <div className="engine-tuning-heading">
      <button type="button" className="engine-reasoning-model" title={title} aria-label={"切换模型，当前 " + title}
        disabled={disabled} onClick={onChooseModel}>
        <span>{title}</span><ChevronRight size={13} aria-hidden="true" />
      </button>
      <button className="engine-tuning-reset" type="button" title="恢复默认推理档位" aria-label={`重置${label}推理等级`}
        disabled={disabled || value === undefined} onClick={() => onChange(undefined)}><RotateCcw size={15} /></button>
    </div>
    <Slider.Root className="engine-effort-slider" value={[position]} min={0} max={limit} step={0.001}
      data-dragging={dragPosition !== undefined || undefined} disabled={disabled}
      onValueChange={([position]) => setDragPosition(position)} onValueCommit={([position]) => commit(position)}
      onPointerDownCapture={event => { if (event.button === 0 && !disabled) setDragPosition(selected); }}
      onPointerUp={() => setDragPosition(undefined)} onPointerCancel={() => setDragPosition(undefined)}
      onLostPointerCapture={() => setDragPosition(undefined)}
      onKeyDown={event => {
        const stops: Record<string, number> = {
          Home: 0, End: limit, ArrowLeft: selected - 1, ArrowDown: selected - 1,
          ArrowRight: selected + 1, ArrowUp: selected + 1, PageDown: selected - 1, PageUp: selected + 1,
        };
        const target = stops[event.key];
        if (disabled || target === undefined) return;
        event.preventDefault();
        commit(target);
      }}>
      <Slider.Track className="engine-effort-track">
        <Slider.Range className="engine-effort-range" />
        <span className="engine-effort-dots" aria-hidden="true">
          {levels.map(level => <i key={level} />)}
        </span>
      </Slider.Track>
      <Slider.Thumb className="engine-effort-thumb" aria-label={label + "推理等级"}
        aria-valuenow={preview} aria-valuetext={effortLabels[levels[preview]]} />
    </Slider.Root>
    <div className="engine-effort-stops" role="group" aria-label={label + "推理档位"}>
      {levels.map((level, index) => <button key={level} type="button" aria-pressed={index === preview}
        disabled={disabled} onClick={() => commit(index)}>{effortLabels[level]}</button>)}
    </div>
  </div>;
}

export function ModelSampling({ model, label, preset, value, disabled, onChange, outputLimit = false }: {
  model: string;
  label: string;
  preset: Preset;
  value: Tuning;
  disabled: boolean;
  onChange: (next: Tuning) => void;
  outputLimit?: boolean;
}) {
  const defaults = catalog.modelPresets[preset];
  const effort = resolveEffort(model, preset, value.effort);
  const temperatureLocked = !!effort && effort !== "none" && modelSettings(model).fixedTemperature;
  const temperatures = [...new Set([...defaults.temperatureOptions, ...(value.temperature === undefined ? [] : [value.temperature])])].sort((a, b) => a - b);
  return <section className="engine-model-sampling" aria-label={label + "采样参数"}>
    <div className="engine-tuning-options">
      <label className="engine-tuning-option">{label}温度
        <select aria-label={label + "温度"} disabled={disabled || temperatureLocked} value={value.temperature ?? ""}
          onChange={event => onChange({ ...value, temperature: event.target.value ? Number(event.target.value) : undefined })}>
          <option value="">默认 · {defaults.temperature.toFixed(1)}</option>
          {temperatures.map(temperature => <option key={temperature} value={temperature}>{temperature.toFixed(Number.isInteger(temperature * 10) ? 1 : 2)}</option>)}
        </select>
      </label>
      {outputLimit && <label className="engine-tuning-option">输出上限（tokens）
        <input aria-label="输出上限（tokens）" type="number" min={512} max={65536} step={1}
          placeholder={preset === "storyboard" ? "自动 32K–64K" : String(defaults.maxTokens)}
          title={preset === "storyboard" ? "留空默认 32K，长场次或复杂动作自动升至 64K。填写后按指定上限执行，受模型容量限制。" : undefined}
          disabled={disabled} value={value.maxTokens ?? ""} onChange={event => {
            const limit = event.target.valueAsNumber;
            onChange({ ...value, maxTokens: Number.isNaN(limit) ? undefined : limit });
          }} onBlur={event => {
            if (event.currentTarget.value && !event.currentTarget.validity.valid) {
              onChange({ ...value, maxTokens: Math.max(512, Math.min(65536, Math.round(event.currentTarget.valueAsNumber))) });
            }
          }} />
      </label>}
      {temperatureLocked && <small className="engine-tuning-note">开启推理时，温度由模型服务决定</small>}
    </div>
  </section>;
}
