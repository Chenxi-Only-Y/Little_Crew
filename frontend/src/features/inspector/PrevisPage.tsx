import { ArrowLeft, Clapperboard, Play } from "lucide-react";
import type { PrevisLayout } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";
import type { PrevisSession } from "../canvas/graphDraft";
import { PrevisEditor } from "./PrevisEditor";
import "./previs.css";

export function PrevisPage({ title, code, node, backHref, onBack, basis, layouts, session,
  shotOptions, running, hasShotInput, error, onGenerate, updateSession }: {
  title: string; code: string; node?: string; backHref: string; onBack: () => void;
  basis: string; layouts: PrevisLayout[]; session?: PrevisSession;
  shotOptions?: { shotId?: string; description?: string }[]; running: boolean; hasShotInput: boolean;
  error?: string; onGenerate: () => void;
  updateSession: (change: (previous?: PrevisSession) => PrevisSession | undefined) => void;
}) {
  const ready = !!(session?.layouts.length || layouts.length);
  return <main className="previs-page">
    <header className="previs-page-header">
      <Button asChild variant="ghost"><a href={backHref} onClick={event => {
        if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onBack();
      }}><ArrowLeft size={17} />返回画布</a></Button>
      <div className="previs-page-title"><Clapperboard size={19} aria-hidden="true" /><h1>白模预演台</h1>
        <span>{title}{code && ` · ${code}`}</span>
      </div>
    </header>
    {error && <p className="form-error previs-page-error" role="alert">{error}</p>}
    {node && ready ? <PrevisEditor key={basis} basis={basis} layouts={layouts} session={session}
      updateSession={updateSession} shotOptions={shotOptions} running={running} />
      : <section className="previs-page-empty">
        <Clapperboard size={26} />
        <h2>{node ? (hasShotInput ? "生成镜头布局" : "等待镜头表") : "找不到白模预演师节点"}</h2>
        <p>{node ? (hasShotInput ? "用上游镜头表建立机位和角色站位。" : "返回画布，将分镜师的镜头表连入白模预演师。")
          : "从画布中的白模预演师节点打开预演台。"}</p>
        {node && hasShotInput && <Button variant="primary" onClick={onGenerate} disabled={running}>
          <Play size={15} />{running ? "生成中…" : "生成布局"}
        </Button>}
      </section>}
  </main>;
}
