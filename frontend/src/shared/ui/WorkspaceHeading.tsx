import { ChevronLeft } from "lucide-react";
import { openWorkspaceLocation, withOpenDirector, useWorkspaceLocation } from "../../app/AppNavigation";

export function WorkspaceHomeLink() {
  const href = withOpenDirector("/", useWorkspaceLocation());
  return <a href={href} className="workspace-home" aria-label="返回首页" title="返回首页" onClick={event => {
    if (href === "/" || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openWorkspaceLocation(href);
  }}>
    <img src="/little-crew-mark.png" alt="" width={42} height={42} />
  </a>;
}

export function StudioHeading({ name, headingId, title, code, backHref, onBack }: {
  name: string; headingId?: string; title: string; code?: string; backHref: string; onBack: () => void;
}) {
  return <div className="workspace-title studio-heading">
    <WorkspaceHomeLink />
    <a href={backHref} className="button button--ghost studio-heading-back" aria-label="返回工作台" title="返回工作台"
      onClick={event => {
        if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onBack();
      }}><ChevronLeft size={21} aria-hidden="true" /></a>
    <div className="studio-heading-copy">
      <h1 id={headingId}>{name}</h1>
      <p><span title={title}>{title}</span>{code && <span className="episode-code">{code}</span>}</p>
    </div>
  </div>;
}
