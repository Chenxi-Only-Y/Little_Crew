import { useEffect, useState } from "react";
import { AlertCircle, Check, ChevronRight, Circle, CircleDashed, LoaderCircle, Square } from "lucide-react";

export type ProcessStep = {
  seq: number;
  label: string;
  phase?: "round" | "tool" | "waiting" | "failed" | "stopped" | "missing" | "done";
  basis?: string;
  basisSource?: string;
  transientError?: boolean;
  nodeId?: string;
  messageId?: string;
  at?: number;
  seconds?: number;
};

type Link = { title: string; open: () => void };

function duration(seconds: number) {
  return seconds < 1 ? "不到 1 秒" : Math.floor(seconds) + " 秒";
}

export function DirectorProcess({ steps, active, stage, stop, links }: {
  steps: ProcessStep[];
  active: boolean;
  stage: string;
  stop: () => void;
  links: (step: ProcessStep) => Link[];
}) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  const last = steps.at(-1);
  const first = steps[0];
  if (!last) return null;
  const elapsed = !active && last.seconds != null ? last.seconds :
    first.at && last.at ? Math.max(0, ((active ? now : last.at) - first.at) / 1000) : null;
  const state = active ? "思考中" : last.phase === "failed" ? "处理失败" :
    last.phase === "stopped" ? "已停止" : "思考过程";
  // A tool request is transient. Keep only its receipt once it arrives.
  const rows = steps.filter((item, i) => {
    if (item.transientError && (last.phase === "failed" || last.phase === "stopped") && last !== item) return false;
    if (item.phase === "done" || item.phase === "round") return false;
    if (item.phase !== "tool") return true;
    return (!active && item === last) || steps[i + 1]?.phase === "round" || steps[i + 1]?.phase === "tool";
  });
  return <details className="director-process" data-active={active}>
    <summary>{state}{elapsed != null && <span>· {duration(elapsed)}</span>}<ChevronRight size={14} aria-hidden="true" /></summary>
    <ol>{rows.map(step => {
      const pending = step.phase === "waiting" || step.phase === "missing" || step.phase === "tool";
      const Icon = step.phase === "failed" ? AlertCircle :
        step.phase === "stopped" ? Square : pending ? CircleDashed : !step.phase && !step.at ? Circle : Check;
      return <li key={step.seq} className={step.phase === "failed" ? "is-failed" : undefined}>
        <Icon size={14} aria-hidden="true" />
        <div>{step.label}
          {links(step).map(link => <button key={link.title} type="button" onClick={link.open}>{link.title}</button>)}
        </div>
      </li>;
    })}
      {active && <li className="is-active" role="status"><LoaderCircle size={14} aria-hidden="true" />{stage}</li>}
    </ol>
    {steps.map(step => step.basis && <p className="director-basis" key={step.seq}>
      <strong>{step.basisSource === "计划风险" ? "计划风险" : "判断依据"}
        {step.basisSource === "模型" && <small>小导分析</small>}
      </strong>{step.basis}
    </p>)}
    {active && <button type="button" className="director-process-stop" onClick={stop}>
      <Square size={11} aria-hidden="true" />停止分析
    </button>}
  </details>;
}
